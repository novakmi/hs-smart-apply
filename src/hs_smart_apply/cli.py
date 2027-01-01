"""Command line interface for hs-smart-apply."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import yaml

from . import spreader_backend
from ._version import __version__
from .layout import _selected_workspace_names, _workspace_actions, dump_layout, process_node


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hs-smart-apply", description="Expand scoped variables and commands in a herdr-spreader YAML layout."
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--app", action="store_true", help="Apply to the Herdr desktop app instead of herdr-spreader.")
    parser.add_argument(
        "--session",
        help="Apply the layout to this named Herdr session (defaults to Herdr's selected/default session).",
    )
    parser.add_argument("--workspace-action", choices=("add", "keep", "delete", "replace", "rerun"))
    parser.add_argument(
        "--workspace",
        action="append",
        dest="workspace_names",
        metavar="NAME",
        help="Workspace name to target; repeat to select multiple. Defaults to names in the YAML.",
    )
    parser.add_argument(
        "layout",
        help="Path to the layout YAML file (bare names also check ~/.config/hs-smart-apply/).",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("-p", "--print", action="store_true", help="Print expanded YAML and exit.")
    mode.add_argument("-d", "--dry-run", action="store_true", help="Print expanded YAML without applying it.")
    return parser


def _resolve_layout_path(raw: str) -> Path:
    """Resolve a layout path, falling back to the config dir for bare filenames."""
    layout = Path(raw)
    has_separator = os.sep in raw or (os.altsep is not None and os.altsep in raw)
    if layout.is_absolute() or has_separator or layout.exists():
        return layout
    config_root = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    candidate = config_root / "hs-smart-apply" / layout
    if candidate.exists():
        return candidate
    raise FileNotFoundError(f"layout {raw!r} not found (checked {raw!r} and {str(candidate)!r})")


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.app and args.session is not None:
        parser.error("--app cannot be combined with --session")
    try:
        layout_path = _resolve_layout_path(args.layout)
        with layout_path.open(encoding="utf-8") as layout_file:
            data = yaml.safe_load(layout_file)
        if isinstance(data, dict) and isinstance(data.get("workspaces"), list):
            for ws in data["workspaces"]:
                if isinstance(ws, dict) and isinstance(ws.get("name"), str) and "$" in ws["name"]:
                    raise ValueError(f"workspace name {ws['name']!r} contains variables; use literal names")
        expanded = process_node(data, dict(os.environ), {}, app_mode=args.app)
        actions = _workspace_actions(data, args.workspace_action)
        # Compute the top-level default action as a fallback for names selected
        # via --workspace that are not in the YAML (and thus have no entry in
        # the actions dict from _workspace_actions).
        default_action = data.get("workspace-action", "add") if isinstance(data, dict) else "add"
        # Determine missing selected names per workspace: a name absent from
        # the YAML is allowed only when its effective action is "delete".
        names = _selected_workspace_names(data, args.workspace_names, require_yaml_names=False)
        actions = {name: actions.get(name, args.workspace_action or default_action) for name in names}
        if args.workspace_names:
            yaml_names = {
                w["name"]
                for w in (data.get("workspaces", []) if isinstance(data, dict) else [])
                if isinstance(w, dict) and isinstance(w.get("name"), str)
            }
            missing = sorted(name for name in names if name not in yaml_names and actions[name] != "delete")
            if missing:
                raise ValueError(f"selected workspace(s) missing from YAML: {', '.join(missing)}")
        if isinstance(expanded, dict) and "workspaces" in expanded:
            selected = set(args.workspace_names) if args.workspace_names else None
            expanded["workspaces"] = [
                workspace
                for workspace in expanded.get("workspaces", [])
                if isinstance(workspace, dict)
                and actions.get(workspace.get("name")) != "delete"
                and (selected is None or workspace.get("name") in selected)
            ]
    except (OSError, yaml.YAMLError, ValueError) as exc:
        print(f"hs-smart-apply: {exc}", file=sys.stderr)
        return 1

    if args.print or args.dry_run:
        dump_layout(expanded, sys.stdout)
        return 0

    if args.app:
        from . import app_backend

        try:
            return app_backend.apply(expanded, actions)
        except (OSError, RuntimeError, ValueError, KeyError) as exc:
            print(f"hs-smart-apply: app backend: {exc}", file=sys.stderr)
            return 1

    return spreader_backend.apply(expanded, actions, names, args.session, data)


if __name__ == "__main__":
    raise SystemExit(main())
