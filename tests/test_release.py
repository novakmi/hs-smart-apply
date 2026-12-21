import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("release", Path(__file__).parents[1] / "scripts" / "release.py")
assert spec and spec.loader
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


def test_prepare_release_reads_only_requested_version(tmp_path, monkeypatch):
    changelog = tmp_path / "CHANGELOG.md"
    contents = "# Changelog\n\n## 0.2.0\n\n### Fixed\n\n- New fix.\n\n## 0.1.0\n\n- Old feature.\n"
    changelog.write_text(contents, encoding="utf-8")
    monkeypatch.setattr(release, "CHANGELOG_PATH", changelog)
    monkeypatch.setattr(release, "_run", lambda *args: pytest.fail("must not change the changelog"))

    assert release._prepare_release_notes("example", "0.2.0") == changelog
    assert release._release_notes(changelog, "example", "0.2.0") == ("example 0.2.0", "### Fixed\n\n- New fix.")
    assert changelog.read_text(encoding="utf-8") == contents


def test_prepare_release_rejects_missing_empty_or_duplicate_version(tmp_path, monkeypatch):
    changelog = tmp_path / "CHANGELOG.md"
    monkeypatch.setattr(release, "CHANGELOG_PATH", changelog)
    for contents in ("# Changelog\n", "# Changelog\n\n## 0.2.0\n"):
        changelog.write_text(contents, encoding="utf-8")
        with pytest.raises(release.ReleaseError, match="no notes"):
            release._prepare_release_notes("example", "0.2.0")
    changelog.write_text("# Changelog\n\n## 0.2.0\n\n- First.\n\n## 0.2.0\n\n- Second.\n", encoding="utf-8")
    with pytest.raises(release.ReleaseError, match="Duplicate"):
        release._prepare_release_notes("example", "0.2.0")
