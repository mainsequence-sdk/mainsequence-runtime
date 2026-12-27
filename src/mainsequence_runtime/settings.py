"""The WebSocket and CORS settings the platform gives a hosted process.

The platform backend sets six environment variables on every hosted
application. They are read once, when the runtime layers are installed, and a
missing or invalid value fails there.

Outside a hosted process none of them is required: the origin list alone is
enough for CORS and the WebSocket check, and the four server limits are read
only when all four are set.
"""

from __future__ import annotations

import math
import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol, TypedDict

from ._protocols import WEBSOCKET_AUTH_SUBPROTOCOL_PREFIX
from .origins import OriginPolicyError, normalize_allowed_origins

FASTAPI_WEBSOCKET_PING_INTERVAL_SECONDS = "FASTAPI_WEBSOCKET_PING_INTERVAL_SECONDS"
FASTAPI_WEBSOCKET_PING_TIMEOUT_SECONDS = "FASTAPI_WEBSOCKET_PING_TIMEOUT_SECONDS"
FASTAPI_WEBSOCKET_MAX_MESSAGE_BYTES = "FASTAPI_WEBSOCKET_MAX_MESSAGE_BYTES"
FASTAPI_WEBSOCKET_PER_MESSAGE_DEFLATE = "FASTAPI_WEBSOCKET_PER_MESSAGE_DEFLATE"
FASTAPI_WEBSOCKET_AUTH_SUBPROTOCOL_PREFIX = "FASTAPI_WEBSOCKET_AUTH_SUBPROTOCOL_PREFIX"
FASTAPI_CORS_ALLOW_ORIGINS = "FASTAPI_CORS_ALLOW_ORIGINS"

