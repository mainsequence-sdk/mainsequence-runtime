# Changelog

## 0.1.1

## 0.1.0

First version. The platform's runtime layers for a Starlette or FastAPI
application, installed by one call that keeps them outside everything the
application adds:

- `install_runtime_layers(app, *, component="fapi_runtime", runtime_kind="fastapi", environment=None, request_log=True, cors=True, websocket_check=True)`.
- The deployment health answer on `GET /ms-health-deployment`, with the
  optional readiness check on `app.state.mainsequence_deployment_readiness_check`.
- The request log, the WebSocket connection log and the lifecycle log, with
  request ids, trace context, and secrets hidden whatever the application
  configures.
- CORS from `FASTAPI_CORS_ALLOW_ORIGINS`, with exact and one-label wildcard
  origins.
- The WebSocket check, from the same origin list and the reserved prefix in
  `FASTAPI_WEBSOCKET_AUTH_SUBPROTOCOL_PREFIX`.
- No setting is required, hosted or not. CORS is installed when the origin
  list is not empty; the WebSocket check when the list is not empty or the
  process is hosted. The server's own limits (WebSocket ping, largest message)
  are not read.
- `request_log`, `cors` and `websocket_check` (all `True` by default) leave out
  the matching layer; the health answer is always installed, and with `cors`
  and `websocket_check` both false the CORS and WebSocket settings are not read.
