import asyncio
from unittest.mock import patch

import pytest
from _support import FailingLogger, RecordingLogger
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import PlainTextResponse, StreamingResponse
from fastapi.testclient import TestClient
from structlog.contextvars import get_contextvars

from mainsequence_runtime import (
    DEPLOYMENT_HEALTH_PATH,
    RequestLogMiddleware,
    bind_request_log_fields,
    install_runtime_layers,
    parse_traceparent,
)
from mainsequence_runtime.request_log import PROBE_PATH, wrap_request_log

_GET_LOGGER = "mainsequence_runtime.request_log.get_logger"
_TRACE_ID = "4bf92f3577b34da6a3ce929d0e0e4736"
_PARENT_ID = "00f067aa0ba902b7"
_INVALID_TRACEPARENTS = (
    "",
    "not-a-traceparent",
    f"00-{_TRACE_ID}-{_PARENT_ID}",
    f"00-{_TRACE_ID}-{_PARENT_ID}-01-extra",
    f"00-{'0' * 32}-{_PARENT_ID}-01",
    f"00-{_TRACE_ID}-{'0' * 16}-01",
    f"00-{_TRACE_ID[:-1]}-{_PARENT_ID}-01",
)


def _terminal(events):
    return [event for event in events if event["event"].startswith("http.request.")][-1]


def test_request_terminal_log_has_correlation_route_and_latency():
    app = FastAPI()

    @app.get("/widgets/{widget_uid}")
    def widget(widget_uid: str):
        return {"uid": widget_uid}

    recorder = RecordingLogger()
    with patch(_GET_LOGGER, return_value=recorder):
        runtime = wrap_request_log(app)

    response = TestClient(runtime).get(
        "/widgets/42?secret=do-not-log",
        headers={"X-Request-ID": "request-123"},
    )

    assert response.status_code == 200
    assert response.headers["x-request-id"] == "request-123"
    terminal = _terminal(recorder.events)
    assert terminal["event"] == "http.request.completed"
    assert terminal["request_id"] == "request-123"
    assert terminal["route"] == "/widgets/{widget_uid}"
    assert terminal["status_code"] == 200
    assert terminal["status_class"] == "2xx"
    assert terminal["outcome"] == "success"
    assert terminal["duration_ms"] >= 0
    assert terminal["protocol"].startswith("HTTP/")
    assert terminal["content_type"] == "application/json"
    assert terminal["active_requests_at_start"] == 1
    assert "secret" not in str(terminal)
    assert not any(event["event"] == "http.request.started" for event in recorder.events)
    assert (
        len([event for event in recorder.events if event["event"].startswith("http.request.")]) == 1
    )


def test_parse_traceparent_returns_ids_only_for_a_valid_value():
    assert parse_traceparent(f"00-{_TRACE_ID}-{_PARENT_ID}-01") == (
        _TRACE_ID,
        _PARENT_ID,
        True,
    )
    assert parse_traceparent(f"  00-{_TRACE_ID.upper()}-{_PARENT_ID}-00 ") == (
        _TRACE_ID,
        _PARENT_ID,
        False,
    )
    for invalid in (None, *_INVALID_TRACEPARENTS):
        assert parse_traceparent(invalid) is None, invalid


def test_request_continues_a_valid_traceparent_and_starts_a_trace_otherwise():
    app = FastAPI()

    @app.get("/widgets")
    def widgets():
        return {}

    recorder = RecordingLogger()
    with patch(_GET_LOGGER, return_value=recorder):
        client = TestClient(wrap_request_log(app))

    client.get("/widgets", headers={"traceparent": f"00-{_TRACE_ID}-{_PARENT_ID}-01"})
    continued = _terminal(recorder.events)
    assert continued["trace_id"] == _TRACE_ID
    assert continued["parent_span_id"] == _PARENT_ID
    assert continued["trace_sampled"] is True
    assert len(continued["span_id"]) == 16
    assert continued["span_id"] != _PARENT_ID

    for invalid in (None, *_INVALID_TRACEPARENTS):
        client.get("/widgets", headers={} if invalid is None else {"traceparent": invalid})
        started = _terminal(recorder.events)
        assert len(started["trace_id"]) == 32, invalid
        assert started["trace_id"] != _TRACE_ID, invalid
        assert "parent_span_id" not in started, invalid
        assert started["trace_sampled"] is False, invalid


