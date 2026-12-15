"""Experimental matching and shell checks for rerunning workspace commands."""

from __future__ import annotations

from typing import Any


def match_tabs(
    workspace: dict[str, Any], live_tabs: list[dict[str, Any]], label_key: str
) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    configured = workspace.get("tabs", [])
    if len(configured) != len(live_tabs):
        raise ValueError(f"workspace {workspace['name']!r}: tab count differs")
    names = [tab.get("label") for tab in configured]
    if any(not isinstance(name, str) or not name for name in names) or len(set(names)) != len(names):
        raise ValueError(f"workspace {workspace['name']!r}: tab labels must be nonempty and unique for rerun")
    result = []
    for tab in configured:
        matches = [live for live in live_tabs if live.get(label_key) == tab["label"]]
        if len(matches) != 1:
            raise ValueError(f"cannot uniquely match tab {tab['label']!r}")
        result.append((tab, matches[0]))
    return result


def shell_is_idle(pid: Any, foreground: Any, state: Any = "live") -> bool:
    return (
        isinstance(pid, int)
        and pid > 0
        and isinstance(foreground, dict)
        and foreground.get("pid") == pid
        and state == "live"
    )
