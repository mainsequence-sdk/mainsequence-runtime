# mainsequence-runtime

The Main Sequence platform's rules for code that runs inside a container,
written once.

The two Main Sequence SDKs, `mainsequence` and `ms-tau-sdk`, depend on this
library. An application normally gets it through one of them and never calls
it directly.

It is a library and nothing more. It has no process of its own, no command,
and it reports nothing to any server.

## What it does

Version 0.1 puts four layers around a Starlette application (FastAPI
included). Outermost first:

1. **Deployment health answer.** `GET /ms-health-deployment` answers `200`
   with `{"status":"ready"}` once the application's lifespan startup has
   completed, and `503` with `{"status":"not_ready"}` before that, after a
   failed startup, after shutdown, or when the optional readiness check says
   no. Other methods get `405` with `Allow: GET`. Every answer carries
   `Cache-Control: no-store`. An application that declares this path itself
   is refused.
2. **Request log.** One terminal line per HTTP request
   (`http.request.completed`, `http.request.cancelled` or
   `http.request.failed`), one per WebSocket connection
   (`websocket.connection.completed`), and one per lifecycle step
   (`runtime.started`, `runtime.ready`, `runtime.startup.failed`,
   `runtime.shutdown`, `runtime.shutdown.failed`). The request id comes from
   `X-Request-ID` (or is created) and is returned on the response; the trace
   comes from `traceparent`. Both are bound into structlog context variables,
   so the application's own lines carry them.
3. **CORS**, from the allowed origins the platform gives the process.
4. **WebSocket check.** A handshake is refused when it carries a
   platform-reserved subprotocol or an `Origin` the allowed origins do not
   match.

The layers stay outside everything the application adds, whenever it adds
it. A host check, an authentication middleware or an error handler added
later cannot block the health answer, cannot hide a request from the log,
and cannot produce a response without CORS headers.

The log lines keep their fields and hide secrets (`authorization`, `cookie`,
`*_token`, `Bearer ...` values and the like) whatever the application
configures: the library's loggers do not use the global `structlog.configure`
settings. They are written as JSON to standard output under the
`mainsequence_runtime` logger namespace. `LOG_LEVEL` sets the level (default
`INFO`); `LOG_FORMAT=console` gives a readable format for local work.

## Use

```python
from fastapi import FastAPI
from mainsequence_runtime import install_runtime_layers

app = FastAPI()
settings = install_runtime_layers(app)  # right after creating the application
```

```python
install_runtime_layers(
    app,
    *,
    component: str = "fapi_runtime",
    runtime_kind: str = "fastapi",
    environment: Mapping[str, str] | None = None,  # defaults to os.environ
    request_log: bool = True,
    cors: bool = True,
    websocket_check: bool = True,
) -> None
```

Call it once, before the application serves a request or starts its
lifespan. It raises `RuntimeLayersInstallError` when the middleware stack is
already built or the layers are already installed.

`component` and `runtime_kind` are written on every log line. The defaults are
the values for a FastAPI application; an SDK passes its own.

The health answer is always installed, outside everything the application
adds. An SDK that provides its own request log, CORS handling or WebSocket
check leaves out the matching layer: `request_log=False` leaves out the
lifecycle, HTTP and WebSocket log; `cors=False` leaves out CORS;
`websocket_check=False` leaves out the WebSocket check. With both `cors` and
`websocket_check` false, the two settings below are not read at all. The
health layer still writes its readiness warnings when the request log is left
out.

The library does not depend on any server and reads none of its limits. The
WebSocket ping times and the largest message are settings of the server that
runs the application; with Uvicorn the platform sets them as `UVICORN_*`
variables.

### Readiness check

An SDK may publish a readiness check on the application:

```python
app.state.mainsequence_deployment_readiness_check = check
```

`check` takes no arguments, may be synchronous or asynchronous, and must
return `True` within 3 seconds for the deployment to be ready. Any other
value, a timeout or an exception means not ready. Exception text is never
returned or logged.

## Settings it reads

Two variables. The platform backend sets them on every hosted application;
neither is required.

| Variable | Meaning |
| --- | --- |
| `FASTAPI_CORS_ALLOW_ORIGINS` | Comma-separated allowed origins. Unset or empty means none. A wildcard must be the whole leftmost label, as in `https://*.example.com`, and matches exactly one label. |
| `FASTAPI_WEBSOCKET_AUTH_SUBPROTOCOL_PREFIX` | `mainsequence.ws-ticket.` Unset means that value. |

A value that is set and invalid raises `RuntimeSettingsError` at install.

A process is hosted when any of `APP_NAME`, `FASTAPI_PUBLIC_BASE_URL`,
`MAINSEQUENCE_CALLER_ASSERTION_ISSUER` or
`MAINSEQUENCE_CALLER_ASSERTION_JWKS_URL` is set. Both SDKs use the same list.

- CORS is installed when the origin list is not empty.
- The WebSocket check is installed when the origin list is not empty, or when
  the process is hosted. A hosted application without an origin list therefore
  refuses every WebSocket that a browser opens.
- With nothing set and not hosted, only the health answer and the request log
  are installed. This is the usual case on a developer's machine, and in a
  test that builds the application.

The log lines also carry deployment identifiers when the platform sets them,
such as `MAINSEQUENCE_ORGANIZATION_ENVIRONMENT_UID`.

## Development

```bash
uv sync --all-groups
uv run pytest
uv run ruff check
uv run ruff format --check
uv run mypy
```

The decision record is
[docs/adr/0001-one-runtime-library-under-both-sdks.md](docs/adr/0001-one-runtime-library-under-both-sdks.md).

## Releases

`pyproject.toml` is the only source of the version. On `development` it
declares the release being worked toward, `X.Y.Z`.

- Every push to `development` publishes `X.Y.Z.devN` to PyPI, where `N` is the
  workflow's run number (`publish-dev-to-pypi.yml`). pip and uv ignore these
  unless one is pinned or `--pre` is passed.
- A merge to `main` publishes `X.Y.Z`, then tags the merge `vX.Y.Z` and creates
  its GitHub release (`publish-to-pypi.yml`).
- After a release, `development` must declare the next version; a declared
  version that is already on PyPI stops its build. The release workflow does
  this itself: once `X.Y.Z` is published and tagged, it merges the release into
  `development`, raises the patch number in `pyproject.toml` and `uv.lock`,
  opens an empty `X.Y.(Z+1)` heading in `CHANGELOG.md`, and pushes the commit
  (`scripts/next_release_version.py`). It does nothing when `development`
  already declares a later version. That push starts no development build;
  the next push does.

Both publish through PyPI trusted publishing; no token is stored.

## Licence

MIT. See [LICENSE](LICENSE).
