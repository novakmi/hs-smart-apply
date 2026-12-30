"""Apply preprocessed layouts to the Herdr desktop app."""

from __future__ import annotations

import json
import os
import shlex
import subprocess
from typing import Any

from .rerun import match_tabs, shell_is_idle


def _run(argv: list[str]) -> Any:
    result = subprocess.run(argv, capture_output=True, text=True, check=False)
    if result.returncode:
        raise RuntimeError(f"{' '.join(argv[:2])} failed: {result.stderr.strip() or result.stdout.strip()}")
    try:
        value = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"invalid JSON response from {argv[0]}") from exc
    if isinstance(value, dict) and value.get("error"):
        raise RuntimeError(str(value["error"]))
    return value


def _do(action: str, args: dict[str, Any]) -> dict[str, Any]:
    result = _run(["herdr-app", "do", action, json.dumps(args)])
    if not isinstance(result, dict):
        raise RuntimeError(f"unexpected response to {action}")
    return result


def _path(base: str, child: Any) -> str:
    if not child:
        return base
    path = os.path.expanduser(str(child))
    return os.path.normpath(path if os.path.isabs(path) else os.path.join(base, path))


def _validate(layout: Any) -> None:
    if not isinstance(layout, dict) or not isinstance(layout.get("workspaces"), list):
        raise ValueError("--app requires a workspaces list")
    seen_names: set[str] = set()
    for workspace in layout["workspaces"]:
        if not isinstance(workspace, dict) or not isinstance(workspace.get("name"), str):
            raise ValueError("--app requires a name for each workspace")
        name = workspace["name"]
        if name in seen_names:
            raise ValueError(f"--app requires unique workspace names; duplicate: {name!r}")
        seen_names.add(name)
        tabs = workspace.get("tabs", [])
        if not isinstance(tabs, list):
            raise ValueError("--app requires tabs to be a list")
        for tab in tabs:
            if not isinstance(tab, dict):
                raise ValueError("--app requires each tab to be a mapping")
            panes = tab.get("panes", [])
            if not isinstance(panes, list):
                raise ValueError("--app requires panes to be a list")
            ids: set[str] = set()
            for index, pane in enumerate(panes):
                if not isinstance(pane, dict):
                    raise ValueError("--app requires each pane to be a mapping")
                if "wait_for" in pane:
                    raise ValueError("--app does not yet support wait_for")
                if index and pane.get("ratio", 0.5) != 0.5:
                    raise ValueError("--app supports only 0.5 split ratios")
                if index and pane.get("split", "right") not in ("right", "down"):
                    raise ValueError("--app supports only right and down splits")
                if pane.get("from") is not None and pane["from"] not in ids:
                    raise ValueError("--app requires pane from to reference an earlier pane id")
                if "id" in pane:
                    if pane["id"] in ids:
                        raise ValueError("--app requires unique pane ids within each tab")
                    ids.add(pane["id"])


def _prepare_rerun(
    workspaces: dict[str, Any], actions: dict[str, str], existing: list[dict[str, Any]]
) -> list[tuple[str, str]]:
    plan: list[tuple[str, str]] = []
    for name, action in actions.items():
        if action != "rerun":
            continue
        matches = [space for space in existing if space.get("name") == name]
        if len(matches) != 1:
            raise ValueError(f"cannot uniquely match existing space {name!r}")
        if matches[0].get("machine"):
            raise ValueError(f"rerun does not support remote space {name!r}")
        for tab, live in match_tabs(workspaces[name], matches[0].get("tabs", []), "name"):
            panes, terminals = tab.get("panes", []), live.get("terminals", [])
            if len(panes) != len(terminals):
                raise ValueError(f"tab {tab['label']!r}: pane count differs")
            for pane, terminal in zip(panes, terminals, strict=True):
                terminal_id = terminal.get("terminal")
                if not isinstance(terminal_id, str) or not terminal.get("pane"):
                    raise ValueError(f"tab {tab['label']!r}: cannot determine terminal")
                info = _run(["hc", "get", "--json", terminal_id])
                if not shell_is_idle(info.get("pid"), info.get("foreground"), info.get("state")):
                    raise ValueError(f"terminal {terminal_id!r} is busy or its foreground process is unknown")
                if pane.get("command"):
                    plan.append((terminal_id, pane["command"]))
    return plan


