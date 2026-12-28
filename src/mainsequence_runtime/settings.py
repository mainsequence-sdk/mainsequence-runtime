"""The CORS and WebSocket settings the platform gives an application.

Two environment variables, read once, when the runtime layers are installed:
the origins that may call the application from a browser, and the reserved
prefix of the WebSocket authentication subprotocol. Neither is required,
hosted or not. A value that is present is checked, and an invalid one fails
there.

The limits of the server that runs the application (WebSocket ping, largest
message) are that server's own settings. They are not read here.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass

from ._protocols import WEBSOCKET_AUTH_SUBPROTOCOL_PREFIX
from .origins import OriginPolicyError, normalize_allowed_origins

FASTAPI_WEBSOCKET_AUTH_SUBPROTOCOL_PREFIX = "FASTAPI_WEBSOCKET_AUTH_SUBPROTOCOL_PREFIX"
FASTAPI_CORS_ALLOW_ORIGINS = "FASTAPI_CORS_ALLOW_ORIGINS"

RUNTIME_SETTING_VARIABLES = (
    FASTAPI_WEBSOCKET_AUTH_SUBPROTOCOL_PREFIX,
    FASTAPI_CORS_ALLOW_ORIGINS,
)

# Any of these set to a non-empty value means the process is hosted by the
# platform. Both SDKs use the same list.
HOSTED_VARIABLES = (
    "APP_NAME",
    "FASTAPI_PUBLIC_BASE_URL",
    "MAINSEQUENCE_CALLER_ASSERTION_ISSUER",
    "MAINSEQUENCE_CALLER_ASSERTION_JWKS_URL",
)


class RuntimeSettingsError(RuntimeError):
    """Raised when a runtime setting is malformed or unsupported."""


@dataclass(frozen=True, slots=True)
class OriginPolicy:
    """What CORS and the WebSocket check need: the allowed origins and the reserved prefix."""

    allowed_origins: tuple[str, ...] = ()
    auth_subprotocol_prefix: str = WEBSOCKET_AUTH_SUBPROTOCOL_PREFIX


def is_hosted(environment: Mapping[str, str] | None = None) -> bool:
    """Return whether the process runs hosted by the platform."""

    source = os.environ if environment is None else environment
    return any(source.get(name) for name in HOSTED_VARIABLES)


def _parse_origin_csv(value: str) -> list[str]:
    if not value:
        return []
    values = value.split(",")
    if any(not item.strip() for item in values):
        raise RuntimeSettingsError(f"{FASTAPI_CORS_ALLOW_ORIGINS} cannot contain blank entries.")
    try:
        return normalize_allowed_origins(values)
    except OriginPolicyError as exc:
        raise RuntimeSettingsError(f"{FASTAPI_CORS_ALLOW_ORIGINS} is invalid: {exc}") from exc


def _parse_auth_prefix(value: str) -> str:
    if value != WEBSOCKET_AUTH_SUBPROTOCOL_PREFIX:
        raise RuntimeSettingsError(
            f"{FASTAPI_WEBSOCKET_AUTH_SUBPROTOCOL_PREFIX} must equal the canonical "
            f"value {WEBSOCKET_AUTH_SUBPROTOCOL_PREFIX!r}."
        )
    return value


def load_origin_policy(environment: Mapping[str, str] | None = None) -> OriginPolicy:
    """Read the two settings; raise ``RuntimeSettingsError`` when one is invalid.

    A missing origin list is an empty one. A missing prefix is the canonical
    value.
    """

    source = os.environ if environment is None else environment
    auth_prefix = (
        _parse_auth_prefix(str(source[FASTAPI_WEBSOCKET_AUTH_SUBPROTOCOL_PREFIX]).strip())
        if FASTAPI_WEBSOCKET_AUTH_SUBPROTOCOL_PREFIX in source
        else WEBSOCKET_AUTH_SUBPROTOCOL_PREFIX
    )
    allowed_origins = _parse_origin_csv(str(source.get(FASTAPI_CORS_ALLOW_ORIGINS, "")).strip())
    return OriginPolicy(
        allowed_origins=tuple(allowed_origins),
        auth_subprotocol_prefix=auth_prefix,
    )


__all__ = [
    "FASTAPI_CORS_ALLOW_ORIGINS",
    "FASTAPI_WEBSOCKET_AUTH_SUBPROTOCOL_PREFIX",
    "HOSTED_VARIABLES",
    "RUNTIME_SETTING_VARIABLES",
    "OriginPolicy",
    "RuntimeSettingsError",
    "is_hosted",
    "load_origin_policy",
]