def test_project_context_cannot_replace_platform_correlation():
    app = FastAPI()

    @app.get("/context")
    def context(request: Request):
        bind_request_log_fields(
            request.scope,
            request_id="application-forged-request",
            trace_id="application-forged-trace",
            domain_operation="lookup",
        )
        return {"ok": True}

    recorder = RecordingLogger()
    with patch(_GET_LOGGER, return_value=recorder):
        runtime = wrap_request_log(app)

    response = TestClient(runtime).get(
        "/context",
        headers={"X-Request-ID": "platform-request"},
    )

    terminal = _terminal(recorder.events)
    assert response.status_code == 200
    assert terminal["request_id"] == "platform-request"
    assert terminal["trace_id"] != "application-forged-trace"
    assert terminal["domain_operation"] == "lookup"


def test_stream_and_exception_each_emit_one_terminal_event():
    app = FastAPI()

    @app.get("/stream")
    def stream():
        async def content():
            yield b"one"
            yield b"two"

        return StreamingResponse(content())

    @app.get("/explode")
    def explode():
        raise ValueError("private failure detail")

    recorder = RecordingLogger()
    with patch(_GET_LOGGER, return_value=recorder):
        runtime = wrap_request_log(app)

    with TestClient(runtime, raise_server_exceptions=False) as client:
        assert client.get("/stream").status_code == 200
        assert client.get("/explode").status_code == 500

    terminals = [
        event
        for event in recorder.events
        if event["event"] in {"http.request.completed", "http.request.failed"}
    ]
    assert len(terminals) == 2
    assert terminals[0]["is_streaming"] is True
    assert terminals[0]["response_size_bytes"] == 6
    assert terminals[1]["event"] == "http.request.failed"
    assert terminals[1]["status_code"] == 500
    assert "private failure detail" not in str(recorder.events)


def test_framework_rejections_each_have_one_safe_terminal_event():
    app = FastAPI()

    @app.get("/widgets/{widget_uid}")
    def widget(widget_uid: int):
        return {"uid": widget_uid}

    @app.get("/private")
    def private():
        raise HTTPException(status_code=401, detail="private authorization failure")

    recorder = RecordingLogger()
    with patch(_GET_LOGGER, return_value=recorder):
        runtime = wrap_request_log(app)

    with TestClient(runtime) as client:
        assert client.get("/missing").status_code == 404
        assert client.get("/widgets/not-a-number").status_code == 422
        assert client.get("/private").status_code == 401

    terminals = [event for event in recorder.events if event["event"].startswith("http.")]
    assert [event["status_code"] for event in terminals] == [404, 422, 401]
    assert all(event["outcome"] == "rejected" for event in terminals)
    assert terminals[1]["validation_error_count"] == 1
    assert "private authorization failure" not in str(terminals)


def test_cancelled_and_disconnected_requests_keep_one_terminal_event():
    recorder = RecordingLogger()

    async def cancelled(scope, receive, send):
        raise asyncio.CancelledError

    async def disconnected(scope, receive, send):
        assert (await receive())["type"] == "http.disconnect"
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    def scope(path):
        return {
            "type": "http",
            "method": "GET",
            "path": path,
            "headers": [],
            "http_version": "1.1",
        }

    async def receive_disconnect():
        return {"type": "http.disconnect"}

    async def send(_message):
        return None

    async def exercise():
        with patch(_GET_LOGGER, return_value=recorder):
            cancelled_runtime = wrap_request_log(cancelled)
            disconnected_runtime = wrap_request_log(disconnected)
        with pytest.raises(asyncio.CancelledError):
            await cancelled_runtime(scope("/cancelled"), receive_disconnect, send)
        await disconnected_runtime(scope("/disconnected"), receive_disconnect, send)

    asyncio.run(exercise())

    terminals = [event for event in recorder.events if event["event"].startswith("http.")]
    assert [event["event"] for event in terminals] == [
        "http.request.cancelled",
        "http.request.completed",
    ]
    assert [event["outcome"] for event in terminals] == ["cancelled", "disconnected"]
    assert terminals[1]["client_disconnected"] is True


