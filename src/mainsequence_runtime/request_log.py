"""The request log and the lifecycle log.

One terminal line for every HTTP request and every WebSocket connection, and
one line for each step of the process lifecycle. The request's ids are bound
into structlog context variables, so the application's own lines carry them.
"""

from __future__ import annotations

import asyncio
import os
import re
import time
import uuid
from collections.abc import Collection, Mapping
from importlib.metadata import PackageNotFoundError, version
from typing import cast

from starlette.types import ASGIApp, Message, Receive, Scope, Send
from structlog.contextvars import bind_contextvars, clear_contextvars

from ._logging import get_logger, safe_log
from ._protocols import (
    WEBSOCKET_AUTH_SUBPROTOCOL_PREFIX,
    WEBSOCKET_BRIDGE_SUBPROTOCOL,
)
from .health import DEPLOYMENT_HEALTH_PATH

DEFAULT_COMPONENT = "fapi_runtime"
DEFAULT_RUNTIME_KIND = "fastapi"
REQUEST_ID_HEADER = b"x-request-id"
TRACEPARENT_HEADER = b"traceparent"
ORGANIZATION_ENVIRONMENT_UID_HEADER = b"x-organization-environment-uid"
MAX_CORRELATION_LENGTH = 128
# A probe request that reaches the request log is written only when it fails
# or recovers. With the installer's order the health answer sits outside the
# request log, so its requests are not written at all.
PROBE_PATH = DEPLOYMENT_HEALTH_PATH
PROBE_FAILURE_LOG_INTERVAL_SECONDS = 60.0
_CORRELATION_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_TRACEPARENT_RE = re.compile(r"^[0-9a-f]{2}-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})$")
_RUNTIME_INSTANCE_UID = str(uuid.uuid4())
_PROCESS_STARTED_AT = time.monotonic()

_ENV_CONTEXT_FIELDS: dict[str, tuple[str, ...]] = {
    "organization_uid": (
        "MAINSEQUENCE_ORGANIZATION_UID",
        "ORGANIZATION_UID",
    ),
    "organization_environment_uid": ("MAINSEQUENCE_ORGANIZATION_ENVIRONMENT_UID",),
    "resource_release_uid": (
        "MAINSEQUENCE_RESOURCE_RELEASE_UID",
        "RESOURCE_RELEASE_UID",
    ),
    "deployment_run_uid": (
        "MAINSEQUENCE_DEPLOYMENT_RUN_UID",
        "DEPLOYMENT_RUN_UID",
    ),
    "runtime_revision": ("K_REVISION", "RUNTIME_REVISION"),
    "code_revision": ("SOURCE_COMMIT_SHA", "CODE_REVISION"),
    "image_uid": ("MAINSEQUENCE_IMAGE_UID", "IMAGE_UID"),
    "image_digest": ("MAINSEQUENCE_IMAGE_DIGEST", "IMAGE_DIGEST"),
    "agent_config_revision": ("AGENT_CONFIG_REVISION",),
    "toolset_revision": ("TOOLSET_REVISION",),
    "model_config_revision": ("MODEL_CONFIG_REVISION",),
}


def _package_version() -> str:
    try:
        return version("mainsequence-runtime")
    except PackageNotFoundError:
        return "unknown"


def _header(scope: Scope, name: bytes) -> str | None:
    for header_name, value in scope.get("headers", ()):  # pragma: no branch
        if header_name.lower() == name:
            return cast(bytes, value).decode("latin-1")
    return None


def _bounded_identifier(value: object) -> str | None:
    normalized = str(value or "").strip()
    if not normalized or len(normalized) > MAX_CORRELATION_LENGTH:
        return None
    if not _CORRELATION_RE.fullmatch(normalized):
        return None
    return normalized


def _request_id(scope: Scope) -> str:
    return _bounded_identifier(_header(scope, REQUEST_ID_HEADER)) or str(uuid.uuid4())


def parse_traceparent(value: object) -> tuple[str, str, bool] | None:
    """Return a valid W3C ``traceparent``'s trace id, parent id and sampled flag."""
    raw = str(value or "").strip().lower()
    match = _TRACEPARENT_RE.fullmatch(raw)
    if match and match.group(1) != "0" * 32 and match.group(2) != "0" * 16:
        return match.group(1), match.group(2), bool(int(match.group(3), 16) & 1)
    return None


