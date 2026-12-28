"""Helpers shared by the tests."""

from __future__ import annotations

from typing import Any


class RecordingLogger:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def _record(self, level: str, event: str, **fields: Any) -> None:
        self.events.append({"level": level, "event": event, **fields})

    def info(self, event: str, **fields: Any) -> None:
        self._record("info", event, **fields)

    def warning(self, event: str, **fields: Any) -> None:
        self._record("warning", event, **fields)

    def error(self, event: str, **fields: Any) -> None:
        self._record("error", event, **fields)


class FailingLogger:
    def info(self, event: str, **fields: Any) -> None:
        raise OSError("log sink unavailable")

    warning = info
    error = info


def runtime_environment(**overrides: str) -> dict[str, str]:
    """The settings the platform backend gives a hosted process."""

    environment = {
        "FASTAPI_WEBSOCKET_AUTH_SUBPROTOCOL_PREFIX": "mainsequence.ws-ticket.",
        "FASTAPI_CORS_ALLOW_ORIGINS": "HTTPS://EXAMPLE.COM/,https://*.sites.example.org",
    }
    environment.update(overrides)
    return environment
