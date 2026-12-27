# Changelog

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
- The WebSocket check and the settings loader for the six `FASTAPI_*`
  variables, with the server limits returned as plain data.
- Outside a hosted process no setting is required: `FASTAPI_CORS_ALLOW_ORIGINS`
  alone installs CORS and the WebSocket check, the four server limits are read
  only when all four are set (only some is an error), and without them the
  installer returns `None`. With nothing set, CORS and the WebSocket check are
  skipped.
- `request_log`, `cors` and `websocket_check` (all `True` by default) leave out
  the matching layer; the health answer is always installed, and with `cors`
  and `websocket_check` both false the CORS and WebSocket settings are not read.