def _trace_context(scope: Scope) -> tuple[str, str | None, bool]:
    return parse_traceparent(_header(scope, TRACEPARENT_HEADER)) or (
        uuid.uuid4().hex,
        None,
        False,
    )


def _environment_context() -> dict[str, object]:
    fields: dict[str, object] = {
        "runtime_instance_uid": _RUNTIME_INSTANCE_UID,
        "sdk_version": _package_version(),
    }
    for field, names in _ENV_CONTEXT_FIELDS.items():
        for name in names:
            value = str(os.getenv(name) or "").strip()
            if value:
                fields[field] = value[:MAX_CORRELATION_LENGTH]
                break
    return fields


def request_log_fields(scope: Scope) -> dict[str, object]:
    state = scope.setdefault("state", {})
    fields = state.setdefault("platform_log_fields", {})
    if not isinstance(fields, dict):
        fields = {}
        state["platform_log_fields"] = fields
    # Identity integration communicates through ASGI state, never SDK imports.
    if "auth_outcome" in state:
        user_uid = _bounded_identifier(state.get("user_uid"))
        fields["principal_type"] = "user" if user_uid else "anonymous"
        fields["auth_outcome"] = _bounded_identifier(state.get("auth_outcome")) or "anonymous"
        if user_uid:
            fields["user_uid"] = user_uid
        else:
            fields.pop("user_uid", None)
        release_uid = _bounded_identifier(state.get("resource_release_uid"))
        if release_uid:
            fields["resource_release_uid"] = release_uid
    return cast(dict[str, object], fields)


def bind_request_log_fields(scope: Scope, **fields: object) -> None:
    clean = {str(key): value for key, value in fields.items() if value is not None}
    current = request_log_fields(scope)
    reserved = {
        "component",
        "runtime_kind",
        "request_id",
        "trace_id",
        "span_id",
        "parent_span_id",
        "organization_environment_uid",
    }
    for key, value in clean.items():
        if key not in reserved or key not in current:
            current[key] = value
    clean = {key: current[key] for key in clean if key in current}
    bind_contextvars(**clean)


def _route_path(scope: Scope) -> str:
    route = scope.get("route")
    route_path = getattr(route, "path", None)
    return str(route_path or "__unmatched__")


def _content_length(scope: Scope) -> int | None:
    value = _header(scope, b"content-length")
    if value is None:
        return None
    try:
        parsed = int(value)
    except ValueError:
        return None
    return parsed if parsed >= 0 else None


def _status_class(status_code: int) -> str:
    return f"{max(1, min(status_code // 100, 9))}xx"


def _outcome(status_code: int, *, disconnected: bool = False) -> str:
    if disconnected:
        return "disconnected"
    if status_code >= 500:
        return "failed"
    if status_code >= 400:
        return "rejected"
    return "success"


