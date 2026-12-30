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
    assert any(
        c[:3] == ["hc", "send", "--json"] and c[-1] == "echo second"
        for c in calls
    )


def test_app_split_pane_cds_only_when_path_differs_from_source(monkeypatch):
    calls = []
    split_count = 0
    state = {"spaces": []}

    def fake_run(argv, **kwargs):
        nonlocal split_count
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
                split_count += 1
                value = {"pane": f"p{split_count + 1}", "terminal": f"t{split_count + 1}"}
            else:
                value = {}
            return SimpleNamespace(returncode=0, stdout=json.dumps(value), stderr="")
        return SimpleNamespace(returncode=0, stdout="{}", stderr="")

    monkeypatch.setattr(app_backend.subprocess, "run", fake_run)
    layout = {
        "workspaces": [
            {
                "name": "demo",
                "root": "/repo",
                "tabs": [
                    {
                        "label": "shell",
                        "panes": [
                            {"id": "api", "cwd": "services/api", "command": "echo api"},
                            {"command": "echo root"},
                            {"command": "echo still-root"},
                            {"from": "api", "cwd": "services/web", "command": "echo web"},
                        ],
                    }
                ],
            }
        ]
    }
    assert app_backend.apply(layout, {"demo": "add"}) == 0
    sent = [c[-1] for c in calls if c[:3] == ["hc", "send", "--json"]]
    assert sent == [
        "echo api",
        "cd /repo && echo root",
        "echo still-root",
        "cd /repo/services/web && echo web",
    ]


def test_unsupported_layout_is_rejected_before_app_changes(monkeypatch):
    monkeypatch.setattr(app_backend.subprocess, "run", lambda *a, **kw: pytest.fail("must validate before calling app"))
    with pytest.raises(ValueError, match="ratios"):
        app_backend.apply({"workspaces": [{"name": "x", "tabs": [{"panes": [{}, {"ratio": 0.3}]}]}]}, {"x": "replace"})


def test_app_session_combination_is_rejected():
    with pytest.raises(SystemExit) as exc:
        main(["--app", "--session", "demo", "example.yaml"])
    assert exc.value.code == 2


def test_app_expands_paths_and_container_fields_but_preserves_shell_commands(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", "/host/home")
    monkeypatch.setenv("APP_CONTAINER", "demo-container")
    monkeypatch.setenv("APP_USER", "demo-user")
    captured = {}

    def apply(layout, actions):
        captured["layout"] = layout
        return 0

    monkeypatch.setattr(app_backend, "apply", apply)
    layout = tmp_path / "layout.yaml"
    layout.write_text(
        "env:\n  APP_DIR: '$HOME/project'\n"
        "locals:\n  local_dir: '$HOME/local'\n"
        "workspaces:\n  - name: demo\n    root: '$local_dir'\n"
        "    tabs:\n      - cwd: '$APP_DIR'\n        panes:\n"
        "          - cwd: '${HOME}/pane'\n"
        "            container:\n              type: docker\n"
        "              name: '$APP_CONTAINER'\n              user: '$APP_USER'\n"
        "              workdir: '$APP_DIR'\n"
        "            commands: ['echo $HOME $local_dir']\n",
        encoding="utf-8",
    )
    assert main(["--app", str(layout)]) == 0
    workspace = captured["layout"]["workspaces"][0]
    tab = workspace["tabs"][0]
    pane = tab["panes"][0]
    assert workspace["root"] == "/host/home/local"
    assert tab["cwd"] == "/host/home/project"
    assert pane["cwd"] == "/host/home/pane"
    assert "docker exec -it --user demo-user demo-container" in pane["command"]
    assert "cd /host/home/project" in pane["command"]
    assert "echo $HOME $HOME/local" in pane["command"]
    assert 'export APP_DIR="$HOME/project"' in pane["command"]


def test_app_expands_compact_container_from_process_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("APP_CONTAINER", "demo-container")
    captured = {}
    monkeypatch.setattr(app_backend, "apply", lambda layout, actions: captured.setdefault("layout", layout) and 0)
    layout = tmp_path / "layout.yaml"
    layout.write_text(
        "workspaces:\n  - name: demo\n    container: 'docker@$APP_CONTAINER'\n    tabs:\n      - panes: [{}]\n",
        encoding="utf-8",
    )
    assert main(["--app", str(layout)]) == 0
    command = captured["layout"]["workspaces"][0]["tabs"][0]["panes"][0]["command"]
    assert command.startswith("docker exec -it demo-container ")
