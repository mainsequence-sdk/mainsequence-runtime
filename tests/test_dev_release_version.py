"""The version the publishing workflows compute."""

from __future__ import annotations

import pytest
from packaging.version import Version

from scripts import dev_release_version


def _files(*, yanked: bool = False) -> list[dict[str, object]]:
    return [{"filename": "mainsequence_runtime-x-py3-none-any.whl", "yanked": yanked}]


def test_latest_final_ignores_development_pre_and_unavailable_releases() -> None:
    releases = {
        "0.1.0": _files(),
        "0.1.1.dev4": _files(),
        "0.2.0rc1": _files(),
        "0.1.0.post1": _files(),
        "0.3.0": [],
        "0.4.0": _files(yanked=True),
        "not-a-version": _files(),
    }

    assert dev_release_version.latest_final_version(releases) == Version("0.1.0")


def test_latest_final_is_none_before_the_first_release() -> None:
    assert dev_release_version.latest_final_version({}) is None
    assert dev_release_version.latest_final_version({"0.1.0.dev1": _files()}) is None


def test_dev_version_is_the_declared_version_with_a_dev_serial() -> None:
    assert dev_release_version.dev_version(Version("0.1.0"), None, 7) == "0.1.0.dev7"
    assert dev_release_version.dev_version(Version("0.1.1"), Version("0.1.0"), 8) == "0.1.1.dev8"


def test_a_declared_version_that_is_already_released_is_refused() -> None:
    with pytest.raises(dev_release_version.DevVersionError):
        dev_release_version.dev_version(Version("0.1.0"), Version("0.1.0"), 9)
    with pytest.raises(dev_release_version.DevVersionError):
        dev_release_version.final_version(Version("0.1.0"), Version("0.1.0"))


def test_final_version_before_the_first_release() -> None:
    assert dev_release_version.final_version(Version("0.1.0"), None) == "0.1.0"


@pytest.mark.parametrize("declared", ["0.1.0.dev1", "0.1.0rc1", "0.1.0.post1", "nonsense", None])
def test_declared_version_must_be_final(declared: str | None) -> None:
    with pytest.raises(dev_release_version.DevVersionError):
        dev_release_version.declared_release(declared)


def test_the_project_version_is_read_and_rewritten() -> None:
    text = '[project]\nname = "x"\nversion = "0.1.0"\n\n[tool.other]\nversion = "9"\n'

    assert dev_release_version.read_declared_version(text) == "0.1.0"
    rewritten = dev_release_version.apply_version(text, "0.1.0.dev3")
    assert 'version = "0.1.0.dev3"' in rewritten
    assert rewritten.count("version") == 2
