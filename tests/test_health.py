from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from fastapi import FastAPI, Request, Response
from fastapi.testclient import TestClient

from mainsequence_runtime import (
    DEPLOYMENT_HEALTH_PATH,
    READINESS_CHECK_STATE_ATTRIBUTE,
    RUNTIME_HEALTH_ABI_VERSION,
    DeploymentHealthRouteCollisionError,
    install_runtime_layers,
)
from mainsequence_runtime import health as health_module


def _installed(app: FastAPI) -> FastAPI:
    install_runtime_layers(app, environment={})
    return app


def test_health_is_not_ready_before_lifespan_and_ready_after_startup() -> None:
    app = _installed(FastAPI())

    assert TestClient(app).get(DEPLOYMENT_HEALTH_PATH).status_code == 503

    app = _installed(FastAPI())
    with TestClient(app) as client:
        response = client.get(DEPLOYMENT_HEALTH_PATH)

    assert response.status_code == 200
    assert response.json() == {"status": "ready"}
    assert response.headers["cache-control"] == "no-store"
    assert app.state.mainsequence_runtime_health_abi_version == RUNTIME_HEALTH_ABI_VERSION


def test_health_is_not_ready_after_shutdown() -> None:
    app = _installed(FastAPI())
    client = TestClient(app)
    with client:
        assert client.get(DEPLOYMENT_HEALTH_PATH).status_code == 200

    assert client.get(DEPLOYMENT_HEALTH_PATH).status_code == 503


def test_health_uses_async_readiness_check_and_redacts_failure() -> None:
    app = FastAPI()
    readiness = {"ready": False, "raises": False}

    async def check() -> bool:
        if readiness["raises"]:
            raise RuntimeError("secret provider detail")
        return readiness["ready"]

    setattr(app.state, READINESS_CHECK_STATE_ATTRIBUTE, check)
    _installed(app)

    with TestClient(app) as client:
        pending = client.get(DEPLOYMENT_HEALTH_PATH)
        readiness["ready"] = True
        ready = client.get(DEPLOYMENT_HEALTH_PATH)
        readiness["raises"] = True
        failed = client.get(DEPLOYMENT_HEALTH_PATH)

    assert pending.status_code == 503
    assert pending.json() == {"status": "not_ready"}
    assert ready.status_code == 200
    assert ready.json() == {"status": "ready"}
    assert failed.status_code == 503
    assert failed.json() == {"status": "not_ready"}
    assert "secret" not in failed.text


def test_health_uses_a_synchronous_readiness_check_set_after_install() -> None:
    app = _installed(FastAPI())
    setattr(app.state, READINESS_CHECK_STATE_ATTRIBUTE, lambda: False)

    with TestClient(app) as client:
        assert client.get(DEPLOYMENT_HEALTH_PATH).status_code == 503
        setattr(app.state, READINESS_CHECK_STATE_ATTRIBUTE, lambda: True)
        assert client.get(DEPLOYMENT_HEALTH_PATH).status_code == 200
        # Only ``True`` is ready; a truthy value is not.
        setattr(app.state, READINESS_CHECK_STATE_ATTRIBUTE, lambda: "yes")
        assert client.get(DEPLOYMENT_HEALTH_PATH).status_code == 503


def test_readiness_check_that_takes_too_long_is_not_ready(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(health_module, "READINESS_CHECK_TIMEOUT_SECONDS", 0.01)
    app = FastAPI()

    async def slow() -> bool:
        await asyncio.sleep(1)
        return True

    setattr(app.state, READINESS_CHECK_STATE_ATTRIBUTE, slow)
    _installed(app)

    with TestClient(app) as client:
        response = client.get(DEPLOYMENT_HEALTH_PATH)

    assert response.status_code == 503
    assert response.json() == {"status": "not_ready"}


def test_reserved_path_is_outside_project_middleware_and_other_methods_are_rejected() -> None:
    app = _installed(FastAPI())
    observed_paths: list[str] = []

    @app.middleware("http")
    async def observe(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        observed_paths.append(request.url.path)
        return await call_next(request)

    @app.get("/business")
    async def business() -> dict[str, bool]:
        return {"ok": True}

    with TestClient(app) as client:
        health = client.get(DEPLOYMENT_HEALTH_PATH)
        rejected = client.post(DEPLOYMENT_HEALTH_PATH)
        business_response = client.get("/business")

    assert health.status_code == 200
    assert rejected.status_code == 405
    assert rejected.headers["allow"] == "GET"
    assert business_response.json() == {"ok": True}
    assert observed_paths == ["/business"]


def test_explicit_reserved_route_and_nested_mount_collisions_fail() -> None:
    direct = FastAPI()

    @direct.get(DEPLOYMENT_HEALTH_PATH)
    async def direct_collision() -> dict[str, bool]:
        return {"ok": True}

    with pytest.raises(DeploymentHealthRouteCollisionError, match=DEPLOYMENT_HEALTH_PATH):
        _installed(direct)

    nested = FastAPI()

    @nested.get(DEPLOYMENT_HEALTH_PATH)
    async def nested_collision() -> dict[str, bool]:
        return {"ok": True}

    mounted = FastAPI()
    mounted.mount("/", nested)
    with pytest.raises(DeploymentHealthRouteCollisionError, match=DEPLOYMENT_HEALTH_PATH):
        _installed(mounted)


def test_reserved_route_added_after_install_fails_when_the_stack_is_built() -> None:
    app = _installed(FastAPI())

    @app.get(DEPLOYMENT_HEALTH_PATH)
    async def late_collision() -> dict[str, bool]:
        return {"ok": True}

    with pytest.raises(DeploymentHealthRouteCollisionError, match=DEPLOYMENT_HEALTH_PATH):
        app.build_middleware_stack()


def test_catch_all_route_cannot_intercept_platform_health() -> None:
    app = _installed(FastAPI())

    @app.get("/{path:path}")
    async def catch_all(path: str) -> dict[str, str]:
        return {"path": path}

    with TestClient(app) as client:
        health = client.get(DEPLOYMENT_HEALTH_PATH)
        project = client.get("/project-route")

    assert health.status_code == 200
    assert health.json() == {"status": "ready"}
    assert project.json() == {"path": "project-route"}


def test_failed_startup_keeps_the_deployment_unready() -> None:
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> Any:
        raise RuntimeError("startup failed")
        yield

    app = _installed(FastAPI(lifespan=lifespan))
    client = TestClient(app)
    with pytest.raises(RuntimeError, match="startup failed"), client:
        pass

    assert client.get(DEPLOYMENT_HEALTH_PATH).status_code == 503
