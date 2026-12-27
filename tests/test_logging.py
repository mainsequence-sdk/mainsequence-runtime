from __future__ import annotations

import json
import logging
from collections.abc import Iterator

import pytest
import structlog
from fastapi import FastAPI
from fastapi.testclient import TestClient

from mainsequence_runtime import install_runtime_layers
from mainsequence_runtime._logging import canonical_event_fields, get_logger


@pytest.fixture
def application_owned_logging() -> Iterator[None]:
    """An application that sets its own structlog and root logging settings."""

    def drop_everything(_logger: object, _method: str, _event: object) -> None:
        raise structlog.DropEvent

    root = logging.getLogger()
    previous_handlers = list(root.handlers)
    previous_level = root.level
    structlog.configure(processors=[drop_everything])
    root.handlers.clear()
    root.addHandler(logging.StreamHandler())
    root.setLevel(logging.CRITICAL)
    try:
        yield
    finally:
        structlog.reset_defaults()
        root.handlers[:] = previous_handlers
        root.setLevel(previous_level)


def _lines(output: str) -> list[dict[str, object]]:
    return [json.loads(line) for line in output.splitlines() if line.startswith("{")]


def test_logger_redacts_sensitive_values_and_bearer_tokens() -> None:
    result = canonical_event_fields(
        None,
        "info",
        {
            "event": "example",
            "authorization": "Bearer abc.def",
            "nested": {"api_token": "secret-token"},
            "input_tokens": 11,
            "message": "failed with Bearer abc.def",
        },
    )

    assert result["authorization"] == "[REDACTED]"
    assert result["nested"]["api_token"] == "[REDACTED]"
    assert result["input_tokens"] == 11
    assert result["message"] == "failed with Bearer [REDACTED]"


def test_platform_events_drop_middleware_callsite_fields() -> None:
    result = canonical_event_fields(
        None,
        "info",
        {
            "event": "http.request.completed",
            "filename": "logging.py",
            "lineno": 370,
            "func_name": "send_with_context",
            "pathname": "/runtime/logging.py",
            "module": "logging",
            "source": "/runtime/logging.py:370",
        },
    )

    for field in ("filename", "lineno", "func_name", "pathname", "module", "source"):
        assert field not in result


def test_canonical_environment_is_reserved_and_has_no_legacy_alias(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MAINSEQUENCE_ORGANIZATION_ENVIRONMENT_UID", "environment-trusted")
    monkeypatch.setenv("MAINSEQUENCE_PROJECT_ENVIRONMENT_UID", "environment-legacy")

    result = canonical_event_fields(
        None,
        "info",
        {
            "event": "code_repository.domain.event",
            "organization_environment_uid": "environment-forged",
            "project_environment_uid": "environment-legacy",
        },
    )

    assert result["organization_environment_uid"] == "environment-trusted"
    assert "project_environment_uid" not in result


def test_logger_names_are_under_the_library_namespace() -> None:
    assert get_logger("fapi_runtime")._logger.name == "mainsequence_runtime.fapi_runtime"
    assert get_logger("mainsequence_runtime.agent")._logger.name == "mainsequence_runtime.agent"


def test_lines_keep_envelope_and_redaction_whatever_the_application_configures(
    application_owned_logging: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    app = FastAPI()
    install_runtime_layers(app, component="agent_runtime", runtime_kind="agent", environment={})

    @app.get("/items")
    def items() -> dict[str, bool]:
        return {"ok": True}

    with TestClient(app) as client:
        response = client.get(
            "/items?secret=not-logged",
            headers={"x-request-id": "request-envelope"},
        )

    assert response.status_code == 200
    lines = _lines(capsys.readouterr().out)
    events = [line["event"] for line in lines]
    assert events == [
        "runtime.started",
        "runtime.ready",
        "http.request.completed",
        "runtime.shutdown",
    ]
    terminal = lines[2]
    assert terminal["logger"] == "mainsequence_runtime.agent_runtime"
    assert terminal["component"] == "agent_runtime"
    assert terminal["runtime_kind"] == "agent"
    assert terminal["request_id"] == "request-envelope"
    assert terminal["severity"] == "INFO"
    assert terminal["level"] == "info"
    assert terminal["event_id"]
    assert terminal["timestamp"]
    assert terminal["route"] == "/items"
    assert "not-logged" not in json.dumps(lines)


def test_secrets_are_hidden_on_the_written_line(
    application_owned_logging: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    logger = get_logger("fapi_runtime")
    logger.warning(
        "runtime.example",
        authorization="Bearer abc.def",
        detail="failed with Bearer abc.def",
        session_token="never",
    )

    (line,) = _lines(capsys.readouterr().out)
    assert line["authorization"] == "[REDACTED]"
    assert line["session_token"] == "[REDACTED]"
    assert line["detail"] == "failed with Bearer [REDACTED]"
    assert line["severity"] == "WARNING"


def test_log_level_filters_lines(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("LOG_LEVEL", "WARNING")
    logger = get_logger("fapi_runtime")
    logger.info("runtime.hidden")
    logger.warning("runtime.shown")

    assert [line["event"] for line in _lines(capsys.readouterr().out)] == ["runtime.shown"]
