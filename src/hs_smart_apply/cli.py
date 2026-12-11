"""Command line interface for hs-smart-apply."""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import yaml

from ._version import __version__

_VARIABLE = re.compile(r"\$([a-zA-Z_]\w*)|\$\{\s*([a-zA-Z_]\w*)(?::?-([^}]*))?\s*\}")

_CONTAINER_TYPES = ("lxc", "docker", "podman")
_CONTAINER_SPEC_KEYS = {"type", "name", "user", "workdir"}


def expand_str(value: Any, scope: dict[str, Any]) -> Any:
    """Expand tilde and shell-style variables using a layout scope."""
    if not isinstance(value, str):
        return value
    value = os.path.expanduser(value)

    def replace(match: re.Match[str]) -> str:
        name = match.group(1) or match.group(2)
        default = match.group(3)
        current = scope.get(name)
        if current is not None and default is not None and current == "":
            return default
        if current is not None:
            return str(current)
        return match.group(0)

    return _VARIABLE.sub(replace, value)


def _node_commands(node: dict[str, Any], scope: dict[str, Any]) -> list[str]:
    value = node.get("commands", [])
    if not isinstance(value, list):
        return []
    commands = []
    for item in value:
        if isinstance(item, str):
            commands.append(expand_str(item, scope))
        elif isinstance(item, dict) and isinstance(item.get("commands"), str):
            commands.append(expand_str(item["commands"], scope))
    return commands


def _node_after_clear_commands(node: dict[str, Any], scope: dict[str, Any]) -> list[str]:
    """Expand commands intended to run after the optional clear command."""
    value = node.get("commands_after_clear", [])
    if not isinstance(value, list):
        return []
    return [expand_str(item, scope) for item in value if isinstance(item, str)]


def _resolve_locals(raw_locals: Any, parent_locals: dict[str, Any], where: str) -> dict[str, Any]:
    """Resolve local references recursively, reporting cycles with their chain."""
    if not isinstance(raw_locals, dict):
        return parent_locals.copy()

    resolved = parent_locals.copy()
    resolving: list[str] = []
    completed: set[str] = set()

    def resolve(name: str) -> Any:
        if name in completed:
            return resolved[name]
        if name in resolved and name not in raw_locals:
            return resolved[name]
        if name in resolving:
            start = resolving.index(name)
            cycle = " -> ".join([*resolving[start:], name])
            raise ValueError(f"local variable cycle at {where}: {cycle}")
        if name not in raw_locals:
            return None

        resolving.append(name)
        value = raw_locals[name]
        if isinstance(value, str):

            def replace(match: re.Match[str]) -> str:
                ref = match.group(1) or match.group(2)
                default = match.group(3)
                if ref not in raw_locals and ref not in parent_locals:
                    return match.group(0)
                current = resolve(ref)
                if default is not None and (current is None or current == ""):
                    return default
                return str(current)

            value = _VARIABLE.sub(replace, value)
        resolving.pop()
        resolved[name] = value
        completed.add(name)
        return value

    for local_name in raw_locals:
        resolve(local_name)
    return resolved


def _resolve_environment(
    raw_env: dict[str, Any],
    process_env: dict[str, Any],
    where: str,
    *,
    preserve_unknown: bool = False,
) -> dict[str, Any]:
    """Resolve declared env references, optionally leaving runtime refs intact."""
    resolved: dict[str, Any] = {}
    resolving: list[str] = []

    def expand_home(value: str) -> str:
        if value == "~" or value.startswith("~/"):
            home = process_env.get("HOME") or os.path.expanduser("~")
            return f"{home}{value[1:]}"
        return os.path.expanduser(value)

    def preserve_home(value: str) -> str:
        if value == "~" or value.startswith("~/"):
            return f"${{HOME}}{value[1:]}"
        return value

    def resolve(name: str) -> Any:
        if name in resolved:
            return resolved[name]
        if name in resolving:
            start = resolving.index(name)
            cycle = " -> ".join([*resolving[start:], name])
            raise ValueError(f"environment variable cycle at {where}: {cycle}")

        value = raw_env[name]
        if not isinstance(value, str):
            resolved[name] = value
            return value

        if not preserve_unknown:
            value = expand_home(value)
        else:
            value = preserve_home(value)
        resolving.append(name)

        def replace(match: re.Match[str]) -> str:
            ref = match.group(1) or match.group(2)
            default = match.group(3)
            if ref in raw_env and ref != name:
                current = resolve(ref)
            elif ref in process_env:
                current = process_env[ref]
            elif ref == name and default is not None:
                current = None
            elif preserve_unknown:
                return match.group(0)
            else:
                current = None

            if current is None or (default is not None and current == ""):
                if default is not None and not preserve_unknown:
                    return default
                return match.group(0)
            return str(current)

        value = _VARIABLE.sub(replace, value)
        if not preserve_unknown:
            value = expand_home(value)
        else:
            value = preserve_home(value)
        resolving.pop()
        resolved[name] = value
        return value

    for variable in raw_env:
        resolve(variable)
    return resolved


