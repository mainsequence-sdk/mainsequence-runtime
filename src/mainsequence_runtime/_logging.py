"""The library's own loggers.

Every line this library writes keeps the same envelope and hides the same
secrets whatever the application configures. The loggers therefore name their
processors themselves and render the line themselves; they never read the
global ``structlog.configure`` settings, and the application's root logging
handlers do not receive them.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
import threading
import uuid
from collections.abc import Mapping
from typing import Any

import structlog
from structlog.contextvars import get_contextvars, merge_contextvars
from structlog.typing import EventDict, Processor, WrappedLogger

LOGGER_NAMESPACE = "mainsequence_runtime"

_LEVELS = {
    "CRITICAL": 50,
    "ERROR": 40,
    "WARNING": 30,
    "INFO": 20,
    "DEBUG": 10,
    "NOTSET": 0,
}

_SENSITIVE_EXACT_KEYS = {
    "api_key",
    "authorization",
    "client_secret",
    "content",
    "contents",
    "cookie",
    "credentials",
    "messages",
    "password",
    "prompt",
    "prompt_excerpt",
    "prompt_hash",
    "prompt_text",
    "request_body",
    "response_body",
    "secret",
    "system_prompt",
    "token",
    "tool_args",
    "tool_arguments",
    "tool_input",
    "tool_output",
    "tool_result",
}
_BEARER_PATTERN = re.compile(r"(?i)\bbearer\s+(?!bearer\b)[A-Za-z0-9._~+/=-]+")
_PLATFORM_EVENT_PREFIXES = (
    "http.request.",
    "websocket.",
    "runtime.",
    "agent.",
    "dependency.call.",
)
_PLATFORM_CALLSITE_FIELDS = {
    "pathname",
    "filename",
    "module",
    "lineno",
    "func_name",
    "source",
}
_CANONICAL_ENVIRONMENT_FIELD = "organization_environment_uid"
_CANONICAL_ENVIRONMENT_VARIABLE = "MAINSEQUENCE_ORGANIZATION_ENVIRONMENT_UID"

_handler_lock = threading.Lock()


def _sanitize(value: object, *, key: str = "") -> object:
    normalized_key = key.lower().replace("-", "_")
    if normalized_key in _SENSITIVE_EXACT_KEYS or normalized_key.endswith("_token"):
        return "[REDACTED]"
    if isinstance(value, Mapping):
        return {
            str(child_key): _sanitize(child, key=str(child_key))
            for child_key, child in value.items()
        }
    if isinstance(value, list | tuple | set):
        return [_sanitize(child) for child in value]
    if isinstance(value, str):
        return _BEARER_PATTERN.sub("Bearer [REDACTED]", value)
    return value


def canonical_event_fields(
    _logger: WrappedLogger,
    _method_name: str,
    event_dict: EventDict,
) -> EventDict:
    """Give a line its envelope fields and hide secret values."""

    trusted_context = get_contextvars()
    environment_uid = str(
        os.getenv(_CANONICAL_ENVIRONMENT_VARIABLE)
        or trusted_context.get(_CANONICAL_ENVIRONMENT_FIELD)
        or ""
    ).strip()
    event_dict.pop("project_environment_uid", None)
    if environment_uid:
        event_dict[_CANONICAL_ENVIRONMENT_FIELD] = environment_uid[:128]
    event_dict.setdefault("event_id", str(uuid.uuid4()))
    event_dict.setdefault("message", str(event_dict.get("event") or ""))
    event_dict.setdefault("component", event_dict.get("logger") or LOGGER_NAMESPACE)
    level = str(event_dict.get("level") or "").upper()
    if level:
        event_dict.setdefault("severity", level)
    event = str(event_dict.get("event") or "")
    if event.startswith(_PLATFORM_EVENT_PREFIXES):
        for key in _PLATFORM_CALLSITE_FIELDS:
            event_dict.pop(key, None)
    return {
        str(key): _sanitize(value, key=str(key))
        for key, value in event_dict.items()
        if value is not None
    }


def _renderer() -> Processor:
    if os.getenv("LOG_FORMAT", "json").strip().lower() == "console":
        return structlog.dev.ConsoleRenderer(colors=sys.stderr.isatty())
    return structlog.processors.JSONRenderer(
        serializer=json.dumps,
        default=str,
        separators=(",", ":"),
    )


def processors() -> list[Processor]:
    """Return the processors every line of this library goes through, in order."""

    return [
        merge_contextvars,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.dev.set_exc_info,
        structlog.processors.format_exc_info,
        structlog.processors.StackInfoRenderer(),
        canonical_event_fields,
        _renderer(),
    ]


def _level() -> int:
    return _LEVELS.get(os.getenv("LOG_LEVEL", "INFO").strip().upper(), 20)


class _StandardOutputHandler(logging.StreamHandler):  # type: ignore[type-arg]
    """Write each finished line to the current standard output."""

    def __init__(self) -> None:
        super().__init__(sys.stdout)
        self.setFormatter(logging.Formatter("%(message)s"))

    def emit(self, record: logging.LogRecord) -> None:
        # ``sys.stdout`` is read at every line, so a stream replaced after the
        # first line (by a test runner or a process supervisor) still gets it.
        self.stream = sys.stdout
        super().emit(record)


def _namespace_logger() -> logging.Logger:
    namespace = logging.getLogger(LOGGER_NAMESPACE)
    with _handler_lock:
        if not namespace.handlers:
            namespace.addHandler(_StandardOutputHandler())
            # The line is already rendered. Handlers further up would print
            # it a second time, in the application's format.
            namespace.propagate = False
    return namespace


def get_logger(name: str) -> Any:
    """Return a logger whose lines do not depend on the application's settings.

    ``name`` is placed under the ``mainsequence_runtime`` logger namespace.
    """

    if name != LOGGER_NAMESPACE and not name.startswith(f"{LOGGER_NAMESPACE}."):
        name = f"{LOGGER_NAMESPACE}.{name}"
    _namespace_logger()
    level = _level()
    standard_logger = logging.getLogger(name)
    standard_logger.setLevel(level)
    return structlog.wrap_logger(
        standard_logger,
        processors=processors(),
        wrapper_class=structlog.make_filtering_bound_logger(level),
        context_class=dict,
        cache_logger_on_first_use=False,
    )


def safe_log(
    bound_logger: Any,
    method: str,
    event: str,
    **fields: object,
) -> None:
    """Write one line; a failure to log never changes the runtime's behaviour."""

    try:
        getattr(bound_logger, method)(event, **fields)
    except Exception:
        return
