from __future__ import annotations

from collections.abc import Iterator

import pytest

from mainsequence_runtime.settings import HOSTED_VARIABLES, RUNTIME_SETTING_VARIABLES

_ENVIRONMENT_VARIABLES = (
    *HOSTED_VARIABLES,
    *RUNTIME_SETTING_VARIABLES,
    "LOG_FORMAT",
    "LOG_LEVEL",
    "MAINSEQUENCE_ORGANIZATION_ENVIRONMENT_UID",
)


@pytest.fixture(autouse=True)
def _clean_environment(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Every test starts outside a hosted process, whatever the shell sets."""

    for name in _ENVIRONMENT_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    yield