def _shell_double_quote(value: Any) -> str:
    """Quote a container env value while preserving runtime shell expansion."""
    value = str(value).replace("\\", "\\\\").replace('"', '\\"').replace("`", "\\`")
    return f'"{value}"'


def _parse_container(raw: Any, scope: dict[str, Any], where: str) -> dict[str, str | None]:
    """Validate a container declaration and resolve its values against `scope`."""
    spec: dict[str, str | None] = {}
    if isinstance(raw, str):
        expanded = expand_str(raw, scope)
        ctype, separator, name = expanded.partition("@")
        spec["type"] = ctype.strip()
        spec["name"] = name.strip() if separator and name.strip() else None
    elif isinstance(raw, dict):
        unknown = sorted(set(raw) - _CONTAINER_SPEC_KEYS)
        if unknown:
            raise ValueError(f"unsupported container keys {unknown} at {where}")
        ctype = raw.get("type")
        if not isinstance(ctype, str) or not ctype.strip():
            raise ValueError(f"container spec needs a 'type' key at {where}")
        spec["type"] = ctype.strip()
        for key in _CONTAINER_SPEC_KEYS - {"type"}:
            value = raw.get(key)
            spec[key] = None if value is None else str(expand_str(value, scope))
    else:
        raise ValueError(f"container must be '<type>@<name>', a type name, or a mapping at {where}; got {raw!r}")
    if spec["type"] not in _CONTAINER_TYPES:
        supported = ", ".join(_CONTAINER_TYPES)
        raise ValueError(f"unknown container type {spec['type']!r} at {where}; expected one of: {supported}")
    return spec


def _container_name(spec: dict[str, str | None], names: list[str], scope: dict[str, Any], where: str) -> str:
    """Resolve the container instance name: explicit spec name, then ancestor names."""
    for candidate in (spec.get("name"), *reversed(names)):
        if isinstance(candidate, str):
            resolved = expand_str(candidate, scope)
            if resolved:
                return resolved
    raise ValueError(
        f"no container name resolved at {where}; name the workspace/tab/pane or declare container: '<type>@<name>'"
    )


def _container_prefix(spec: dict[str, str | None], name: str, where: str) -> str:
    """Build the exec invocation prefix for the declared container type."""
    ctype = spec["type"] or ""
    user = spec.get("user")
    if user:
        if ctype == "lxc":
            # LXD starts exec as root by default; use sudo to select the user
            # while retaining the wrapper's environment and shell setup.
            return f"lxc exec {shlex.quote(name)} -- sudo --user {shlex.quote(user)} --set-home --"
        return f"{ctype} exec -it --user {shlex.quote(user)} {shlex.quote(name)}"
    if ctype == "lxc":
        return f"lxc exec {shlex.quote(name)} --"
    return f"{ctype} exec -it {shlex.quote(name)}"


def _container_command(
    spec: dict[str, str | None],
    commands: list[str],
    name: str,
    where: str,
) -> str:
    """Wrap leaf commands into a container exec that ends in an interactive shell."""
    base = _container_prefix(spec, name, where)
    workdir = spec.get("workdir")
    script_lines = [
        'source "$HOME/.bashrc" 2>/dev/null || true',
    ]
    if workdir:
        script_lines.append(f"cd {shlex.quote(workdir)}")
    script_lines.extend(commands)
    # Pass the setup directly to the container shell; no shared temporary
    # rcfile is needed, and the final shell inherits the setup environment.
    script_lines.append("exec bash -i")
    script = "\n".join(script_lines)
    return f"{base} bash -c {shlex.quote(script)}"