class RequestLogMiddleware:
    """Emit one safe terminal event for every HTTP request reaching a runtime."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        component: str = DEFAULT_COMPONENT,
        runtime_kind: str = DEFAULT_RUNTIME_KIND,
    ) -> None:
        self.app = app
        self.component = component
        self.runtime_kind = runtime_kind
        self.logger = get_logger(f"mainsequence_runtime.{component}")
        self._active_requests = 0
        self._request_count = 0
        self._probe_healthy: bool | None = None
        self._probe_failure_logged_at: float | None = None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        clear_contextvars()
        request_id = _request_id(scope)
        trace_id, parent_span_id, trace_sampled = _trace_context(scope)
        span_id = uuid.uuid4().hex[:16]
        method = str(scope.get("method") or "").upper()
        started_at = time.monotonic()
        status_code = 500
        response_size_bytes = 0
        observed_request_size_bytes = 0
        first_byte_ms: float | None = None
        response_started = False
        terminal_emitted = False
        streaming = False
        disconnected = False
        self._active_requests += 1
        self._request_count += 1

        base_fields: dict[str, object] = {
            **_environment_context(),
            "component": self.component,
            "runtime_kind": self.runtime_kind,
            "request_id": request_id,
            "trace_id": trace_id,
            "span_id": span_id,
            "trace_sampled": trace_sampled,
            "principal_type": "anonymous",
            "auth_outcome": "anonymous",
            "http_method": method,
            "protocol": f"HTTP/{scope.get('http_version') or ''}",
            "active_requests_at_start": self._active_requests,
            "cold_start": self._request_count == 1,
            "process_uptime_ms": round(
                (time.monotonic() - _PROCESS_STARTED_AT) * 1000,
                3,
            ),
        }
        if parent_span_id is not None:
            base_fields["parent_span_id"] = parent_span_id
        request_size = _content_length(scope)
        if request_size is not None:
            base_fields["request_size_bytes"] = request_size
        content_type = str(_header(scope, b"content-type") or "").split(";", 1)[0]
        if content_type:
            base_fields["content_type"] = content_type[:128]

        state = scope.setdefault("state", {})
        state["request_id"] = request_id
        state["trace_id"] = trace_id
        state["span_id"] = span_id
        bind_request_log_fields(scope, **base_fields)

        async def receive_with_context() -> Message:
            nonlocal disconnected, observed_request_size_bytes
            message = await receive()
            if message["type"] == "http.request":
                observed_request_size_bytes += len(message.get("body", b""))
            if message["type"] == "http.disconnect":
                disconnected = True
            return message

        def terminal_fields(*, outcome: str | None = None) -> dict[str, object]:
            fields = dict(request_log_fields(scope))
            fields.update(
                {
                    "message": "HTTP request completed",
                    "component": self.component,
                    "runtime_kind": self.runtime_kind,
                    "request_id": request_id,
                    "trace_id": trace_id,
                    "span_id": span_id,
                    "http_method": method,
                    "route": _route_path(scope),
                    "status_code": status_code,
                    "status_class": _status_class(status_code),
                    "duration_ms": round(
                        (time.monotonic() - started_at) * 1000,
                        3,
                    ),
                    "response_size_bytes": response_size_bytes,
                    "is_streaming": streaming,
                    "client_disconnected": disconnected,
                    "outcome": outcome
                    or _outcome(
                        status_code,
                        disconnected=disconnected,
                    ),
                }
            )
            fields["request_size_bytes"] = (
                request_size if request_size is not None else observed_request_size_bytes
            )
            if status_code == 422:
                fields["validation_error_count"] = 1
            route = scope.get("route")
            operation_id = getattr(route, "operation_id", None)
            if operation_id:
                fields["operation_id"] = str(operation_id)[:128]
            if first_byte_ms is not None:
                fields["first_byte_ms"] = first_byte_ms
            return fields

        def log_terminal(event: str, fields: Mapping[str, object]) -> None:
            nonlocal terminal_emitted
            if terminal_emitted:
                return
            terminal_emitted = True
            if str(scope.get("path") or "") == PROBE_PATH:
                raw_status = fields.get("status_code")
                status = raw_status if isinstance(raw_status, int) else 500
                healthy = fields.get("outcome") == "success" and status < 400
                previous = self._probe_healthy
                self._probe_healthy = healthy
                probe_fields = {
                    key: fields[key]
                    for key in (
                        "component",
                        "runtime_kind",
                        "organization_uid",
                        "organization_environment_uid",
                        "resource_release_uid",
                        "runtime_instance_uid",
                        "runtime_revision",
                        "request_id",
                        "trace_id",
                        "span_id",
                        "status_code",
                        "status_class",
                        "duration_ms",
                        "outcome",
                    )
                    if key in fields
                }
                probe_fields["probe_path"] = PROBE_PATH
                if healthy:
                    if previous is False:
                        safe_log(
                            self.logger,
                            "info",
                            "runtime.probe.recovered",
                            message="Runtime probe recovered",
                            **probe_fields,
                        )
                    return

                now = time.monotonic()
                should_log = (
                    previous is not False
                    or self._probe_failure_logged_at is None
                    or now - self._probe_failure_logged_at >= PROBE_FAILURE_LOG_INTERVAL_SECONDS
                )
                if should_log:
                    self._probe_failure_logged_at = now
                    safe_log(
                        self.logger,
                        "error" if status >= 500 else "warning",
                        "runtime.probe.failed",
                        message="Runtime probe failed",
                        **probe_fields,
                    )
                return
            if fields.get("outcome") == "failed":
                safe_log(self.logger, "error", event, **dict(fields))
            elif fields.get("outcome") in {"rejected", "cancelled", "disconnected"}:
                safe_log(self.logger, "warning", event, **dict(fields))
            else:
                safe_log(self.logger, "info", event, **dict(fields))

        async def send_with_context(message: Message) -> None:
            nonlocal first_byte_ms, response_size_bytes, response_started
            nonlocal status_code, streaming
            if message["type"] == "http.response.start":
                response_started = True
                status_code = int(message["status"])
                headers = list(message.get("headers", ()))
                if not any(name.lower() == REQUEST_ID_HEADER for name, _ in headers):
                    headers.append((REQUEST_ID_HEADER, request_id.encode("ascii")))
                message["headers"] = headers
                first_byte_ms = round((time.monotonic() - started_at) * 1000, 3)
                for name, value in headers:
                    if name.lower() == b"content-type":
                        bind_request_log_fields(
                            scope,
                            content_type=value.decode("latin-1").split(";", 1)[0],
                        )
                        break
            elif message["type"] == "http.response.body":
                response_size_bytes += len(message.get("body", b""))
                streaming = streaming or bool(message.get("more_body", False))

            await send(message)

        try:
            await self.app(scope, receive_with_context, send_with_context)
            if not terminal_emitted:
                fallback_outcome = "disconnected" if disconnected else None
                log_terminal(
                    "http.request.completed",
                    terminal_fields(outcome=fallback_outcome),
                )
        except asyncio.CancelledError:
            log_terminal(
                "http.request.cancelled",
                terminal_fields(outcome="cancelled"),
            )
            raise
        except Exception as error:
            fields = terminal_fields(outcome="failed")
            fields.update(
                {
                    "message": "HTTP request failed",
                    "error_type": type(error).__name__,
                    "response_started": response_started,
                }
            )
            log_terminal("http.request.failed", fields)
            raise
        finally:
            self._active_requests = max(0, self._active_requests - 1)
            clear_contextvars()


class WebSocketLogMiddleware:
    """Emit one bounded terminal log record for every WebSocket connection."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        component: str = DEFAULT_COMPONENT,
        runtime_kind: str = DEFAULT_RUNTIME_KIND,
        reserved_subprotocol_prefix: str = WEBSOCKET_AUTH_SUBPROTOCOL_PREFIX,
        reserved_subprotocols: Collection[str] = (WEBSOCKET_BRIDGE_SUBPROTOCOL,),
    ) -> None:
        self.app = app
        self.component = component
        self.runtime_kind = runtime_kind
        self.reserved_subprotocol_prefix = reserved_subprotocol_prefix
        self.reserved_subprotocols = frozenset(reserved_subprotocols)
        self.logger = get_logger(f"mainsequence_runtime.{component}")
        self._active_connections = 0
        self._connection_count = 0

    @staticmethod
    def _payload_size(message: Message) -> int | None:
        binary = message.get("bytes")
        if binary is not None:
            return len(binary)
        text = message.get("text")
        if text is not None:
            return len(str(text).encode("utf-8"))
        return None

    def _application_subprotocols(self, scope: Scope) -> list[str]:
        configured = scope.get("subprotocols")
        if not isinstance(configured, list | tuple):
            return []
        return [
            value[:MAX_CORRELATION_LENGTH]
            for raw in configured[:16]
            if (value := str(raw).strip())
            and not value.startswith(self.reserved_subprotocol_prefix)
            and value not in self.reserved_subprotocols
        ]

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "websocket":
            await self.app(scope, receive, send)
            return

        clear_contextvars()
        request_id = _request_id(scope)
        trace_id, parent_span_id, trace_sampled = _trace_context(scope)
        span_id = uuid.uuid4().hex[:16]
        started_at = time.monotonic()
        accepted = False
        application_closed = False
        disconnected = False
        messages_received = 0
        messages_sent = 0
        payload_bytes_received = 0
        payload_bytes_sent = 0
        close_code: int | None = None
        disconnect_code: int | None = None
        selected_subprotocol: str | None = None
        handshake_status: int | None = None
        terminal_emitted = False
        self._active_connections += 1
        self._connection_count += 1

        base_fields: dict[str, object] = {
            **_environment_context(),
            "component": self.component,
            "runtime_kind": self.runtime_kind,
            "request_id": request_id,
            "trace_id": trace_id,
            "span_id": span_id,
            "trace_sampled": trace_sampled,
            "principal_type": "anonymous",
            "auth_outcome": "anonymous",
            "protocol": f"WebSocket/{scope.get('http_version') or ''}",
            "active_connections_at_start": self._active_connections,
            "cold_start": self._connection_count == 1,
            "process_uptime_ms": round(
                (time.monotonic() - _PROCESS_STARTED_AT) * 1000,
                3,
            ),
        }
        if parent_span_id is not None:
            base_fields["parent_span_id"] = parent_span_id
        organization_environment_uid = _bounded_identifier(
            _header(scope, ORGANIZATION_ENVIRONMENT_UID_HEADER)
        )
        if organization_environment_uid is not None:
            base_fields["organization_environment_uid"] = organization_environment_uid
        resource_release_uid = _bounded_identifier(_header(scope, b"x-resource-release-uid"))
        if resource_release_uid is not None:
            base_fields["resource_release_uid"] = resource_release_uid

        state = scope.setdefault("state", {})
        state["request_id"] = request_id
        state["trace_id"] = trace_id
        state["span_id"] = span_id
        bind_request_log_fields(scope, **base_fields)

        def terminal_fields(
            *,
            outcome: str,
            failure_type: str | None = None,
        ) -> dict[str, object]:
            fields = dict(request_log_fields(scope))
            fields.update(
                {
                    "message": "WebSocket connection completed",
                    "component": self.component,
                    "runtime_kind": self.runtime_kind,
                    "request_id": request_id,
                    "trace_id": trace_id,
                    "span_id": span_id,
                    "route": _route_path(scope),
                    "outcome": outcome,
                    "accepted": accepted,
                    "duration_ms": round(
                        (time.monotonic() - started_at) * 1000,
                        3,
                    ),
                    "messages_received": messages_received,
                    "messages_sent": messages_sent,
                    "payload_bytes_received": payload_bytes_received,
                    "payload_bytes_sent": payload_bytes_sent,
                    "close_code": close_code,
                    "disconnect_code": disconnect_code,
                    "failure_type": failure_type,
                    "requested_subprotocols": self._application_subprotocols(scope),
                    "selected_subprotocol": selected_subprotocol,
                }
            )
            if handshake_status is not None:
                fields["handshake_status"] = handshake_status
            return fields

        def log_terminal(
            *,
            outcome: str,
            failure_type: str | None = None,
        ) -> None:
            nonlocal terminal_emitted
            if terminal_emitted:
                return
            terminal_emitted = True
            fields = terminal_fields(
                outcome=outcome,
                failure_type=failure_type,
            )
            if outcome == "failed":
                level = "error"
            elif outcome in {"rejected", "disconnected", "cancelled"}:
                level = "warning"
            else:
                level = "info"
            safe_log(
                self.logger,
                level,
                "websocket.connection.completed",
                **fields,
            )

        async def receive_with_context() -> Message:
            nonlocal disconnect_code, disconnected
            nonlocal messages_received, payload_bytes_received
            message = await receive()
            if message["type"] == "websocket.receive":
                payload_size = self._payload_size(message)
                if payload_size is not None:
                    messages_received += 1
                    payload_bytes_received += payload_size
            elif message["type"] == "websocket.disconnect":
                disconnected = True
                disconnect_code = int(message.get("code", 1005))
            return message

        async def send_with_context(message: Message) -> None:
            nonlocal accepted, application_closed, close_code, handshake_status
            nonlocal messages_sent, payload_bytes_sent, selected_subprotocol
            if message["type"] == "websocket.accept":
                accepted = True
                raw_subprotocol = message.get("subprotocol")
                candidate = str(raw_subprotocol or "").strip()
                if (
                    candidate
                    and not candidate.startswith(self.reserved_subprotocol_prefix)
                    and candidate not in self.reserved_subprotocols
                ):
                    selected_subprotocol = candidate[:MAX_CORRELATION_LENGTH]
            elif message["type"] == "websocket.send":
                payload_size = self._payload_size(message)
                if payload_size is not None:
                    messages_sent += 1
                    payload_bytes_sent += payload_size
            elif message["type"] == "websocket.close":
                application_closed = True
                close_code = int(message.get("code", 1000))
            elif message["type"] == "websocket.http.response.start":
                handshake_status = int(message["status"])
            await send(message)

        try:
            await self.app(scope, receive_with_context, send_with_context)
            if not accepted:
                outcome = "rejected"
            elif disconnected and not application_closed:
                outcome = "disconnected"
            else:
                outcome = "success"
            log_terminal(outcome=outcome)
        except asyncio.CancelledError:
            log_terminal(outcome="cancelled")
            raise
        except Exception as error:
            log_terminal(
                outcome="failed",
                failure_type=type(error).__name__,
            )
            raise
        finally:
            self._active_connections = max(0, self._active_connections - 1)
            clear_contextvars()


