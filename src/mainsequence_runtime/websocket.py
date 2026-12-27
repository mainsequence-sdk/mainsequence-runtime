"""The WebSocket check.

Before a WebSocket connection reaches the application, this layer refuses a
handshake that carries a platform-reserved subprotocol, or whose ``Origin`` is
not allowed by the same origin rules as HTTP CORS. A client that sends no
``Origin``, such as a server-to-server client behind the platform gateway, is
let through.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping

from starlette.types import ASGIApp, Receive, Scope, Send

from ._protocols import WEBSOCKET_BRIDGE_SUBPROTOCOL
from .origins import OriginPolicyError, normalize_request_origin, origin_policy_allows
from .request_log import bind_request_log_fields
from .settings import RuntimeSettings


def _header_values(scope: Scope, name: bytes) -> list[str]:
    return [
        value.decode("latin-1")
        for header_name, value in scope.get("headers", ())
        if header_name.lower() == name
    ]


def _requested_subprotocols(scope: Scope) -> tuple[str, ...]:
    configured = scope.get("subprotocols")
    if isinstance(configured, list | tuple):
        return tuple(str(value).strip() for value in configured if str(value).strip())
    values: list[str] = []
    for header in _header_values(scope, b"sec-websocket-protocol"):
        values.extend(value.strip() for value in header.split(",") if value.strip())
    return tuple(values)


async def deny_websocket_handshake(
    scope: Scope,
    receive: Receive,
    send: Send,
    *,
    status_code: int,
) -> None:
    initial = await receive()
    if initial["type"] == "websocket.disconnect":
        return
    if initial["type"] != "websocket.connect":
        raise RuntimeError(
            f"Expected websocket.connect before handshake denial, got {initial['type']!r}."
        )

    extensions = scope.get("extensions")
    supports_http_denial = isinstance(extensions, Mapping) and (
        "websocket.http.response" in extensions
    )
    if supports_http_denial:
        body = b'{"detail":"WebSocket handshake denied."}'
        await send(
            {
                "type": "websocket.http.response.start",
                "status": status_code,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode("ascii")),
                ],
            }
        )
        await send(
            {
                "type": "websocket.http.response.body",
                "body": body,
                "more_body": False,
            }
        )
        # Give the protocol transport-close callback a turn before returning.
        # Uvicorn Sans-I/O otherwise reports a completed denial as incomplete.
        await asyncio.sleep(0)
        return

    await send({"type": "websocket.close", "code": 1008, "reason": ""})


class WebSocketPolicyMiddleware:
    """Enforce platform activation, Origin, and reserved-subprotocol policy."""

    def __init__(self, app: ASGIApp, *, settings: RuntimeSettings) -> None:
        self.app = app
        self.settings = settings

    async def _deny(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
        *,
        error_code: str,
    ) -> None:
        bind_request_log_fields(
            scope,
            auth_outcome="rejected",
            error_code=error_code,
        )
        await deny_websocket_handshake(scope, receive, send, status_code=403)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "websocket":
            await self.app(scope, receive, send)
            return

        subprotocols = _requested_subprotocols(scope)
        if any(value.startswith(self.settings.auth_subprotocol_prefix) for value in subprotocols):
            await self._deny(
                scope,
                receive,
                send,
                error_code="websocket_auth_subprotocol_leaked",
            )
            return
        if WEBSOCKET_BRIDGE_SUBPROTOCOL in subprotocols:
            await self._deny(
                scope,
                receive,
                send,
                error_code="websocket_bridge_subprotocol_leaked",
            )
            return

        origins = _header_values(scope, b"origin")
        validated_origins = _header_values(scope, b"x-validated-cors-origin")
        if len(origins) > 1 or len(validated_origins) > 1:
            await self._deny(
                scope,
                receive,
                send,
                error_code="websocket_origin_conflict",
            )
            return
        if not origins:
            if validated_origins:
                await self._deny(
                    scope,
                    receive,
                    send,
                    error_code="websocket_origin_conflict",
                )
                return
            await self.app(scope, receive, send)
            return

        try:
            normalized_origin = normalize_request_origin(origins[0])
            allowed = origin_policy_allows(
                self.settings.allowed_origins,
                normalized_origin,
            )
            validated_origin = (
                normalize_request_origin(validated_origins[0]) if validated_origins else None
            )
        except OriginPolicyError:
            await self._deny(
                scope,
                receive,
                send,
                error_code="websocket_origin_invalid",
            )
            return

        if not allowed:
            await self._deny(
                scope,
                receive,
                send,
                error_code="websocket_origin_rejected",
            )
            return
        if validated_origin is not None and validated_origin != normalized_origin:
            await self._deny(
                scope,
                receive,
                send,
                error_code="websocket_origin_conflict",
            )
            return

        await self.app(scope, receive, send)


__all__ = [
    "WebSocketPolicyMiddleware",
    "deny_websocket_handshake",
]
