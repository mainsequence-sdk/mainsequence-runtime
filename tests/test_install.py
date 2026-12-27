"""The runtime layers stay the outermost ones, whatever the application adds later."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

import pytest
from _support import RecordingLogger, runtime_environment
from fastapi import FastAPI, Request, Response, WebSocket
from fastapi.testclient import TestClient
from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send
from starlette.websockets import WebSocketDisconnect

from mainsequence_runtime import (
    DEPLOYMENT_HEALTH_PATH,
    RuntimeLayersInstallError,
    RuntimeSettings,
    RuntimeSettingsError,
    install_runtime_layers,
)

ALLOWED_ORIGIN = "https://allowed.example.com"
HOSTED = {"APP_NAME": "example-application"}


class FailingMiddleware:
    """A client middleware that raises before the application runs."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["path"] == "/fails":
            raise RuntimeError("client middleware failure")
        await self.app(scope, receive, send)


class BlockingMiddleware:
    """A client middleware that refuses every HTTP request it sees."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            await PlainTextResponse("blocked by the application", status_code=403)(
                scope, receive, send
            )
            return
        await self.app(scope, receive, send)


def _recording(monkeypatch: pytest.MonkeyPatch) -> RecordingLogger:
    """Record the request log's lines for the whole test: the layers are built later."""

    recorder = RecordingLogger()
    monkeypatch.setattr("mainsequence_runtime.request_log.get_logger", lambda _name: recorder)
    return recorder


def _hosted_environment() -> dict[str, str]:
    return {**HOSTED, **runtime_environment(FASTAPI_CORS_ALLOW_ORIGINS=ALLOWED_ORIGIN)}


def _terminals(recorder: RecordingLogger) -> list[dict[str, object]]:
    return [event for event in recorder.events if event["event"].startswith("http.request.")]


def test_layers_added_before_client_middleware_stay_outside_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = FastAPI()
    recorder = _recording(monkeypatch)
    install_runtime_layers(app, environment=_hosted_environment())

    @app.get("/items")
    def items() -> dict[str, bool]:  # pragma: no cover - blocked before it runs
        return {"ok": True}

    # Added after the install: Starlette places these outside earlier ones.
    app.add_middleware(BlockingMiddleware)
    app.add_middleware(FailingMiddleware)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["only.example.com"])

    with TestClient(app, raise_server_exceptions=False) as client:
        health = client.get(DEPLOYMENT_HEALTH_PATH)
        refused_host = client.get("/items", headers={"Origin": ALLOWED_ORIGIN})
        client.headers["host"] = "only.example.com"
        failing = client.get("/fails", headers={"Origin": ALLOWED_ORIGIN})
        blocked = client.get(
            "/items",
            headers={"Origin": ALLOWED_ORIGIN, "x-request-id": "request-blocked"},
        )

    # The client's host check does not block the health answer.
    assert health.status_code == 200
    assert health.json() == {"status": "ready"}

    # An error produced by the client's outer middleware still carries CORS.
    assert failing.status_code == 500
    assert failing.headers["access-control-allow-origin"] == ALLOWED_ORIGIN
    assert refused_host.status_code == 400
    assert refused_host.headers["access-control-allow-origin"] == ALLOWED_ORIGIN
    assert blocked.status_code == 403
    assert blocked.headers["access-control-allow-origin"] == ALLOWED_ORIGIN

    # Every request is logged once, with what the client finally answered.
    terminals = _terminals(recorder)
    assert [(event["event"], event["status_code"]) for event in terminals] == [
        ("http.request.completed", 400),
        ("http.request.failed", 500),
        ("http.request.completed", 403),
    ]
    assert terminals[1]["error_type"] == "RuntimeError"
    assert terminals[2]["request_id"] == "request-blocked"
    assert blocked.headers["x-request-id"] == "request-blocked"
    assert "client middleware failure" not in str(recorder.events)