def _expand_pane_layout(expression: Any, panes: Any, where: str) -> list[dict[str, Any]]:
    """Parse a binary split tree and produce herdr-spreader pane definitions."""
    if not isinstance(expression, str) or not expression.strip():
        raise ValueError(f"layout must be a nonempty string at {where}")
    if len(expression) > 1000:
        raise ValueError(f"layout is too long at {where}")
    tokens = [char for char in expression if not char.isspace()]
    pos = 0
    leaves = 0

    def parse(depth: int = 0) -> Any:
        nonlocal pos, leaves
        if depth > 100:
            raise ValueError(f"layout nesting too deep at {where}")

        def atom() -> Any:
            nonlocal pos, leaves
            if pos < len(tokens) and tokens[pos] == "1":
                pos += 1
                index = leaves
                leaves += 1
                return index
            if pos < len(tokens) and tokens[pos] == "(":
                pos += 1
                result = parse(depth + 1)
                if pos >= len(tokens) or tokens[pos] != ")":
                    raise ValueError(f"missing closing parenthesis in layout at {where}")
                pos += 1
                return result
            raise ValueError(f"expected 1 or ( in layout at {where}")

        result = atom()
        while pos < len(tokens) and tokens[pos] in ("|", "-"):
            op = tokens[pos]
            pos += 1
            result = (op, result, atom())
        return result

    tree = parse()
    if pos != len(tokens):
        raise ValueError(f"unexpected character in layout at {where}")
    if not isinstance(panes, list) or len(panes) != leaves or any(not isinstance(p, dict) for p in panes):
        raise ValueError(f"layout specifies {leaves} panes; panes must contain exactly {leaves} mappings at {where}")
    if any(any(k in pane for k in ("split", "from", "ratio")) for pane in panes):
        raise ValueError(f"layout cannot be combined with pane split, from, or ratio at {where}")
    used = {pane.get("id") for pane in panes if isinstance(pane.get("id"), str)}
    ids = []
    for i, pane in enumerate(panes):
        pane_id = pane.get("id")
        if pane_id is None:
            pane_id = f"hs_layout_{i + 1}"
            while pane_id in used:
                pane_id += "_"
        if not isinstance(pane_id, str) or not pane_id:
            raise ValueError(f"pane id must be a nonempty string at {where}")
        ids.append(pane_id)
        used.add(pane_id)
    if len(set(ids)) != len(ids):
        raise ValueError(f"duplicate pane id at {where}")

    def first(node: Any) -> int:
        return node if isinstance(node, int) else first(node[1])

    output = [{**panes[0], "id": ids[0]}]

    def emit(node: Any) -> None:
        if isinstance(node, int):
            return
        op, left, right = node
        source, target = first(left), first(right)
        output.append(
            {
                **panes[target],
                "id": ids[target],
                "from": ids[source],
                "split": "right" if op == "|" else "down",
                "ratio": 0.5,
            }
        )
        emit(left)
        emit(right)

    emit(tree)
    return output


