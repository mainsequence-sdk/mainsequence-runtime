# ADR 0001: One runtime library under both SDKs

- Status: accepted
- Date: 2026-12-27

## Context

Code that runs inside a platform container has to follow the same rules
whichever SDK it uses. It must answer the platform's health probe. It must
write one request log line per request, in the platform's format, without
secrets. It must apply the CORS policy and the WebSocket origin check that the
platform backend gives it.

Until now these rules were written three times. A private program wrapped
each FastAPI application from the outside before serving it. The
`mainsequence` SDK and the `ms-tau-sdk` SDK each carried their own copies of
parts of the same rules, such as the readiness check and the list of
variables that mark a process as hosted. The copies drifted: names, limits
and behaviour no longer matched exactly.

The wrapping program is being removed. Its rules need a home that both SDKs
can share.

## Decision

There is one library, `mainsequence-runtime`, and both SDKs depend on it.

It is a library only. It has no process of its own, no command-line entry
point, and nothing that reports its version to a server. An SDK calls it while
the application is being built.

Version 0.1 takes over four layers from the wrapping program, with the same
behaviour:

1. The deployment health answer on `GET /ms-health-deployment`.
2. The request log, the WebSocket connection log and the lifecycle log.
3. The origin rules and the CORS layer.
4. The WebSocket check and the loader of its settings.

The wrapping program's second probe path, `/__mainsequence/healthz`, is not
carried over. It is deleted.

Later versions will take over more of the shared rules:

- sign-in of the workload to the platform;
- the check of the signed caller on each request;
- one JSON log line format for everything the SDKs write.

They are not in this version.

## The outermost-layer rule

The layers must be the outermost ones around the application. Otherwise a
middleware the application adds could block the health probe, an error
produced by such a middleware would carry no CORS header, and the request log
would not see the whole request.

The wrapping program got this for free: it wrapped the finished application.
The library is called earlier, right after `app = FastAPI()`. Starlette puts
every middleware added later outside the ones added earlier. A plain
`add_middleware` call would therefore end up inside what the application adds
afterwards.

The guarantee comes from one installer, `install_runtime_layers`:

- It replaces the application's `build_middleware_stack`. Starlette calls it
  once, on the first request or at lifespan startup, when the application is
  complete.
- The replacement builds the stack the application declared, then wraps the
  result in the runtime layers. They end up outside every application
  middleware, Starlette's own error and exception layers included.
- The health layer observes the lifespan from that outer position. It is ready
  only after startup completed, and no longer ready after a failed startup or
  after shutdown.
- The check that the application does not declare the health path runs at
  install and again when the stack is built, because routes are added after
  the install.
- The installer refuses an application whose stack is already built, because
  it could no longer be wrapped. It refuses a second call on the same
  application.

The order, outermost first, is the wrapping program's: the health answer, the
request log and lifecycle log, CORS, the WebSocket check, the application.

The health answer is always installed. An SDK that builds its own request
log, CORS handling or WebSocket check can leave out the matching layer with
`request_log=False`, `cors=False` or `websocket_check=False`; the remaining
layers keep their order and stay outermost. With both `cors` and
`websocket_check` false, the CORS and WebSocket settings are not read, so
installing the health answer alone never fails because of them.

Starlette builds the middleware stack lazily since version 0.24. The library
requires at least that version.

## Settings it reads

The platform backend sets six variables on every hosted application:
`FASTAPI_CORS_ALLOW_ORIGINS`, `FASTAPI_WEBSOCKET_PING_INTERVAL_SECONDS`,
`FASTAPI_WEBSOCKET_PING_TIMEOUT_SECONDS`, `FASTAPI_WEBSOCKET_MAX_MESSAGE_BYTES`,
`FASTAPI_WEBSOCKET_PER_MESSAGE_DEFLATE` and
`FASTAPI_WEBSOCKET_AUTH_SUBPROTOCOL_PREFIX`. Their names and their checks are
unchanged.

A process is hosted when any of `APP_NAME`, `FASTAPI_PUBLIC_BASE_URL`,
`MAINSEQUENCE_CALLER_ASSERTION_ISSUER` or
`MAINSEQUENCE_CALLER_ASSERTION_JWKS_URL` is set. This is the list both SDKs
already use.

- When hosted, a missing or invalid setting fails at install, as the wrapping
  program failed at start.
- When not hosted and none of the six is set, the installer skips the CORS
  layer and the WebSocket check. A developer can then run the application on
  their own machine without platform settings.

When not hosted, no setting is required and each layer uses what is set.
`FASTAPI_CORS_ALLOW_ORIGINS` alone is enough for CORS and the WebSocket check,
so a local browser client works without the other five. The reserved prefix
defaults to the canonical value. The four server limits are read only when all
four are set; only some of them set is refused as a likely typo. Without them
the installer returns `None`, meaning there are no limits to give the server.

The server limits (ping interval and timeout, maximum message size, message
compression) are returned as plain data. The SDK gives them to its server. The
library does not depend on any server.

The log lines read the deployment identifiers the platform sets, such as
`MAINSEQUENCE_ORGANIZATION_ENVIRONMENT_UID`, and `LOG_LEVEL` and `LOG_FORMAT`.

## Logging

The library's loggers name their own processors and render their own lines.
They never read the global `structlog.configure` settings, and the lines do
not pass through the application's root logging handlers. The envelope and the
hiding of secrets therefore hold whatever the application configures. In the
wrapping program this was true only for part of its lines.

The lines go to standard output under the `mainsequence_runtime` logger
namespace. The field names are unchanged. `component` and `runtime_kind`
default to the values written for a FastAPI application, `fapi_runtime` and
`fastapi`, and are parameters so the Agent SDK can pass its own.

## Release order

1. Release this library.
2. Each SDK raises its minimum version of this library, calls the installer,
   and removes its own copies of these rules.
3. The wrapping program is removed once applications run on SDK releases that
   install the layers themselves.

## Out of scope

- Sign-in, the check of the signed caller, and the shared log line format.
  They come in later versions.
- Serving the application. Choosing and starting the server stays with the
  SDK.
- Importing the application from a module path, and any check of what the
  application declares about itself beyond the reserved health path.
- The second probe path, `/__mainsequence/healthz`.