def test_client_middleware_decorator_after_install_stays_inside(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = FastAPI()
    recorder = _recording(monkeypatch)
    install_runtime_layers(app, environment={})
    seen: list[str] = []

    @app.middleware("http")
    async def observe(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        seen.append(request.url.path)
        return JSONResponse({"blocked": True}, status_code=401)

    with TestClient(app) as client:
        assert client.get(DEPLOYMENT_HEALTH_PATH).status_code == 200
        assert client.get("/anything").status_code == 401

    assert seen == ["/anything"]
    assert [event["status_code"] for event in _terminals(recorder)] == [401]


def test_works_with_a_plain_starlette_application(monkeypatch: pytest.MonkeyPatch) -> None:
    async def hello(_request: Request) -> PlainTextResponse:
        return PlainTextResponse("hello")

    app = Starlette(routes=[Route("/hello", hello)])
    recorder = _recording(monkeypatch)
    install_runtime_layers(app, environment={})
    app.add_middleware(BaseHTTPMiddleware, dispatch=lambda request, call_next: call_next(request))

    with TestClient(app) as client:
        assert client.get(DEPLOYMENT_HEALTH_PATH).json() == {"status": "ready"}
        response = client.get("/hello")

    assert response.text == "hello"
    assert response.headers["x-request-id"]
    assert [event["route"] for event in _terminals(recorder)] == ["/hello"]


def test_lifecycle_events_carry_the_given_component_and_runtime_kind(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = FastAPI()
    recorder = _recording(monkeypatch)
    install_runtime_layers(
        app,
        component="agent_runtime",
        runtime_kind="agent",
        environment={},
    )

    with TestClient(app) as client:
        client.get("/missing")

    assert [event["event"] for event in recorder.events] == [
        "runtime.started",
        "runtime.ready",
        "http.request.completed",
        "runtime.shutdown",
    ]
    assert {event["component"] for event in recorder.events} == {"agent_runtime"}
    assert {event["runtime_kind"] for event in recorder.events} == {"agent"}


def test_default_component_and_runtime_kind_are_the_fastapi_ones(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = FastAPI()
    recorder = _recording(monkeypatch)
    install_runtime_layers(app, environment={})

    with TestClient(app) as client:
        client.get("/missing")

    assert {event["component"] for event in recorder.events} == {"fapi_runtime"}
    assert {event["runtime_kind"] for event in recorder.events} == {"fastapi"}


def test_install_refuses_an_application_whose_stack_is_built() -> None:
    app = FastAPI()
    TestClient(app).get("/")

    with pytest.raises(RuntimeLayersInstallError, match="already built"):
        install_runtime_layers(app, environment={})


def test_install_refuses_a_second_call() -> None:
    app = FastAPI()
    install_runtime_layers(app, environment={})

    with pytest.raises(RuntimeLayersInstallError, match="already installed"):
        install_runtime_layers(app, environment={})


def test_install_refuses_an_object_that_is_not_a_starlette_application() -> None:
    with pytest.raises(TypeError):
        install_runtime_layers(object(), environment={})  # type: ignore[arg-type]


def test_not_hosted_without_settings_skips_cors_and_the_websocket_check() -> None:
    app = FastAPI()

    @app.websocket("/ws")
    async def echo(websocket: WebSocket) -> None:
        await websocket.accept()
        await websocket.send_text("hello")
        await websocket.close()

    assert install_runtime_layers(app, environment={}) is None

    with TestClient(app) as client:
        response = client.get("/missing", headers={"Origin": ALLOWED_ORIGIN})
        with client.websocket_connect(
            "/ws", headers={"Origin": "https://anyone.example.net"}
        ) as websocket:
            assert websocket.receive_text() == "hello"

    assert "access-control-allow-origin" not in response.headers


def test_hosted_without_settings_fails_at_install() -> None:
    for variable in (
        "APP_NAME",
        "FASTAPI_PUBLIC_BASE_URL",
        "MAINSEQUENCE_CALLER_ASSERTION_ISSUER",
        "MAINSEQUENCE_CALLER_ASSERTION_JWKS_URL",
    ):
        with pytest.raises(RuntimeSettingsError):
            install_runtime_layers(FastAPI(), environment={variable: "set"})


def test_an_empty_hosted_variable_does_not_mean_hosted() -> None:
    assert install_runtime_layers(FastAPI(), environment={"APP_NAME": ""}) is None


def test_settings_present_but_invalid_fail_at_install_even_when_not_hosted() -> None:
    with pytest.raises(RuntimeSettingsError):
        install_runtime_layers(
            FastAPI(),
            environment=runtime_environment(FASTAPI_WEBSOCKET_PING_INTERVAL_SECONDS="0"),
        )
    with pytest.raises(RuntimeSettingsError, match="FASTAPI_CORS_ALLOW_ORIGINS"):
        install_runtime_layers(
            FastAPI(),
            environment={"FASTAPI_CORS_ALLOW_ORIGINS": "https://example.com/path"},
        )
    with pytest.raises(RuntimeSettingsError, match="FASTAPI_WEBSOCKET_AUTH_SUBPROTOCOL_PREFIX"):
        install_runtime_layers(
            FastAPI(),
            environment={
                "FASTAPI_CORS_ALLOW_ORIGINS": ALLOWED_ORIGIN,
                "FASTAPI_WEBSOCKET_AUTH_SUBPROTOCOL_PREFIX": "other.",
            },
        )


def test_install_reads_os_environ_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in _hosted_environment().items():
        monkeypatch.setenv(name, value)

    settings = install_runtime_layers(FastAPI())

    assert isinstance(settings, RuntimeSettings)
    assert settings.allowed_origins == (ALLOWED_ORIGIN,)
    assert settings.server_limits() == {
        "ping_interval_seconds": 20.0,
        "ping_timeout_seconds": 20.0,
        "max_message_bytes": 16777216,
        "per_message_deflate": False,
    }


def test_hosted_with_no_allowed_origins_installs_no_cors_but_checks_websockets() -> None:
    app = FastAPI()

    @app.websocket("/ws")
    async def echo(websocket: WebSocket) -> None:  # pragma: no cover - refused first
        await websocket.accept()

    @app.get("/items")
    def items() -> dict[str, bool]:
        return {"ok": True}

    settings = install_runtime_layers(
        app, environment={**HOSTED, **runtime_environment(FASTAPI_CORS_ALLOW_ORIGINS="")}
    )
    assert settings is not None
    assert settings.allowed_origins == ()

    with TestClient(app) as client:
        response = client.get("/items", headers={"Origin": ALLOWED_ORIGIN})
        with (
            pytest.raises(WebSocketDisconnect),
            client.websocket_connect("/ws", headers={"Origin": ALLOWED_ORIGIN}),
        ):
            pass  # pragma: no cover

    assert response.status_code == 200
    assert "access-control-allow-origin" not in response.headers


def test_websocket_check_runs_outside_client_middleware_and_is_logged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = FastAPI()
    recorder = _recording(monkeypatch)
    install_runtime_layers(app, environment=_hosted_environment())
    entered: list[str] = []

    class RecordingMiddleware:
        def __init__(self, inner: ASGIApp) -> None:
            self.inner = inner

        async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
            entered.append(scope["type"])
            await self.inner(scope, receive, send)

    @app.websocket("/ws")
    async def echo(websocket: WebSocket) -> None:
        await websocket.accept()
        await websocket.send_text("hello")
        await websocket.close()

    app.add_middleware(RecordingMiddleware)

    with TestClient(app) as client:
        with client.websocket_connect("/ws", headers={"Origin": ALLOWED_ORIGIN}) as websocket:
            assert websocket.receive_text() == "hello"
        with (
            pytest.raises(WebSocketDisconnect),
            client.websocket_connect("/ws", headers={"Origin": "https://other.example.com"}),
        ):
            pass  # pragma: no cover

    assert entered.count("websocket") == 1
    connections = [
        event for event in recorder.events if event["event"] == "websocket.connection.completed"
    ]
    assert [event["outcome"] for event in connections] == ["success", "rejected"]
    assert connections[1]["error_code"] == "websocket_origin_rejected"
    assert connections[1]["auth_outcome"] == "rejected"


def _echo_application() -> FastAPI:
    app = FastAPI()

    @app.get("/items")
    def items() -> dict[str, bool]:
        return {"ok": True}

    @app.websocket("/ws")
    async def echo(websocket: WebSocket) -> None:
        await websocket.accept()
        await websocket.send_text("hello")
        await websocket.close()

    return app


def _websocket_accepted(client: TestClient, origin: str) -> bool:
    try:
        with client.websocket_connect("/ws", headers={"Origin": origin}) as websocket:
            return websocket.receive_text() == "hello"
    except WebSocketDisconnect:
        return False


def test_health_answer_alone_needs_no_settings_even_when_hosted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _echo_application()
    recorder = _recording(monkeypatch)
    health_recorder = RecordingLogger()
    monkeypatch.setattr("mainsequence_runtime.health.get_logger", lambda _name: health_recorder)

    settings = install_runtime_layers(
        app, environment=HOSTED, request_log=False, cors=False, websocket_check=False
    )
    assert settings is None

    with TestClient(app) as client:
        health = client.get(DEPLOYMENT_HEALTH_PATH)
        response = client.get("/items", headers={"Origin": ALLOWED_ORIGIN})
        assert _websocket_accepted(client, "https://anyone.example.net")

        def failing_check() -> bool:
            raise RuntimeError("secret detail")

        app.state.mainsequence_deployment_readiness_check = failing_check
        not_ready = client.get(DEPLOYMENT_HEALTH_PATH)

    assert health.status_code == 200
    assert health.json() == {"status": "ready"}
    assert response.status_code == 200
    assert "access-control-allow-origin" not in response.headers
    assert "x-request-id" not in response.headers
    assert recorder.events == []

    # The health layer still writes its own warning without the request log.
    assert not_ready.status_code == 503
    assert [(event["level"], event["event"]) for event in health_recorder.events] == [
        ("warning", "Deployment readiness check failed")
    ]
    assert "secret detail" not in str(health_recorder.events)


def test_health_answer_alone_stays_outside_client_middleware(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = FastAPI()
    recorder = _recording(monkeypatch)
    install_runtime_layers(
        app, environment=HOSTED, request_log=False, cors=False, websocket_check=False
    )

    @app.get("/items")
    def items() -> dict[str, bool]:  # pragma: no cover - blocked before it runs
        return {"ok": True}

    app.add_middleware(BlockingMiddleware)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["only.example.com"])

    with TestClient(app) as client:
        health = client.get(DEPLOYMENT_HEALTH_PATH)
        refused_host = client.get("/items")
        client.headers["host"] = "only.example.com"
        blocked = client.get("/items")

    assert health.status_code == 200
    assert health.json() == {"status": "ready"}
    assert refused_host.status_code == 400
    assert blocked.status_code == 403
    assert recorder.events == []


def test_request_log_false_leaves_out_only_the_request_log(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _echo_application()
    recorder = _recording(monkeypatch)
    settings = install_runtime_layers(app, environment=_hosted_environment(), request_log=False)
    assert isinstance(settings, RuntimeSettings)

    with TestClient(app) as client:
        assert client.get(DEPLOYMENT_HEALTH_PATH).status_code == 200
        response = client.get("/items", headers={"Origin": ALLOWED_ORIGIN})
        assert _websocket_accepted(client, ALLOWED_ORIGIN)
        assert not _websocket_accepted(client, "https://other.example.com")

    assert response.headers["access-control-allow-origin"] == ALLOWED_ORIGIN
    assert "x-request-id" not in response.headers
    assert recorder.events == []


def test_cors_false_leaves_out_only_cors(monkeypatch: pytest.MonkeyPatch) -> None:
    app = _echo_application()
    recorder = _recording(monkeypatch)
    settings = install_runtime_layers(app, environment=_hosted_environment(), cors=False)
    assert isinstance(settings, RuntimeSettings)

    with TestClient(app) as client:
        assert client.get(DEPLOYMENT_HEALTH_PATH).status_code == 200
        response = client.get("/items", headers={"Origin": ALLOWED_ORIGIN})
        assert _websocket_accepted(client, ALLOWED_ORIGIN)
        assert not _websocket_accepted(client, "https://other.example.com")

    assert "access-control-allow-origin" not in response.headers
    assert response.headers["x-request-id"]
    assert [event["status_code"] for event in _terminals(recorder)] == [200]


def test_websocket_check_false_leaves_out_only_the_websocket_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _echo_application()
    recorder = _recording(monkeypatch)
    settings = install_runtime_layers(app, environment=_hosted_environment(), websocket_check=False)
    assert isinstance(settings, RuntimeSettings)

    with TestClient(app) as client:
        assert client.get(DEPLOYMENT_HEALTH_PATH).status_code == 200
        response = client.get("/items", headers={"Origin": ALLOWED_ORIGIN})
        assert _websocket_accepted(client, "https://other.example.com")

    assert response.headers["access-control-allow-origin"] == ALLOWED_ORIGIN
    assert [event["status_code"] for event in _terminals(recorder)] == [200]
    connections = [
        event for event in recorder.events if event["event"] == "websocket.connection.completed"
    ]
    assert [event["outcome"] for event in connections] == ["success"]


def test_hosted_without_settings_still_fails_when_one_of_cors_or_websocket_check_is_on() -> None:
    with pytest.raises(RuntimeSettingsError):
        install_runtime_layers(FastAPI(), environment=HOSTED, cors=False)
    with pytest.raises(RuntimeSettingsError):
        install_runtime_layers(FastAPI(), environment=HOSTED, websocket_check=False)


def test_not_hosted_origin_list_alone_installs_cors_and_the_websocket_check() -> None:
    app = _echo_application()

    settings = install_runtime_layers(
        app, environment={"FASTAPI_CORS_ALLOW_ORIGINS": ALLOWED_ORIGIN}
    )
    # No server limits were set, so there are none to give the server.
    assert settings is None

    with TestClient(app) as client:
        allowed = client.get("/items", headers={"Origin": ALLOWED_ORIGIN})
        other = client.get("/items", headers={"Origin": "https://other.example.com"})
        assert _websocket_accepted(client, ALLOWED_ORIGIN)
        assert not _websocket_accepted(client, "https://other.example.com")

    assert allowed.headers["access-control-allow-origin"] == ALLOWED_ORIGIN
    assert "access-control-allow-origin" not in other.headers


def test_not_hosted_origin_list_uses_the_canonical_reserved_prefix() -> None:
    app = _echo_application()
    install_runtime_layers(app, environment={"FASTAPI_CORS_ALLOW_ORIGINS": ALLOWED_ORIGIN})

    with (
        TestClient(app) as client,
        pytest.raises(WebSocketDisconnect),
        client.websocket_connect(
            "/ws",
            headers={"Origin": ALLOWED_ORIGIN},
            subprotocols=["mainsequence.ws-ticket.secret"],
        ),
    ):
        pass  # pragma: no cover


def test_not_hosted_with_all_four_server_limits_returns_them() -> None:
    environment = runtime_environment(FASTAPI_CORS_ALLOW_ORIGINS=ALLOWED_ORIGIN)
    del environment["FASTAPI_WEBSOCKET_AUTH_SUBPROTOCOL_PREFIX"]

    settings = install_runtime_layers(FastAPI(), environment=environment)

    assert isinstance(settings, RuntimeSettings)
    assert settings.allowed_origins == (ALLOWED_ORIGIN,)
    assert settings.auth_subprotocol_prefix == "mainsequence.ws-ticket."
    assert settings.server_limits()["max_message_bytes"] == 16777216


def test_not_hosted_with_only_some_server_limits_fails_at_install() -> None:
    with pytest.raises(RuntimeSettingsError, match="FASTAPI_WEBSOCKET_PING_TIMEOUT_SECONDS"):
        install_runtime_layers(
            FastAPI(),
            environment={
                "FASTAPI_CORS_ALLOW_ORIGINS": ALLOWED_ORIGIN,
                "FASTAPI_WEBSOCKET_PING_INTERVAL_SECONDS": "20",
            },
        )


def test_hosted_with_only_the_origin_list_still_fails_at_install() -> None:
    with pytest.raises(RuntimeSettingsError):
        install_runtime_layers(
            FastAPI(), environment={**HOSTED, "FASTAPI_CORS_ALLOW_ORIGINS": ALLOWED_ORIGIN}
        )
