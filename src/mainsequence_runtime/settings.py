"""The WebSocket and CORS settings the platform gives a hosted process.

The platform backend sets six environment variables on every hosted
application. They are read once, when the runtime layers are installed, and a
missing or invalid value fails there.
"""

from __future__ import annotations

import math
import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TypedDict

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


def load_runtime_settings(environment: Mapping[str, str] | None = None) -> RuntimeSettings:
    """Read and check the six settings; raise ``RuntimeSettingsError`` on any problem."""

    source = os.environ if environment is None else environment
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

    auth_prefix = _required_environment_value(source, FASTAPI_WEBSOCKET_AUTH_SUBPROTOCOL_PREFIX)
    if auth_prefix != WEBSOCKET_AUTH_SUBPROTOCOL_PREFIX:
        raise RuntimeSettingsError(
            f"{FASTAPI_WEBSOCKET_AUTH_SUBPROTOCOL_PREFIX} must equal the canonical "
            f"value {WEBSOCKET_AUTH_SUBPROTOCOL_PREFIX!r}."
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
    "RuntimeSettings",
    "RuntimeSettingsError",
    "ServerLimits",
    "is_hosted",
    "load_runtime_settings",
]
