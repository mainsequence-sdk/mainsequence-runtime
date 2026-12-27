"""The Main Sequence platform's rules for code that runs inside a container.

Applications normally get this library through the Main Sequence SDKs. The
one entry point is :func:`install_runtime_layers`.
"""

from ._protocols import WEBSOCKET_AUTH_SUBPROTOCOL_PREFIX, WEBSOCKET_BRIDGE_SUBPROTOCOL
from .health import (
    DEPLOYMENT_HEALTH_PATH,
    READINESS_CHECK_STATE_ATTRIBUTE,
    READINESS_CHECK_TIMEOUT_SECONDS,
    RUNTIME_HEALTH_ABI_VERSION,
    DeploymentHealthMiddleware,
    DeploymentHealthRouteCollisionError,
    ReadinessCheck,
)
from .install import RuntimeLayersInstallError, install_runtime_layers
from .origins import (
    OriginPolicyError,
    cors_origin_rules,
    normalize_allowed_origins,
    normalize_origin,
    normalize_request_origin,
    origin_policy_allows,
)
from .request_log import (
    LifecycleLogMiddleware,
    RequestLogMiddleware,
    WebSocketLogMiddleware,
    bind_request_log_fields,
    parse_traceparent,
    request_log_fields,
)
from .settings import (
    FASTAPI_CORS_ALLOW_ORIGINS,
    FASTAPI_WEBSOCKET_AUTH_SUBPROTOCOL_PREFIX,
    FASTAPI_WEBSOCKET_MAX_MESSAGE_BYTES,
    FASTAPI_WEBSOCKET_PER_MESSAGE_DEFLATE,
    FASTAPI_WEBSOCKET_PING_INTERVAL_SECONDS,
    FASTAPI_WEBSOCKET_PING_TIMEOUT_SECONDS,
    HOSTED_VARIABLES,
    RuntimeSettings,
    RuntimeSettingsError,
    ServerLimits,
    is_hosted,
    load_runtime_settings,
)
from .websocket import WebSocketPolicyMiddleware

__all__ = [
    "DEPLOYMENT_HEALTH_PATH",
    "FASTAPI_CORS_ALLOW_ORIGINS",
    "FASTAPI_WEBSOCKET_AUTH_SUBPROTOCOL_PREFIX",
    "FASTAPI_WEBSOCKET_MAX_MESSAGE_BYTES",
    "FASTAPI_WEBSOCKET_PER_MESSAGE_DEFLATE",
    "FASTAPI_WEBSOCKET_PING_INTERVAL_SECONDS",
    "FASTAPI_WEBSOCKET_PING_TIMEOUT_SECONDS",
    "HOSTED_VARIABLES",
    "READINESS_CHECK_STATE_ATTRIBUTE",
    "READINESS_CHECK_TIMEOUT_SECONDS",
    "RUNTIME_HEALTH_ABI_VERSION",
    "WEBSOCKET_AUTH_SUBPROTOCOL_PREFIX",
    "WEBSOCKET_BRIDGE_SUBPROTOCOL",
    "DeploymentHealthMiddleware",
    "DeploymentHealthRouteCollisionError",
    "LifecycleLogMiddleware",
    "OriginPolicyError",
    "ReadinessCheck",
    "RequestLogMiddleware",
    "RuntimeLayersInstallError",
    "RuntimeSettings",
    "RuntimeSettingsError",
    "ServerLimits",
    "WebSocketLogMiddleware",
    "WebSocketPolicyMiddleware",
    "bind_request_log_fields",
    "cors_origin_rules",
    "install_runtime_layers",
    "is_hosted",
    "load_runtime_settings",
    "normalize_allowed_origins",
    "normalize_origin",
    "normalize_request_origin",
    "origin_policy_allows",
    "parse_traceparent",
    "request_log_fields",
]
