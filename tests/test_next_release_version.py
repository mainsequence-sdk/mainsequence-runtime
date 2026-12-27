"""The next version `development` declares after a final release."""

from __future__ import annotations

import pathlib

import pytest
from packaging.version import Version

from scripts import dev_release_version, next_release_version

CHANGELOG = "# Changelog\n\n## 0.1.0\n\nFirst version.\n"


def test_the_patch_number_is_raised_after_the_release() -> None:
    assert next_release_version.next_release(Version("0.1.0"), Version("0.1.0")) == "0.1.1"
    assert next_release_version.next_release(Version("1.4.9"), Version("1.4.9")) == "1.4.10"


def test_nothing_is_declared_when_development_is_already_ahead() -> None:
    assert next_release_version.next_release(Version("0.1.1"), Version("0.1.0")) is None
    assert next_release_version.next_release(Version("0.2.0"), Version("0.1.0")) is None


def test_a_declared_version_behind_the_release_is_refused() -> None:
    with pytest.raises(dev_release_version.DevVersionError):
        next_release_version.next_release(Version("0.1.0"), Version("0.1.1"))


@pytest.mark.parametrize("released", ["0.1.0.dev1", "0.1.0rc1", "0.1.0.post1", "nonsense"])
def test_the_released_version_must_be_final(released: str) -> None:
    with pytest.raises(dev_release_version.DevVersionError):
        next_release_version.released_version(released)


def test_the_changelog_gets_an_empty_heading_above_the_newest_one() -> None:
    assert next_release_version.add_changelog_heading(CHANGELOG, "0.1.1") == (
        "# Changelog\n\n## 0.1.1\n\n## 0.1.0\n\nFirst version.\n"
    )


def test_the_changelog_heading_is_added_once() -> None:
    once = next_release_version.add_changelog_heading(CHANGELOG, "0.1.1")

    assert next_release_version.add_changelog_heading(once, "0.1.1") == once


def test_a_changelog_without_a_version_heading_is_refused() -> None:
    with pytest.raises(dev_release_version.DevVersionError):
        next_release_version.add_changelog_heading("# Changelog\n", "0.1.1")


def _repository(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, declared: str) -> None:
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text(f'[project]\nname = "x"\nversion = "{declared}"\n', encoding="utf-8")
    (tmp_path / "CHANGELOG.md").write_text(CHANGELOG, encoding="utf-8")
    monkeypatch.setattr(next_release_version, "PYPROJECT", pyproject)
    monkeypatch.setattr(next_release_version, "CHANGELOG", tmp_path / "CHANGELOG.md")


def test_write_declares_the_next_release(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _repository(tmp_path, monkeypatch, "0.1.0")

    assert next_release_version.main(["--released", "0.1.0", "--write"]) == 0

    assert capsys.readouterr().out == "0.1.1\n"
    assert 'version = "0.1.1"' in (tmp_path / "pyproject.toml").read_text(encoding="utf-8")
    assert (
        (tmp_path / "CHANGELOG.md")
        .read_text(encoding="utf-8")
        .startswith("# Changelog\n\n## 0.1.1\n\n## 0.1.0\n")
    )


def test_write_changes_nothing_when_development_is_ahead(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _repository(tmp_path, monkeypatch, "0.2.0")

    assert next_release_version.main(["--released", "0.1.0", "--write"]) == 0

    assert capsys.readouterr().out == ""
    assert 'version = "0.2.0"' in (tmp_path / "pyproject.toml").read_text(encoding="utf-8")
    assert (tmp_path / "CHANGELOG.md").read_text(encoding="utf-8") == CHANGELOG
