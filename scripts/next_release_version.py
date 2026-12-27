"""Declare the next release on `development` once a final release is published.

After `X.Y.Z` is released from `main`, `development` must declare a version
ahead of it, or `dev_release_version.py` refuses its next development build.
This script raises the patch number, `X.Y.Z` becomes `X.Y.(Z+1)`, in
`pyproject.toml` and opens an empty heading for it at the top of
`CHANGELOG.md`. `uv.lock` is then updated by `uv lock`.

When `development` already declares a version ahead of the released one, it
changes nothing and prints nothing. A declared version behind the released one
is an error.

Used by `.github/workflows/publish-to-pypi.yml`, from the repository root::

    python -m scripts.next_release_version --released "$RELEASED" --write

"""

from __future__ import annotations

import argparse
import re
import sys

from packaging.version import InvalidVersion, Version

from scripts.dev_release_version import (
    PYPROJECT,
    DevVersionError,
    apply_version,
    declared_release,
    read_declared_version,
)

CHANGELOG = PYPROJECT.parent / "CHANGELOG.md"

# A version heading of CHANGELOG.md, such as `## 0.1.0`.
_CHANGELOG_HEADING_RE = re.compile(r"^## .*$", re.MULTILINE)


def released_version(released: str) -> Version:
    """Return the final ``X.Y.Z`` release that was just published."""
    try:
        version = Version(released)
    except InvalidVersion as exc:
        raise DevVersionError(f"The released version {released!r} is invalid.") from exc
    if version.is_devrelease or version.is_prerelease or version.is_postrelease:
        raise DevVersionError(f"The released version must be a final X.Y.Z, found {released!r}.")
    return version


def next_release(declared: Version, released: Version) -> str | None:
    """Return the version `development` must declare next, or ``None`` when it already does.

    ``declared`` is what `development` declares; ``released`` is the version
    just published.
    """
    if declared > released:
        return None
    if declared < released:
        raise DevVersionError(
            f"development declares {declared}, behind the released {released}. "
            "Declare the next release by hand."
        )
    return f"{released.major}.{released.minor}.{released.micro + 1}"


def add_changelog_heading(changelog_text: str, version: str) -> str:
    """Return ``changelog_text`` with an empty ``## version`` heading above the newest one."""
    match = _CHANGELOG_HEADING_RE.search(changelog_text)
    if match is None:
        raise DevVersionError("CHANGELOG.md has no '## X.Y.Z' heading to open a version above.")
    if match.group(0) == f"## {version}":
        return changelog_text
    start = match.start()
    return f"{changelog_text[:start]}## {version}\n\n{changelog_text[start:]}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--released",
        required=True,
        help="The final X.Y.Z version that was just published.",
    )
    parser.add_argument(
        "--write",
        action="store_true",
        help="Rewrite pyproject.toml and CHANGELOG.md in place with the next version.",
    )
    args = parser.parse_args(argv)

    pyproject_text = PYPROJECT.read_text(encoding="utf-8")
    declared = declared_release(read_declared_version(pyproject_text))
    released = released_version(args.released)
    version = next_release(declared, released)

    print(f"Declared on development: {declared}", file=sys.stderr)
    print(f"Released:                {released}", file=sys.stderr)
    if version is None:
        print("development already declares a later release; nothing to do.", file=sys.stderr)
        return 0
    print(f"Next release:            {version}", file=sys.stderr)

    if args.write:
        PYPROJECT.write_text(apply_version(pyproject_text, version), encoding="utf-8")
        CHANGELOG.write_text(
            add_changelog_heading(CHANGELOG.read_text(encoding="utf-8"), version),
            encoding="utf-8",
        )
        print(f"Wrote version {version} to {PYPROJECT} and {CHANGELOG}", file=sys.stderr)

    print(version)
    return 0


if __name__ == "__main__":  # pragma: no cover
    try:
        raise SystemExit(main())
    except DevVersionError as error:
        print(f"error: {error}", file=sys.stderr)
        raise SystemExit(1) from error
