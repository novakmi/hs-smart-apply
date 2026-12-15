import pytest

from hs_smart_apply import app_backend, spreader_backend
from hs_smart_apply.layout import _workspace_actions


def test_rerun_is_yaml_action():
    assert _workspace_actions({"workspace-action": "rerun", "workspaces": [{"name": "x"}]}, None) == {"x": "rerun"}


def test_app_rerun_matches_tabs_and_pane_order(monkeypatch):
    calls = []
    state = {
        "spaces": [
            {
                "name": "demo",
                "id": "s1",
                "tabs": [
                    {"name": "main", "terminals": [{"pane": "p1", "terminal": "t1"}, {"pane": "p2", "terminal": "t2"}]}
                ],
            }
        ]
    }

    def run(args):
        calls.append(args)
        if args == ["herdr-app", "ls"]:
            return state
        if args[:2] == ["hc", "get"]:
            return {"pid": 10, "foreground": {"pid": 10}, "state": "live"}
        return {}

    monkeypatch.setattr(app_backend, "_run", run)
    layout = {
        "workspaces": [
            {"name": "demo", "tabs": [{"label": "main", "panes": [{"command": "first"}, {"command": "second"}]}]}
        ]
    }
    assert app_backend.apply(layout, {"demo": "rerun"}) == 0
    assert [c[-2:] for c in calls if c[:2] == ["hc", "send"]] == [["t1", "first"], ["t2", "second"]]


def test_app_rerun_rejects_busy_before_sending(monkeypatch):
    calls = []
    state = {
        "spaces": [
            {
                "name": "demo",
                "id": "s1",
                "tabs": [
                    {"name": "main", "terminals": [{"pane": "p1", "terminal": "t1"}, {"pane": "p2", "terminal": "t2"}]}
                ],
            }
        ]
    }

    def run(args):
        calls.append(args)
        if args == ["herdr-app", "ls"]:
            return state
        return {"pid": 10, "foreground": {"pid": 20 if args[-1] == "t2" else 10}, "state": "live"}

    monkeypatch.setattr(app_backend, "_run", run)
    layout = {"workspaces": [{"name": "demo", "tabs": [{"label": "main", "panes": [{"command": "first"}, {}]}]}]}
    with pytest.raises(ValueError, match="busy"):
        app_backend.apply(layout, {"demo": "rerun"})
    assert not any(c[:2] == ["hc", "send"] for c in calls)


def test_spreader_rerun_rejects_ambiguous_workspace(monkeypatch):
    monkeypatch.setattr(
        spreader_backend, "_query", lambda *a: {"snapshot": {"workspaces": [], "tabs": [], "layouts": []}}
    )
    with pytest.raises(RuntimeError, match="uniquely"):
        spreader_backend._prepare_rerun({"workspaces": [{"name": "demo"}]}, {"demo": "rerun"}, {})
