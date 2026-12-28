"""The one installer: the runtime layers, always outside the application.

Starlette builds an application's middleware stack once, on its first call,
and puts every middleware added later outside the ones added earlier. A layer
added with ``add_middleware`` while the application is being built would
therefore end up inside whatever the application adds afterwards.

The installer instead replaces the application's ``build_middleware_stack``.
The replacement builds the stack the application declared, then wraps the
result. The runtime layers are therefore outside every middleware of the
application, Starlette's own error and exception layers included, however
many middlewares the application adds after the call.

Order, outermost first:

1. the deployment health answer;
2. the lifecycle log, the HTTP request log and the WebSocket log;
3. CORS;
4. the WebSocket check;
5. the application.

The health answer is always installed. The caller may leave out the request
log, CORS or the WebSocket check when it provides its own.

No setting is required. CORS is installed when the origin list is not empty.
The WebSocket check is installed when the origin list is not empty or the
process is hosted, so a hosted application without an origin list refuses
every browser WebSocket.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from typing import Any

from starlette.applications import Starlette
from starlette.middleware.cors import CORSMiddleware
from starlette.types import ASGIApp

from ._logging import get_logger, safe_log
from ._protocols import WEBSOCKET_AUTH_SUBPROTOCOL_PREFIX
from .health import (
    RUNTIME_HEALTH_ABI_VERSION,
    RUNTIME_HEALTH_ABI_VERSION_STATE_ATTRIBUTE,
    DeploymentHealthMiddleware,
    require_deployment_health_path_available,
)
from .origins import OriginPolicyError, cors_origin_rules
from .request_log import DEFAULT_COMPONENT, DEFAULT_RUNTIME_KIND, wrap_request_log
from .settings import OriginPolicy, RuntimeSettingsError, is_hosted, load_origin_policy
from .websocket import WebSocketPolicyMiddleware

_INSTALLED_MARK = "_mainsequence_runtime_layers"


class RuntimeLayersInstallError(RuntimeError):
    """Raised when the runtime layers cannot be guaranteed to be the outermost ones."""


def _cors_rules(
    policy: OriginPolicy | None, logger: Any, *, enabled: bool
) -> tuple[list[str], str | None]:
    if policy is None:
        return [], None
    try:
        exact_origins, allow_origin_regex = cors_origin_rules(list(policy.allowed_origins))
    except OriginPolicyError as exc:
        raise RuntimeSettingsError(f"Invalid CORS policy: {exc}") from exc
    if not enabled:
        return [], None
    if exact_origins or allow_origin_regex is not None:
        safe_log(
            logger,
            "info",
            "Enabled CORS",
            allowed_origins=exact_origins,
            allow_origin_regex=allow_origin_regex,
        )
    return exact_origins, allow_origin_regex


def install_runtime_layers(
    app: Starlette,
    *,
    component: str = DEFAULT_COMPONENT,
    runtime_kind: str = DEFAULT_RUNTIME_KIND,
    environment: Mapping[str, str] | None = None,
    request_log: bool = True,
    cors: bool = True,
    websocket_check: bool = True,
) -> None:
    """Install the platform's runtime layers around ``app``, outside everything else.

    Call it once, while the application is being built, for example right after
    ``app = FastAPI()``. Middlewares and routes added afterwards stay inside the
    runtime layers.

    ``component`` and ``runtime_kind`` are written on every log line.
    ``environment`` defaults to ``os.environ``.

    The health answer is always installed. ``request_log=False`` leaves out
    the lifecycle, HTTP and WebSocket log layers; ``cors=False`` leaves out the
    CORS layer; ``websocket_check=False`` leaves out the WebSocket check. When
    both ``cors`` and ``websocket_check`` are false, the two settings are not
    read at all.

    No setting is required, hosted or not. CORS is installed when
    ``FASTAPI_CORS_ALLOW_ORIGINS`` is set and not empty. The WebSocket check is
    installed when that list is not empty or the process is hosted; the
    reserved prefix comes from its variable or is the canonical value. The
    limits of the server that runs the application are that server's own
    settings and are not read.

    Raise ``RuntimeLayersInstallError`` when the middleware stack is already
    built or the layers are already installed, ``RuntimeSettingsError`` when a
    setting is invalid, and ``DeploymentHealthRouteCollisionError`` when the
    application declares the reserved health path (checked now and again when
    the stack is built).
    """

    if not isinstance(app, Starlette):
        raise TypeError("install_runtime_layers needs a Starlette application, FastAPI included.")
    if getattr(app, "middleware_stack", None) is not None:
        raise RuntimeLayersInstallError(
            "The application's middleware stack is already built, so the runtime "
            "layers can no longer be placed outside it. Install them before the "
            "application serves its first request or starts its lifespan."
        )
    if getattr(app.build_middleware_stack, _INSTALLED_MARK, False):
        raise RuntimeLayersInstallError(
            "The runtime layers are already installed on this application."
        )

    require_deployment_health_path_available(app)
    source = os.environ if environment is None else environment
    policy = load_origin_policy(source) if cors or websocket_check else None
    websocket_policy = (
        policy
        if websocket_check and policy is not None and (policy.allowed_origins or is_hosted(source))
        else None
    )
    logger = get_logger(f"mainsequence_runtime.{component}")
    exact_origins, allow_origin_regex = _cors_rules(policy, logger, enabled=cors)
    reserved_prefix = (
        policy.auth_subprotocol_prefix if policy is not None else WEBSOCKET_AUTH_SUBPROTOCOL_PREFIX
    )
    build_application_stack: Callable[[], ASGIApp] = app.build_middleware_stack

    def build_middleware_stack() -> ASGIApp:
        # Routes are added after the installer runs, so the reserved path is
        # checked again once the application is complete.
        require_deployment_health_path_available(app)
        stack = build_application_stack()
        if websocket_policy is not None:
            stack = WebSocketPolicyMiddleware(stack, settings=websocket_policy)
        if exact_origins or allow_origin_regex is not None:
            stack = CORSMiddleware(
                stack,
                allow_origins=exact_origins,
                allow_origin_regex=allow_origin_regex,
                allow_methods=["*"],
                allow_headers=["*"],
            )
        if request_log:
            stack = wrap_request_log(
                stack,
                component=component,
                runtime_kind=runtime_kind,
                reserved_websocket_subprotocol_prefix=reserved_prefix,
            )
        return DeploymentHealthMiddleware(stack, readiness_owner=app, component=component)

    setattr(build_middleware_stack, _INSTALLED_MARK, True)
    app.build_middleware_stack = build_middleware_stack  # type: ignore[method-assign]
    setattr(app.state, RUNTIME_HEALTH_ABI_VERSION_STATE_ATTRIBUTE, RUNTIME_HEALTH_ABI_VERSION)


__all__ = [
    "RuntimeLayersInstallError",
    "install_runtime_layers",
]
