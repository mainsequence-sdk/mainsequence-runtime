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
) -> RuntimeSettings | None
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
`websocket_check` false, the six settings below are not read at all, hosted or
not, and the call returns `None`. The health layer still writes its readiness
warnings when the request log is left out.

The return value holds the settings that were read, or `None` when there are
no server limits to give the server: always outside a hosted process when the
four limits are not set, even if CORS and the WebSocket check are installed
from the origin list (see below). A hosted process always gets the settings.
`settings.server_limits()` returns, as plain data, the values the server
itself must enforce:

```python
{
    "ping_interval_seconds": 20.0,
    "ping_timeout_seconds": 20.0,
    "max_message_bytes": 16777216,
    "per_message_deflate": False,
}
```

With Uvicorn these are `ws_ping_interval`, `ws_ping_timeout`, `ws_max_size`
and `ws_per_message_deflate`. The library does not depend on any server.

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

The platform backend sets these on every hosted application:

| Variable | Meaning |
| --- | --- |
| `FASTAPI_CORS_ALLOW_ORIGINS` | Comma-separated allowed origins. Empty means none. A wildcard must be the whole leftmost label, as in `https://*.example.com`, and matches exactly one label. |
| `FASTAPI_WEBSOCKET_PING_INTERVAL_SECONDS` | Greater than 0, at most 300. |
| `FASTAPI_WEBSOCKET_PING_TIMEOUT_SECONDS` | Greater than 0, at most 300. |
| `FASTAPI_WEBSOCKET_MAX_MESSAGE_BYTES` | From 1 to 16777216. |
| `FASTAPI_WEBSOCKET_PER_MESSAGE_DEFLATE` | `false`. `true` is not supported. |
| `FASTAPI_WEBSOCKET_AUTH_SUBPROTOCOL_PREFIX` | `mainsequence.ws-ticket.` |

A process is hosted when any of `APP_NAME`, `FASTAPI_PUBLIC_BASE_URL`,
`MAINSEQUENCE_CALLER_ASSERTION_ISSUER` or
`MAINSEQUENCE_CALLER_ASSERTION_JWKS_URL` is set. Both SDKs use the same list.

- Hosted: all six settings are required. A missing or invalid one raises
  `RuntimeSettingsError` at install.
- Not hosted: none is required, and each one that is set is checked as if
  hosted.
  - `FASTAPI_CORS_ALLOW_ORIGINS` set and not empty: the CORS layer and the
    WebSocket check are installed from that list alone. The reserved prefix
    comes from `FASTAPI_WEBSOCKET_AUTH_SUBPROTOCOL_PREFIX` when set, otherwise
    the canonical value. Unset or empty: both are skipped.
  - The four server limits (ping interval, ping timeout, largest message,
    per-message deflate): all four set, they are returned; none set, the call
    returns `None`; only some set raises `RuntimeSettingsError`.
  - With nothing set, only the health answer and the request log are
    installed. This is the usual case on a developer's machine.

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