class LifecycleLogMiddleware:
    """Emit process lifecycle events from the ASGI lifespan contract."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        component: str = DEFAULT_COMPONENT,
        runtime_kind: str = DEFAULT_RUNTIME_KIND,
    ) -> None:
        self.app = app
        self.component = component
        self.runtime_kind = runtime_kind
        self.logger = get_logger(f"mainsequence_runtime.{component}")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "lifespan":
            await self.app(scope, receive, send)
            return

        fields = {
            **_environment_context(),
            "component": self.component,
            "runtime_kind": self.runtime_kind,
        }
        safe_log(
            self.logger,
            "info",
            "runtime.started",
            message="Runtime process started",
            **fields,
        )

        async def send_with_lifecycle(message: Message) -> None:
            if message["type"] == "lifespan.startup.complete":
                safe_log(
                    self.logger,
                    "info",
                    "runtime.ready",
                    message="Runtime process is ready",
                    **fields,
                )
            elif message["type"] == "lifespan.startup.failed":
                safe_log(
                    self.logger,
                    "error",
                    "runtime.startup.failed",
                    message="Runtime process startup failed",
                    **fields,
                )
            elif message["type"] == "lifespan.shutdown.complete":
                safe_log(
                    self.logger,
                    "info",
                    "runtime.shutdown",
                    message="Runtime process stopped",
                    process_uptime_ms=round(
                        (time.monotonic() - _PROCESS_STARTED_AT) * 1000,
                        3,
                    ),
                    **fields,
                )
            elif message["type"] == "lifespan.shutdown.failed":
                safe_log(
                    self.logger,
                    "error",
                    "runtime.shutdown.failed",
                    message="Runtime process shutdown failed",
                    **fields,
                )
            await send(message)

        await self.app(scope, receive, send_with_lifecycle)


def wrap_request_log(
    app: ASGIApp,
    *,
    component: str = DEFAULT_COMPONENT,
    runtime_kind: str = DEFAULT_RUNTIME_KIND,
    reserved_websocket_subprotocol_prefix: str = WEBSOCKET_AUTH_SUBPROTOCOL_PREFIX,
    reserved_websocket_subprotocols: Collection[str] = (WEBSOCKET_BRIDGE_SUBPROTOCOL,),
) -> ASGIApp:
    """Wrap ``app`` in the lifecycle log, the HTTP request log and the WebSocket log."""

    wrapped: ASGIApp = WebSocketLogMiddleware(
        app,
        component=component,
        runtime_kind=runtime_kind,
        reserved_subprotocol_prefix=reserved_websocket_subprotocol_prefix,
        reserved_subprotocols=reserved_websocket_subprotocols,
    )
    wrapped = RequestLogMiddleware(
        wrapped,
        component=component,
        runtime_kind=runtime_kind,
    )
    return LifecycleLogMiddleware(
        wrapped,
        component=component,
        runtime_kind=runtime_kind,
    )


__all__ = [
    "DEFAULT_COMPONENT",
    "DEFAULT_RUNTIME_KIND",
    "PROBE_PATH",
    "LifecycleLogMiddleware",
    "RequestLogMiddleware",
    "WebSocketLogMiddleware",
    "bind_request_log_fields",
    "parse_traceparent",
    "request_log_fields",
    "wrap_request_log",
]