RUNTIME_SETTING_VARIABLES = (
    FASTAPI_WEBSOCKET_PING_INTERVAL_SECONDS,
    FASTAPI_WEBSOCKET_PING_TIMEOUT_SECONDS,
    FASTAPI_WEBSOCKET_MAX_MESSAGE_BYTES,
    FASTAPI_WEBSOCKET_PER_MESSAGE_DEFLATE,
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

SERVER_LIMIT_VARIABLES = (
    FASTAPI_WEBSOCKET_PING_INTERVAL_SECONDS,
    FASTAPI_WEBSOCKET_PING_TIMEOUT_SECONDS,
    FASTAPI_WEBSOCKET_MAX_MESSAGE_BYTES,
    FASTAPI_WEBSOCKET_PER_MESSAGE_DEFLATE,
)

MAX_WEBSOCKET_MESSAGE_BYTES = 16 * 1024 * 1024
MAX_WEBSOCKET_PING_SECONDS = 300.0


class RuntimeSettingsError(RuntimeError):
    """Raised when a runtime setting is missing, malformed, or unsupported."""


class ServerLimits(TypedDict):
    """WebSocket limits for the server that runs the application."""

    ping_interval_seconds: float
    ping_timeout_seconds: float
    max_message_bytes: int
    per_message_deflate: bool


class OriginPolicy(Protocol):
    """What CORS and the WebSocket check need: the allowed origins and the reserved prefix."""

    @property
    def allowed_origins(self) -> tuple[str, ...]: ...

    @property
    def auth_subprotocol_prefix(self) -> str: ...


@dataclass(frozen=True, slots=True)
class _UnhostedOriginPolicy:
    allowed_origins: tuple[str, ...]
    auth_subprotocol_prefix: str = WEBSOCKET_AUTH_SUBPROTOCOL_PREFIX


@dataclass(frozen=True, slots=True)
class RuntimeSettings:
    ping_interval_seconds: float
    ping_timeout_seconds: float
    max_message_bytes: int
    per_message_deflate: bool
    auth_subprotocol_prefix: str = WEBSOCKET_AUTH_SUBPROTOCOL_PREFIX
    allowed_origins: tuple[str, ...] = ()

    def server_limits(self) -> ServerLimits:
        """Return the values the server itself must enforce, as plain data."""

        return {
            "ping_interval_seconds": self.ping_interval_seconds,
            "ping_timeout_seconds": self.ping_timeout_seconds,
            "max_message_bytes": self.max_message_bytes,
            "per_message_deflate": self.per_message_deflate,
        }


def is_hosted(environment: Mapping[str, str] | None = None) -> bool:
    """Return whether the process runs hosted by the platform."""

    source = os.environ if environment is None else environment
    return any(source.get(name) for name in HOSTED_VARIABLES)


def _required_environment_value(environment: Mapping[str, str], name: str) -> str:
    if name not in environment:
        raise RuntimeSettingsError(f"{name} is required by the platform's WebSocket settings.")
    return str(environment[name]).strip()


def _parse_boolean(value: str, *, name: str) -> bool:
    normalized = value.strip().lower()
    if normalized == "true":
        return True
    if normalized == "false":
        return False
    raise RuntimeSettingsError(f"{name} must be 'true' or 'false'.")


def _parse_positive_seconds(value: str, *, name: str) -> float:
    try:
        parsed = float(value)
    except ValueError as exc:
        raise RuntimeSettingsError(f"{name} must be a number of seconds.") from exc
    if not math.isfinite(parsed) or not 0 < parsed <= MAX_WEBSOCKET_PING_SECONDS:
        raise RuntimeSettingsError(
            f"{name} must be greater than 0 and at most {MAX_WEBSOCKET_PING_SECONDS:g}."
        )
    return parsed


def _parse_message_limit(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise RuntimeSettingsError(
            f"{FASTAPI_WEBSOCKET_MAX_MESSAGE_BYTES} must be an integer."
        ) from exc
    if not 1 <= parsed <= MAX_WEBSOCKET_MESSAGE_BYTES:
        raise RuntimeSettingsError(
            f"{FASTAPI_WEBSOCKET_MAX_MESSAGE_BYTES} must be between 1 and "
            f"{MAX_WEBSOCKET_MESSAGE_BYTES}."
        )
    return parsed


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


def _load_server_limits(source: Mapping[str, str]) -> tuple[float, float, int]:
    ping_interval = _parse_positive_seconds(
        _required_environment_value(source, FASTAPI_WEBSOCKET_PING_INTERVAL_SECONDS),
        name=FASTAPI_WEBSOCKET_PING_INTERVAL_SECONDS,
    )
    ping_timeout = _parse_positive_seconds(
        _required_environment_value(source, FASTAPI_WEBSOCKET_PING_TIMEOUT_SECONDS),
        name=FASTAPI_WEBSOCKET_PING_TIMEOUT_SECONDS,
    )
    max_message_bytes = _parse_message_limit(
        _required_environment_value(source, FASTAPI_WEBSOCKET_MAX_MESSAGE_BYTES)
    )
    per_message_deflate = _parse_boolean(
        _required_environment_value(source, FASTAPI_WEBSOCKET_PER_MESSAGE_DEFLATE),
        name=FASTAPI_WEBSOCKET_PER_MESSAGE_DEFLATE,
    )
    if per_message_deflate:
        raise RuntimeSettingsError(
            f"{FASTAPI_WEBSOCKET_PER_MESSAGE_DEFLATE}=true is not supported."
        )
    return ping_interval, ping_timeout, max_message_bytes


def load_runtime_settings(environment: Mapping[str, str] | None = None) -> RuntimeSettings:
    """Read and check the six settings; raise ``RuntimeSettingsError`` on any problem."""

    source = os.environ if environment is None else environment
    ping_interval, ping_timeout, max_message_bytes = _load_server_limits(source)
    auth_prefix = _parse_auth_prefix(
        _required_environment_value(source, FASTAPI_WEBSOCKET_AUTH_SUBPROTOCOL_PREFIX)
    )

    allowed_origins = _parse_origin_csv(
        _required_environment_value(source, FASTAPI_CORS_ALLOW_ORIGINS)
    )
    return RuntimeSettings(
        ping_interval_seconds=ping_interval,
        ping_timeout_seconds=ping_timeout,
        max_message_bytes=max_message_bytes,
        per_message_deflate=False,
        auth_subprotocol_prefix=auth_prefix,
        allowed_origins=tuple(allowed_origins),
    )


def load_unhosted_settings(
    environment: Mapping[str, str],
) -> tuple[RuntimeSettings | None, OriginPolicy | None]:
    """Read what is present in a process that is not hosted; nothing is required.

    Return the settings when all four server limits are set, otherwise
    ``None``; and the origin policy when ``FASTAPI_CORS_ALLOW_ORIGINS`` is set
    and not empty, otherwise ``None``. A value that is present is checked as
    for a hosted process. Only some of the four server limits is an error.
    """

    present_limits = [name for name in SERVER_LIMIT_VARIABLES if name in environment]
    if present_limits and len(present_limits) != len(SERVER_LIMIT_VARIABLES):
        missing = ", ".join(name for name in SERVER_LIMIT_VARIABLES if name not in environment)
        raise RuntimeSettingsError(
            "The WebSocket server limits must be set all together or not at all; "
            f"missing: {missing}."
        )

    auth_prefix = (
        _parse_auth_prefix(str(environment[FASTAPI_WEBSOCKET_AUTH_SUBPROTOCOL_PREFIX]).strip())
        if FASTAPI_WEBSOCKET_AUTH_SUBPROTOCOL_PREFIX in environment
        else WEBSOCKET_AUTH_SUBPROTOCOL_PREFIX
    )
    allowed_origins = tuple(
        _parse_origin_csv(str(environment.get(FASTAPI_CORS_ALLOW_ORIGINS, "")).strip())
    )

    settings: RuntimeSettings | None = None
    if present_limits:
        ping_interval, ping_timeout, max_message_bytes = _load_server_limits(environment)
        settings = RuntimeSettings(
            ping_interval_seconds=ping_interval,
            ping_timeout_seconds=ping_timeout,
            max_message_bytes=max_message_bytes,
            per_message_deflate=False,
            auth_subprotocol_prefix=auth_prefix,
            allowed_origins=allowed_origins,
        )
    if not allowed_origins:
        return settings, None
    if settings is not None:
        return settings, settings
    return None, _UnhostedOriginPolicy(allowed_origins, auth_prefix)


__all__ = [
    "FASTAPI_CORS_ALLOW_ORIGINS",
    "FASTAPI_WEBSOCKET_AUTH_SUBPROTOCOL_PREFIX",
    "FASTAPI_WEBSOCKET_MAX_MESSAGE_BYTES",
    "FASTAPI_WEBSOCKET_PER_MESSAGE_DEFLATE",
    "FASTAPI_WEBSOCKET_PING_INTERVAL_SECONDS",
    "FASTAPI_WEBSOCKET_PING_TIMEOUT_SECONDS",
    "HOSTED_VARIABLES",
    "MAX_WEBSOCKET_MESSAGE_BYTES",
    "MAX_WEBSOCKET_PING_SECONDS",
    "RUNTIME_SETTING_VARIABLES",
    "SERVER_LIMIT_VARIABLES",
    "OriginPolicy",
    "RuntimeSettings",
    "RuntimeSettingsError",
    "ServerLimits",
    "is_hosted",
    "load_runtime_settings",
    "load_unhosted_settings",
]