def process_node(
    node: Any,
    parent_env: dict[str, Any],
    parent_locals: dict[str, Any],
    parent_commands: list[str] | None = None,
    *,
    is_root: bool = True,
    parent_container: dict[str, str | None] | None = None,
    parent_names: list[str] | None = None,
    parent_path: str = "",
    process_environment: dict[str, Any] | None = None,
    parent_clear: bool = False,
    parent_after_clear_commands: list[str] | None = None,
    parent_env_commands: list[str] | None = None,
) -> Any:
    """Expand scopes, wrap container panes, export shared env, and bubble commands to panes."""
    if process_environment is None:
        process_environment = parent_env if is_root else {}
        if is_root:
            parent_env = {}
    commands = list(parent_commands or [])
    after_clear_commands = list(parent_after_clear_commands or [])
    env_commands = list(parent_env_commands or [])
    if isinstance(node, list):
        processed = []
        for index, item in enumerate(node):
            processed.append(
                process_node(
                    item,
                    parent_env,
                    parent_locals,
                    commands,
                    is_root=False,
                    parent_container=parent_container,
                    parent_names=parent_names,
                    parent_path=f"{parent_path}[{index}]",
                    process_environment=process_environment,
                    parent_clear=parent_clear,
                    parent_after_clear_commands=after_clear_commands,
                    parent_env_commands=env_commands,
                )
            )
        return processed
    if not isinstance(node, dict):
        env_scope = _resolve_environment(parent_env, process_environment, f"layout{parent_path}")
        return expand_str(node, {**env_scope, **parent_locals})

    env = parent_env.copy()
    raw_env = node.get("env")
    if isinstance(raw_env, dict):
        env.update(raw_env)
    raw_locals = node.get("locals")
    where = f"layout{parent_path}"
    locals_ = _resolve_locals(raw_locals, parent_locals, where)
    scope = locals_
    clear = node.get("clear", parent_clear)
    if not isinstance(clear, bool):
        raise ValueError(f"clear must be a boolean at {where}")
    raw_container = node.get("container")
    if "container" in node:
        container = _parse_container(raw_container, scope, where) if raw_container is not None else None
    else:
        container = parent_container
    if isinstance(raw_env, dict):
        # Herdr workspace env is not inherited by every split pane. Bubble
        # exports with the pane command so each shell, including container
        # shells, receives the scoped values before its setup commands run.
        shell_env = _resolve_environment(env, {}, where, preserve_unknown=True)
        for variable in raw_env:
            if not isinstance(variable, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", variable):
                raise ValueError(f"invalid environment variable name {variable!r} at {where}")
            env_commands.append(f"export {variable}={_shell_double_quote(shell_env[variable])}")

    names = list(parent_names or [])
    own_name = node.get("name")
    if not isinstance(own_name, str):
        own_name = node.get("label")
    if isinstance(own_name, str):
        names.append(own_name)

    commands.extend(_node_commands(node, scope))
    after_clear_commands.extend(_node_after_clear_commands(node, scope))

    result: dict[str, Any] = {}
    pane_layout = node.get("layout")
    if "layout" in node:
        if "panes" not in node:
            raise ValueError(f"layout requires panes at {where}")
        pane_layout = _expand_pane_layout(pane_layout, node["panes"], where)
    for key, value in node.items():
        if key in (
            "commands",
            "commands_after_clear",
            "locals",
            "container",
            "env",
            "clear",
            "workspace-action",
            "layout",
        ):
            continue
        if key == "panes" and "layout" in node:
            value = pane_layout
        if key == "wait_for" and isinstance(value, dict):
            env_scope = _resolve_environment(env, process_environment, where)
            result[key] = {k: expand_str(v, {**env_scope, **locals_}) for k, v in value.items()}
            continue
        result[key] = process_node(
            value,
            env,
            locals_,
            commands,
            is_root=False,
            parent_container=container,
            parent_names=names,
            parent_path=f"{parent_path}.{key}",
            process_environment=process_environment,
            parent_clear=clear,
            parent_after_clear_commands=after_clear_commands,
            parent_env_commands=env_commands,
        )

    if any(key in node for key in ("panes", "tabs", "workspaces")):
        return result
    commands = [*env_commands, *commands]
    if clear:
        commands.append("clear")
    commands.extend(after_clear_commands)
    if container is not None:
        name = _container_name(container, names, scope, where)
        result["command"] = _container_command(container, commands, name, where)
    elif commands:
        result["command"] = " && ".join(commands)
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hs-smart-apply", description="Expand scoped variables and commands in a herdr-spreader YAML layout."
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--session",
        help="Apply the layout to this named Herdr session (defaults to Herdr's selected/default session).",
    )
    parser.add_argument("--workspace-action", choices=("add", "keep", "delete", "replace"))
    parser.add_argument(
        "--workspace",
        action="append",
        dest="workspace_names",
        metavar="NAME",
        help="Workspace name to target; repeat to select multiple. Defaults to names in the YAML.",
    )
    parser.add_argument("layout", type=Path, help="Path to the layout YAML file.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("-p", "--print", action="store_true", help="Print expanded YAML and exit.")
    mode.add_argument("-d", "--dry-run", action="store_true", help="Print expanded YAML without applying it.")
    return parser


class _LayoutDumper(yaml.SafeDumper):
    """Keep multiline shell commands readable in generated YAML."""


def _represent_layout_string(dumper: yaml.SafeDumper, value: str) -> yaml.ScalarNode:
    style = "|" if "\n" in value else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", value, style=style)


_LayoutDumper.add_representer(str, _represent_layout_string)


def _dump_layout(data: Any, stream: Any) -> None:
    yaml.dump(data, stream, Dumper=_LayoutDumper, sort_keys=False)


def _selected_workspace_names(data: Any, selected: list[str] | None, *, require_yaml_names: bool = True) -> list[str]:
    workspaces = data.get("workspaces", []) if isinstance(data, dict) else []
    yaml_names = [w["name"] for w in workspaces if isinstance(w, dict) and isinstance(w.get("name"), str)]
    names = selected if selected else yaml_names
    missing = set(names) - set(yaml_names)
    if missing and selected and require_yaml_names:
        raise ValueError(f"selected workspace(s) missing from YAML: {', '.join(sorted(missing))}")
    return list(dict.fromkeys(names))


def _workspace_actions(data: Any, override: str | None) -> dict[str, str]:
    if not isinstance(data, dict):
        return {}
    default_action = data.get("workspace-action", "add")
    valid = {"add", "keep", "delete", "replace"}
    if not isinstance(default_action, str) or default_action not in valid:
        raise ValueError("top-level workspace-action must be add, keep, delete, or replace")
    actions = {}
    for workspace in data.get("workspaces", []):
        if not isinstance(workspace, dict) or not isinstance(workspace.get("name"), str):
            continue
        action = override or workspace.get("workspace-action", default_action)
        if not isinstance(action, str) or action not in valid:
            raise ValueError(f"invalid workspace-action for {workspace['name']!r}")
        actions[workspace["name"]] = action
    return actions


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


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        with args.layout.open(encoding="utf-8") as layout_file:
            data = yaml.safe_load(layout_file)
        expanded = process_node(data, dict(os.environ), {})
        actions = _workspace_actions(data, args.workspace_action)
        names = _selected_workspace_names(
            data,
            args.workspace_names,
            require_yaml_names=not all(action == "delete" for action in actions.values()),
        )
        default_action = data.get("workspace-action", "add") if isinstance(data, dict) else "add"
        actions = {name: actions.get(name, args.workspace_action or default_action) for name in names}
        if isinstance(expanded, dict) and "workspaces" in expanded:
            expanded["workspaces"] = [
                workspace
                for workspace in expanded.get("workspaces", [])
                if isinstance(workspace, dict)
                and (
                    workspace.get("name") in args.workspace_names
                    if args.workspace_names
                    else workspace.get("name") is None or actions.get(workspace.get("name")) != "delete"
                )
                and actions.get(workspace.get("name")) != "delete"
            ]
    except (OSError, yaml.YAMLError, ValueError) as exc:
        print(f"hs-smart-apply: {exc}", file=sys.stderr)
        return 1

    if args.print or args.dry_run:
        _dump_layout(expanded, sys.stdout)
        return 0

    tmp_name: str | None = None
    try:
        apply_env = dict(os.environ)
        if args.session:
            config_dir = Path(apply_env.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "herdr"
            socket_path = (
                config_dir / "herdr.sock"
                if args.session == "default"
                else config_dir / "sessions" / args.session / "herdr.sock"
            )
            apply_env["HERDR_SOCKET_PATH"] = str(socket_path)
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
        if not names and isinstance(data, dict) and "workspaces" in data:
            print("No workspaces to add.")
            return 0
        with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", encoding="utf-8", delete=False) as tmp:
            _dump_layout(expanded, tmp)
            tmp_name = tmp.name
        for name in names:
            verb = "Adding replacement for" if actions[name] == "replace" else "Adding"
            print(f"{verb} workspace: {name}")
        completed = subprocess.run(["herdr-spreader", "apply", "--file", tmp_name], check=False, env=apply_env)
        return completed.returncode
    except (OSError, RuntimeError) as exc:
        print(f"hs-smart-apply: {exc}", file=sys.stderr)
        return 1
    finally:
        if tmp_name is not None:
            Path(tmp_name).unlink(missing_ok=True)


if __name__ == "__main__":
    raise SystemExit(main())
