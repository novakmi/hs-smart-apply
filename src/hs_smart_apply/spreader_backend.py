"""Apply prepared layouts using herdr-spreader."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from .layout import dump_layout
from .rerun import match_tabs


def _list_workspaces(env: dict[str, str]) -> list[dict[str, Any]]:
    snapshot_result = subprocess.run(["herdr", "api", "snapshot"], capture_output=True, text=True, check=False, env=env)
    if snapshot_result.returncode:
        raise RuntimeError(snapshot_result.stderr.strip() or "Herdr workspace query failed")
    try:
        return json.loads(snapshot_result.stdout)["result"]["snapshot"]["workspaces"]
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise RuntimeError(f"unable to read Herdr workspace list: {exc}") from exc


def _close_named_workspaces(names: list[str], env: dict[str, str], action: str) -> int:
    if not names:
        return 0
    try:
        workspaces = _list_workspaces(env)
    except RuntimeError as exc:
        print(f"hs-smart-apply: {exc}", file=sys.stderr)
        return 1
    ids = [w["workspace_id"] for w in workspaces if w.get("label") in names]
    for workspace_id in ids:
        label = next(w["label"] for w in workspaces if w.get("workspace_id") == workspace_id)
        print(f"{action.capitalize()} workspace: {label}")
        result = subprocess.run(["herdr", "workspace", "close", workspace_id], check=False, env=env)
        if result.returncode:
            return result.returncode
    return 0


def _query(argv: list[str], env: dict[str, str]) -> dict[str, Any]:
    result = subprocess.run(argv, capture_output=True, text=True, check=False, env=env)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "Herdr query failed")
    try:
        return json.loads(result.stdout)["result"]
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise RuntimeError("invalid Herdr response") from exc


def _check_pane(pane_id: str, env: dict[str, str]) -> None:
    info = _query(["herdr", "pane", "process-info", "--pane", pane_id], env)["process_info"]
    pid, group, processes = (
        info.get("shell_pid"),
        info.get("foreground_process_group_id"),
        info.get("foreground_processes"),
    )
    if not isinstance(pid, int) or pid <= 0 or group != pid or not isinstance(processes, list) or not processes:
        raise RuntimeError(f"pane {pane_id!r} is busy or its foreground process is unknown")
    if any(process.get("pid") != pid for process in processes):
        raise RuntimeError(f"pane {pane_id!r} has a foreground program")


def _prepare_rerun(layout: dict[str, Any], actions: dict[str, str], env: dict[str, str]) -> list[tuple[str, str]]:
    snapshot = _query(["herdr", "api", "snapshot"], env)["snapshot"]
    plan = []
    for workspace in layout.get("workspaces", []):
        name = workspace.get("name")
        if actions.get(name) != "rerun":
            continue
        matches = [w for w in snapshot["workspaces"] if w.get("label") == name]
        if len(matches) != 1:
            raise RuntimeError(f"cannot uniquely match existing workspace {name!r}")
        workspace_id = matches[0]["workspace_id"]
        tabs = [tab for tab in snapshot["tabs"] if tab.get("workspace_id") == workspace_id]
        for tab, live in match_tabs(workspace, tabs, "label"):
            matches_layout = [item for item in snapshot["layouts"] if item.get("tab_id") == live["tab_id"]]
            if len(matches_layout) != 1 or matches_layout[0].get("zoomed"):
                raise RuntimeError(f"tab {tab['label']!r}: cannot reliably determine pane order")
            pane_ids = [pane.get("pane_id") for pane in matches_layout[0].get("panes", [])]
            panes = tab.get("panes", [])
            if (
                len(panes) != len(pane_ids)
                or any(not isinstance(p, str) for p in pane_ids)
                or len(set(pane_ids)) != len(pane_ids)
            ):
                raise RuntimeError(f"tab {tab['label']!r}: pane count differs or order is ambiguous")
            for pane, pane_id in zip(panes, pane_ids, strict=True):
                _check_pane(pane_id, env)
                if pane.get("command"):
                    plan.append((pane_id, pane["command"]))
    return plan


def apply(expanded: Any, actions: dict[str, str], names: list[str], session: str | None, data: Any) -> int:
    # Work on local copies to avoid mutating caller's objects.
    expanded = dict(expanded) if isinstance(expanded, dict) else expanded
    names = list(names)
    tmp_name: str | None = None
    try:
        apply_env = dict(os.environ)
        if session:
            config_dir = Path(apply_env.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "herdr"
            socket_path = (
                config_dir / "herdr.sock" if session == "default" else config_dir / "sessions" / session / "herdr.sock"
            )
            apply_env["HERDR_SOCKET_PATH"] = str(socket_path)
        if "rerun" in actions.values():
            rerun_plan = _prepare_rerun(expanded, actions, apply_env)
            for pane_id, command in rerun_plan:
                _check_pane(pane_id, apply_env)
                print(f"Rerunning commands in pane: {pane_id}", flush=True)
                result = subprocess.run(["herdr", "pane", "run", pane_id, command], check=False, env=apply_env)
                if result.returncode:
                    return result.returncode
            if isinstance(expanded, dict):
                expanded["workspaces"] = [
                    w for w in expanded.get("workspaces", []) if actions.get(w.get("name")) != "rerun"
                ]
            names = [name for name in names if actions[name] != "rerun"]
        if "keep" in actions.values():
            existing = {workspace.get("label") for workspace in _list_workspaces(apply_env)}
            added_names = [name for name in names if actions[name] != "keep" or name not in existing]
            if isinstance(expanded, dict):
                expanded["workspaces"] = [
                    workspace
                    for workspace in expanded.get("workspaces", [])
                    if isinstance(workspace, dict) and workspace.get("name") in added_names
                ]
            for name in names:
                if actions[name] == "keep" and name in existing:
                    print(f"Keeping existing workspace: {name}")
            names = added_names
        to_close = [name for name in actions if actions[name] in ("delete", "replace")]
        if to_close:
            close_status = _close_named_workspaces(to_close, apply_env, "Deleting")
            if close_status:
                return close_status
        names = [name for name in names if actions[name] != "delete"]
        # Intentional: only short-circuit when the YAML had a "workspaces" key.
        # Layouts without a "workspaces" key (e.g., just "panes: []") are valid
        # and must still be passed to herdr-spreader apply.
        if not names and isinstance(data, dict) and "workspaces" in data:
            print("No workspaces to add.")
            return 0
        with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", encoding="utf-8", delete=False) as tmp:
            dump_layout(expanded, tmp)
            tmp_name = tmp.name
        for name in names:
            verb = "Adding replacement for" if actions[name] == "replace" else "Adding"
            print(f"{verb} workspace: {name}")
        completed = subprocess.run(["herdr-spreader", "apply", "--file", tmp_name], check=False, env=apply_env)
        return completed.returncode
    except (OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
        print(f"hs-smart-apply: {exc}", file=sys.stderr)
        return 1
    finally:
        if tmp_name is not None:
            Path(tmp_name).unlink(missing_ok=True)