def test_application_context_is_inherited_once_and_cleared_between_requests(monkeypatch):
    monkeypatch.setenv("MAINSEQUENCE_ORGANIZATION_ENVIRONMENT_UID", "environment-1")
    app = FastAPI()
    recorder = RecordingLogger()

    @app.get("/context")
    async def context():
        recorder.info("code_repository.domain.completed", **get_contextvars())
        return {"ok": True}

    with patch(_GET_LOGGER, return_value=recorder):
        runtime = wrap_request_log(app)
    with TestClient(runtime) as client:
        assert (
            client.get(
                "/context",
                headers={"x-request-id": "request-first"},
            ).status_code
            == 200
        )
        assert client.get("/context", headers={"x-request-id": "request-second"}).status_code == 200

    application_events = [
        event for event in recorder.events if event["event"] == "code_repository.domain.completed"
    ]
    assert [event["request_id"] for event in application_events] == [
        "request-first",
        "request-second",
    ]
    assert all(
        event["organization_environment_uid"] == "environment-1" for event in application_events
    )


def test_logging_failure_does_not_change_the_http_response():
    app = FastAPI()

    @app.get("/health")
    def health():
        return {"ok": True}

    with patch(
        _GET_LOGGER,
        return_value=FailingLogger(),
    ):
        runtime = wrap_request_log(app)

    response = TestClient(runtime).get("/health")

    assert response.status_code == 200
    assert response.json() == {"ok": True}
    assert response.headers["x-request-id"]


def test_deployment_health_answers_are_not_request_logged(monkeypatch):
    recorder = RecordingLogger()
    monkeypatch.setattr(_GET_LOGGER, lambda _name: recorder)
    app = FastAPI()
    install_runtime_layers(app, environment={})

    with TestClient(app) as client:
        for _ in range(3):
            response = client.get(DEPLOYMENT_HEALTH_PATH)
            assert response.status_code == 200

    assert not any(event["event"].startswith("http.request.") for event in recorder.events)
    assert not any(event["event"].startswith("runtime.probe.") for event in recorder.events)
    assert [event["event"] for event in recorder.events] == [
        "runtime.started",
        "runtime.ready",
        "runtime.shutdown",
    ]


def test_probe_failure_is_rate_limited_and_recovery_is_logged(monkeypatch):
    monkeypatch.setenv("MAINSEQUENCE_ORGANIZATION_ENVIRONMENT_UID", "environment-probe")
    app = FastAPI()
    state = {"healthy": False}

    @app.get(PROBE_PATH)
    def probe():
        return PlainTextResponse(
            "ok" if state["healthy"] else "failed",
            status_code=200 if state["healthy"] else 503,
        )

    recorder = RecordingLogger()
    with patch(_GET_LOGGER, return_value=recorder):
        runtime = RequestLogMiddleware(
            app,
            component="fapi_runtime",
            runtime_kind="fastapi",
        )

    with TestClient(runtime) as client:
        assert client.get(PROBE_PATH).status_code == 503
        assert client.get(PROBE_PATH).status_code == 503
        state["healthy"] = True
        assert client.get(PROBE_PATH).status_code == 200
        assert client.get(PROBE_PATH).status_code == 200

    probe_events = [
        event for event in recorder.events if event["event"].startswith("runtime.probe.")
    ]
    assert [event["event"] for event in probe_events] == [
        "runtime.probe.failed",
        "runtime.probe.recovered",
    ]
    assert all(
        event["organization_environment_uid"] == "environment-probe" for event in probe_events
    )
    assert not any(event["event"].startswith("http.request.") for event in recorder.events)
