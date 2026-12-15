import json
from types import SimpleNamespace

import pytest

from hs_smart_apply import app_backend
from hs_smart_apply.cli import main


def test_app_applies_layout_with_branching_and_commands(monkeypatch):
    calls = []
    tab_count = 0
    state = {"spaces": []}

    def fake_run(argv, **kwargs):
        nonlocal tab_count
        calls.append(argv)
        if argv == ["herdr-app", "ls"]:
            return SimpleNamespace(returncode=0, stdout=json.dumps(state), stderr="")
        if argv[:2] == ["herdr-app", "do"]:
            action, args = argv[2], json.loads(argv[3])
            if action == "space.new":
                state["spaces"].append(
                    {
                        "id": "sp1",
                        "name": args["name"],
                        "tabs": [{"id": "tb1", "terminals": [{"pane": "p1", "terminal": "t1"}]}],
                    }
                )
                value = {"space": "sp1", "tab": "tb1", "terminal": "t1"}
            elif action == "pane.split":
                tab_count += 1
                value = {"pane": f"p{tab_count + 1}", "terminal": f"t{tab_count + 1}"}
            else:
                value = {}
            return SimpleNamespace(returncode=0, stdout=json.dumps(value), stderr="")
        return SimpleNamespace(returncode=0, stdout="{}", stderr="")

    monkeypatch.setattr(app_backend.subprocess, "run", fake_run)
    layout = {
        "workspaces": [
            {
                "name": "demo",
                "tabs": [
                    {
                        "label": "shell",
                        "panes": [
                            {"id": "first", "command": "echo hello", "focus": True},
                            {"from": "first", "split": "down", "ratio": 0.5, "command": "echo second"},
                        ],
                    }
                ],
            }
        ]
    }
    assert app_backend.apply(layout, {"demo": "add"}) == 0
    assert [c[2] for c in calls if c[:2] == ["herdr-app", "do"]] == ["space.new", "pane.split", "pane.focus"]
    assert any(c[:3] == ["hc", "send", "--json"] and c[-1] == "echo second" for c in calls)


def test_unsupported_layout_is_rejected_before_app_changes(monkeypatch):
    monkeypatch.setattr(app_backend.subprocess, "run", lambda *a, **kw: pytest.fail("must validate before calling app"))
    with pytest.raises(ValueError, match="ratios"):
        app_backend.apply({"workspaces": [{"name": "x", "tabs": [{"panes": [{}, {"ratio": 0.3}]}]}]}, {"x": "replace"})


def test_app_session_combination_is_rejected():
    with pytest.raises(SystemExit) as exc:
        main(["--app", "--session", "demo", "example.yaml"])
    assert exc.value.code == 2
