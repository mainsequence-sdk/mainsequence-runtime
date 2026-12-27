"""The deployment health answer.

The platform asks ``GET /ms-health-deployment`` whether a deployment is ready.
This layer answers that path before the application's own middleware and
routing run, so the application cannot block or change the answer.
"""

from __future__ import annotations

import asyncio
import inspect
import json
from collections.abc import Awaitable, Callable, Iterable
from typing import Any, cast

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ._logging import get_logger, safe_log

DEPLOYMENT_HEALTH_PATH = "/ms-health-deployment"
RUNTIME_HEALTH_ABI_VERSION = "1"
RUNTIME_HEALTH_ABI_VERSION_STATE_ATTRIBUTE = "mainsequence_runtime_health_abi_version"
READINESS_CHECK_STATE_ATTRIBUTE = "mainsequence_deployment_readiness_check"
READINESS_CHECK_TIMEOUT_SECONDS = 3.0

ReadinessCheck = Callable[[], bool | Awaitable[bool]]


class DeploymentHealthRouteCollisionError(RuntimeError):
    """Raised when the application declares the reserved health path itself."""


async def _invoke_readiness_check(check: ReadinessCheck) -> object:
    if inspect.iscoroutinefunction(check):
        async_check = cast(Callable[[], Awaitable[bool]], check)
        return await async_check()
    sync_check = cast(Callable[[], object], check)
    result = await asyncio.to_thread(sync_check)
    if inspect.isawaitable(result):
        return await cast(Awaitable[object], result)
    return result


def _join_route_path(prefix: str, path: str) -> str:
    if not prefix:
        return path or "/"
    if prefix == "/":
        prefix = ""
    if path == "/":
        path = ""
    joined = f"{prefix.rstrip('/')}/{path.lstrip('/')}"
    return joined or "/"


def _declared_route_paths(routes: Iterable[Any], *, prefix: str = "") -> Iterable[str]:
    for route in routes:
        path = getattr(route, "path", None)
        if not isinstance(path, str):
            continue
        full_path = _join_route_path(prefix, path)
        yield full_path
        nested_routes = getattr(route, "routes", None)
        if nested_routes is not None:
            yield from _declared_route_paths(nested_routes, prefix=full_path)


def require_deployment_health_path_available(app: Any) -> None:
    """Refuse an application that declares the reserved path, also through a mount."""

    if DEPLOYMENT_HEALTH_PATH in set(_declared_route_paths(getattr(app, "routes", ()))):
        raise DeploymentHealthRouteCollisionError(
            f"{DEPLOYMENT_HEALTH_PATH} is reserved by the Main Sequence runtime. "
            "Remove the application's own route or mount."
        )


class DeploymentHealthMiddleware:
    """Answer the reserved readiness path outside the application.

    ``readiness_owner`` is the application whose ``state`` may carry a
    readiness check under ``mainsequence_deployment_readiness_check``.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        readiness_owner: Any,
        component: str = "fapi_runtime",
    ) -> None:
        self.app = app
        self.readiness_owner = readiness_owner
        self.logger = get_logger(f"mainsequence_runtime.{component}")
        self._lifespan_started = False

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self._run_lifespan(scope, receive, send)
            return
        if scope["type"] == "http" and scope.get("path") == DEPLOYMENT_HEALTH_PATH:
            await self._health_response(scope, send)
            return
        await self.app(scope, receive, send)

    async def _run_lifespan(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def observe(message: Message) -> None:
            message_type = message["type"]
            if message_type == "lifespan.startup.complete":
                self._lifespan_started = True
            elif message_type in {
                "lifespan.startup.failed",
                "lifespan.shutdown.complete",
                "lifespan.shutdown.failed",
            }:
                self._lifespan_started = False
            await send(message)

        await self.app(scope, receive, observe)

    async def _is_ready(self) -> bool:
        if not self._lifespan_started:
            return False
        readiness_check: ReadinessCheck | None = getattr(
            getattr(self.readiness_owner, "state", None),
            READINESS_CHECK_STATE_ATTRIBUTE,
            None,
        )
        if readiness_check is None:
            return True
        try:
            async with asyncio.timeout(READINESS_CHECK_TIMEOUT_SECONDS):
                result = await _invoke_readiness_check(readiness_check)
            return result is True
        except TimeoutError:
            safe_log(self.logger, "warning", "Deployment readiness check timed out")
        except Exception as exc:
            # Only the exception's type is written: its text may carry secrets.
            safe_log(
                self.logger,
                "warning",
                "Deployment readiness check failed",
                error_type=type(exc).__name__,
            )
        return False

    async def _health_response(self, scope: Scope, send: Send) -> None:
        if scope.get("method") != "GET":
            await self._send_json(
                send,
                status=405,
                payload={"status": "method_not_allowed"},
                extra_headers=[(b"allow", b"GET")],
            )
            return

        ready = await self._is_ready()
        await self._send_json(
            send,
            status=200 if ready else 503,
            payload={"status": "ready" if ready else "not_ready"},
        )

    @staticmethod
    async def _send_json(
        send: Send,
        *,
        status: int,
        payload: dict[str, str],
        extra_headers: list[tuple[bytes, bytes]] | None = None,
    ) -> None:
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        headers = [
            (b"content-type", b"application/json"),
            (b"cache-control", b"no-store"),
            (b"content-length", str(len(body)).encode("ascii")),
            *(extra_headers or []),
        ]
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": headers,
            }
        )
        await send({"type": "http.response.body", "body": body})


__all__ = [
    "DEPLOYMENT_HEALTH_PATH",
    "READINESS_CHECK_STATE_ATTRIBUTE",
    "READINESS_CHECK_TIMEOUT_SECONDS",
    "RUNTIME_HEALTH_ABI_VERSION",
    "RUNTIME_HEALTH_ABI_VERSION_STATE_ATTRIBUTE",
    "DeploymentHealthMiddleware",
    "DeploymentHealthRouteCollisionError",
    "ReadinessCheck",
    "require_deployment_health_path_available",
]