def apply(layout: Any, actions: dict[str, str]) -> int:
    """Apply validated workspace actions to a running Herdr app window."""
    _validate(layout)
    state = _run(["herdr-app", "ls"])
    if not isinstance(state, dict) or not isinstance(state.get("spaces"), list):
        raise RuntimeError("invalid Herdr app spaces response")
    existing = state["spaces"]
    selected = {w["name"]: w for w in layout["workspaces"]}
    # Validate the complete plan before closing any existing spaces.
    for name, action in actions.items():
        matches = [space for space in existing if space.get("name") == name]
        if action == "add" and matches:
            raise ValueError(f"space {name!r} already exists; choose keep or replace")
        if action != "delete" and name not in selected:
            raise ValueError(f"workspace {name!r} is missing from the layout")
    rerun_plan = _prepare_rerun(selected, actions, existing)
    for terminal_id, command in rerun_plan:
        info = _run(["hc", "get", "--json", terminal_id])
        if not shell_is_idle(info.get("pid"), info.get("foreground"), info.get("state")):
            raise ValueError(f"terminal {terminal_id!r} became busy")
        print(f"Rerunning commands in terminal: {terminal_id}", flush=True)
        _run(["hc", "send", "--json", terminal_id, command])
    for name, action in actions.items():
        matches = [space for space in existing if space.get("name") == name]
        if action == "rerun":
            continue
        if action == "keep" and matches:
            print(f"Keeping existing space: {name}", flush=True)
            continue
        if action in ("delete", "replace"):
            for space in matches:
                print(f"Deleting space: {name}", flush=True)
                _do("space.close", {"id": space["id"], "confirmed": True})
        if action == "delete":
            continue
        workspace = selected[name]
        tabs = workspace.get("tabs", [])
        root = _path(os.getcwd(), workspace.get("root"))
        first_tab = tabs[0] if tabs else {}
        first_panes = first_tab.get("panes", [])
        first_pane = first_panes[0] if first_panes else {}
        folder = _path(_path(root, first_tab.get("cwd")), first_pane.get("cwd"))
        print(f"Adding space: {name}", flush=True)
        created = _do("space.new", {"name": name, "folder": folder, "tab": first_tab.get("label"), "focus": False})
        space_id = created["space"]
        target_focus: str | None = None
        for tab_index, tab in enumerate(tabs):
            panes = tab.get("panes", [])
            if not panes:
                panes = [{}]
            tab_folder = _path(_path(root, tab.get("cwd")), panes[0].get("cwd"))
            if tab_index:
                created = _do(
                    "tab.new",
                    {
                        "space": space_id,
                        "name": tab.get("label"),
                        "folder": tab_folder,
                        "focus": False,
                    },
                )
            tab_id = created["tab"]
            # space.new/tab.new return a terminal; locate its pane in the app state.
            app_state = _run(["herdr-app", "ls"])
            app_tab = next(
                (t for sp in app_state["spaces"] for t in sp["tabs"] if t["id"] == tab_id),
                None,
            )
            if app_tab is None:
                raise RuntimeError(f"tab {tab_id!r} not found in app state after creation")
            root_terminal = next(
                (t for t in app_tab["terminals"] if t["terminal"] == created["terminal"]),
                None,
            )
            if root_terminal is None:
                raise RuntimeError(f"terminal {created['terminal']!r} not found in tab {tab_id!r}")
            pane_id, terminal_id = root_terminal["pane"], root_terminal["terminal"]
            pane_ids: dict[str, str] = {}
            pane_paths: dict[str, str] = {pane_id: tab_folder}
            previous = pane_id
            for index, pane in enumerate(panes):
                source = pane_ids[pane["from"]] if pane.get("from") else previous
                source_path = pane_paths[source]
                if index:
                    new = _do("pane.split", {"pane": source, "direction": pane.get("split", "right")})
                    pane_id, terminal_id = new["pane"], new["terminal"]
                pane_path = _path(_path(root, tab.get("cwd")), pane.get("cwd"))
                pane_paths[pane_id] = pane_path
                if pane.get("id"):
                    pane_ids[pane["id"]] = pane_id
                previous = pane_id
                command = pane.get("command")
                if index and pane_path != source_path:
                    command = f"cd {shlex.quote(pane_path)}" + (f" && {command}" if command else "")
                if command:
                    _run(["hc", "send", "--json", terminal_id, command])
                if pane.get("focus"):
                    target_focus = pane_id
        if target_focus:
            _do("pane.focus", {"pane": target_focus})
        elif workspace.get("focus"):
            _do("space.select", {"id": space_id})
    return 0
