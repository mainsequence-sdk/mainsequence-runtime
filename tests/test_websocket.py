import asyncio
import unittest
from unittest.mock import patch

from _support import RecordingLogger, runtime_environment
from fastapi import FastAPI, WebSocket

from mainsequence_runtime import (
    FASTAPI_CORS_ALLOW_ORIGINS,
    FASTAPI_WEBSOCKET_AUTH_SUBPROTOCOL_PREFIX,
    FASTAPI_WEBSOCKET_MAX_MESSAGE_BYTES,
    FASTAPI_WEBSOCKET_PER_MESSAGE_DEFLATE,
    FASTAPI_WEBSOCKET_PING_INTERVAL_SECONDS,
    FASTAPI_WEBSOCKET_PING_TIMEOUT_SECONDS,
    WEBSOCKET_BRIDGE_SUBPROTOCOL,
    RuntimeSettings,
    RuntimeSettingsError,
    WebSocketPolicyMiddleware,
    load_runtime_settings,
)
from mainsequence_runtime.request_log import wrap_request_log

_GET_LOGGER = "mainsequence_runtime.request_log.get_logger"
USER_UID = "8f5d6b54-2f5e-4a8b-bb10-0b17f3f4c123"


def _scope(*, headers=(), subprotocols=(), http_denial=True):
    scope = {
        "type": "websocket",
        "asgi": {"version": "3.0", "spec_version": "2.5"},
        "http_version": "1.1",
        "scheme": "ws",
        "path": "/ws",
        "raw_path": b"/ws",
        "query_string": b"secret=not-logged",
        "headers": [
            (str(name).lower().encode("latin-1"), str(value).encode("latin-1"))
            for name, value in headers
        ],
        "client": ("127.0.0.1", 1234),
        "server": ("testserver", 80),
        "subprotocols": list(subprotocols),
        "state": {},
    }
    if http_denial:
        scope["extensions"] = {"websocket.http.response": {}}
    return scope


async def _unused_receive():
    return {"type": "websocket.connect"}


def _recording_send(messages):
    async def send(message):
        messages.append(message)

    return send


async def _discard_send(_message):
    return None


class RuntimeSettingsTests(unittest.TestCase):
    def test_policy_is_normalized_and_server_limits_are_plain_data(self):
        settings = load_runtime_settings(runtime_environment())

        self.assertEqual(
            settings.allowed_origins,
            (
                "https://example.com",
                "https://*.sites.example.org",
            ),
        )
        self.assertEqual(
            settings.server_limits(),
            {
                "ping_interval_seconds": 20.0,
                "ping_timeout_seconds": 20.0,
                "max_message_bytes": 16777216,
                "per_message_deflate": False,
            },
        )

    def test_policy_requires_every_projected_value(self):
        for name in (
            FASTAPI_WEBSOCKET_PING_INTERVAL_SECONDS,
            FASTAPI_WEBSOCKET_PING_TIMEOUT_SECONDS,
            FASTAPI_WEBSOCKET_MAX_MESSAGE_BYTES,
            FASTAPI_WEBSOCKET_PER_MESSAGE_DEFLATE,
            FASTAPI_WEBSOCKET_AUTH_SUBPROTOCOL_PREFIX,
            FASTAPI_CORS_ALLOW_ORIGINS,
        ):
            with self.subTest(name=name):
                environment = runtime_environment()
                del environment[name]
                with self.assertRaises(RuntimeSettingsError):
                    load_runtime_settings(environment)

    def test_rejects_unsupported_or_unbounded_policy(self):
        invalid_values = {
            FASTAPI_WEBSOCKET_PING_INTERVAL_SECONDS: "0",
            FASTAPI_WEBSOCKET_PING_TIMEOUT_SECONDS: "nan",
            FASTAPI_WEBSOCKET_MAX_MESSAGE_BYTES: "16777217",
            FASTAPI_WEBSOCKET_PER_MESSAGE_DEFLATE: "true",
            FASTAPI_WEBSOCKET_AUTH_SUBPROTOCOL_PREFIX: "another-prefix.",
            FASTAPI_CORS_ALLOW_ORIGINS: "*",
        }
        for name, value in invalid_values.items():
            with self.subTest(name=name):
                with self.assertRaises(RuntimeSettingsError):
                    load_runtime_settings(runtime_environment(**{name: value}))


class WebSocketPolicyMiddlewareTests(unittest.TestCase):
    @staticmethod
    def _settings():
        return RuntimeSettings(
            ping_interval_seconds=20,
            ping_timeout_seconds=20,
            max_message_bytes=16777216,
            per_message_deflate=False,
            allowed_origins=(
                "https://allowed.example.com",
                "https://*.sites.example.org",
            ),
        )

    def test_allows_exact_wildcard_and_non_browser_handshakes(self):
        entered = []

        async def app(scope, receive, send):
            entered.append(scope["path"])

        runtime = WebSocketPolicyMiddleware(app, settings=self._settings())
        for headers in (
            (),
            (("origin", "https://allowed.example.com"),),
            (("origin", "https://app.sites.example.org"),),
            (
                ("origin", "HTTPS://ALLOWED.EXAMPLE.COM/"),
                ("x-validated-cors-origin", "https://allowed.example.com"),
            ),
        ):
            with self.subTest(headers=headers):
                asyncio.run(runtime(_scope(headers=headers), _unused_receive, _discard_send))

        self.assertEqual(entered, ["/ws"] * 4)

    def test_rejects_origin_mismatch_and_reserved_platform_subprotocols(self):
        cases = (
            {
                "headers": (("origin", "https://rejected.example.com"),),
                "subprotocols": (),
            },
            {
                "headers": (
                    ("origin", "https://allowed.example.com"),
                    ("x-validated-cors-origin", "https://other.example.com"),
                ),
                "subprotocols": (),
            },
            {
                "headers": (),
                "subprotocols": ("chat", "mainsequence.ws-ticket.secret"),
            },
            {
                "headers": (),
                "subprotocols": ("chat", WEBSOCKET_BRIDGE_SUBPROTOCOL),
            },
        )

        async def app(scope, receive, send):  # pragma: no cover
            raise AssertionError("rejected WebSocket reached application")

        runtime = WebSocketPolicyMiddleware(app, settings=self._settings())
        for case in cases:
            with self.subTest(case=case):
                sent = []
                asyncio.run(
                    runtime(
                        _scope(**case),
                        _unused_receive,
                        _recording_send(sent),
                    )
                )
                self.assertEqual(sent[0]["status"], 403)


class WebSocketIntegrationTests(unittest.TestCase):
    def test_fastapi_route_echoes_text_and_binary_with_transport_policy(self):
        app = FastAPI()

        @app.websocket("/ws")
        async def echo(websocket: WebSocket):
            await websocket.accept(subprotocol="chat")
            text_payload = await websocket.receive_text()
            await websocket.send_text(text_payload)
            binary_payload = await websocket.receive_bytes()
            await websocket.send_bytes(binary_payload)
            await websocket.close(code=1000)

        settings = RuntimeSettings(
            ping_interval_seconds=20,
            ping_timeout_seconds=20,
            max_message_bytes=16777216,
            per_message_deflate=False,
            allowed_origins=("https://allowed.example.com",),
        )
        app.add_middleware(WebSocketPolicyMiddleware, settings=settings)
        runtime = wrap_request_log(app)
        inbound = [
            {"type": "websocket.connect"},
            {"type": "websocket.receive", "text": "hello"},
            {"type": "websocket.receive", "bytes": b"binary"},
        ]
        sent = []

        async def receive():
            return inbound.pop(0)

        asyncio.run(
            runtime(
                _scope(
                    headers=(
                        ("x-user-uid", USER_UID),
                        ("x-username", "jose"),
                        ("origin", "https://allowed.example.com"),
                    ),
                    subprotocols=("chat",),
                ),
                receive,
                _recording_send(sent),
            )
        )

        self.assertEqual(
            [message["type"] for message in sent],
            [
                "websocket.accept",
                "websocket.send",
                "websocket.send",
                "websocket.close",
            ],
        )
        self.assertEqual(sent[1]["text"], "hello")
        self.assertEqual(sent[2]["bytes"], b"binary")


class WebSocketObservabilityTests(unittest.TestCase):
    def test_terminal_record_counts_application_visible_payloads(self):
        recorder = RecordingLogger()
        inbound = [
            {"type": "websocket.connect"},
            {"type": "websocket.receive", "text": "€"},
            {"type": "websocket.receive", "bytes": b"\x00\x01"},
        ]
        sent = []

        async def receive():
            return inbound.pop(0)

        async def app(scope, receive, send):
            self.assertEqual((await receive())["type"], "websocket.connect")
            await send({"type": "websocket.accept", "subprotocol": "chat"})
            self.assertEqual((await receive())["text"], "€")
            self.assertEqual((await receive())["bytes"], b"\x00\x01")
            await send({"type": "websocket.send", "text": "hello"})
            await send({"type": "websocket.send", "bytes": b"abc"})
            await send({"type": "websocket.close", "code": 1000})

        with patch(
            _GET_LOGGER,
            return_value=recorder,
        ):
            runtime = wrap_request_log(app)
        scope = _scope(
            subprotocols=(
                "chat",
                "mainsequence.ws-ticket.never-log",
                WEBSOCKET_BRIDGE_SUBPROTOCOL,
            ),
        )
        asyncio.run(runtime(scope, receive, _recording_send(sent)))

        terminal = recorder.events[-1]
        self.assertEqual(terminal["outcome"], "success")
        self.assertTrue(terminal["accepted"])
        self.assertEqual(terminal["messages_received"], 2)
        self.assertEqual(terminal["payload_bytes_received"], 5)
        self.assertEqual(terminal["messages_sent"], 2)
        self.assertEqual(terminal["payload_bytes_sent"], 8)
        self.assertEqual(terminal["close_code"], 1000)
        self.assertEqual(terminal["requested_subprotocols"], ["chat"])
        self.assertEqual(terminal["selected_subprotocol"], "chat")
        self.assertNotIn("never-log", str(terminal))
        self.assertNotIn(WEBSOCKET_BRIDGE_SUBPROTOCOL, str(terminal))

    def test_bridge_marker_is_not_logged_as_selected_application_protocol(self):
        recorder = RecordingLogger()
        sent = []

        async def app(scope, receive, send):
            await send(
                {
                    "type": "websocket.accept",
                    "subprotocol": WEBSOCKET_BRIDGE_SUBPROTOCOL,
                }
            )
            await send({"type": "websocket.close", "code": 1000})

        with patch(
            _GET_LOGGER,
            return_value=recorder,
        ):
            runtime = wrap_request_log(app)
        asyncio.run(
            runtime(
                _scope(subprotocols=(WEBSOCKET_BRIDGE_SUBPROTOCOL,)),
                _unused_receive,
                _recording_send(sent),
            )
        )

        terminal = recorder.events[-1]
        self.assertEqual(terminal["requested_subprotocols"], [])
        self.assertIsNone(terminal["selected_subprotocol"])
        self.assertNotIn(WEBSOCKET_BRIDGE_SUBPROTOCOL, str(terminal))

    def test_disconnect_rejection_exception_and_cancellation_emit_once(self):
        recorder = RecordingLogger()

        async def disconnected(scope, receive, send):
            await send({"type": "websocket.accept"})
            self.assertEqual((await receive())["type"], "websocket.disconnect")

        async def rejected(scope, receive, send):
            await send({"type": "websocket.close", "code": 1008})

        async def failed(scope, receive, send):
            await send({"type": "websocket.accept"})
            raise ValueError("private failure detail")

        async def cancelled(scope, receive, send):
            raise asyncio.CancelledError

        async def receive_disconnect():
            return {"type": "websocket.disconnect", "code": 1006}

        async def exercise():
            for app in (disconnected, rejected, failed, cancelled):
                with patch(
                    _GET_LOGGER,
                    return_value=recorder,
                ):
                    runtime = wrap_request_log(app)
                try:
                    await runtime(_scope(), receive_disconnect, _discard_send)
                except (ValueError, asyncio.CancelledError):
                    pass

        asyncio.run(exercise())

        self.assertEqual(
            [event["outcome"] for event in recorder.events],
            ["disconnected", "rejected", "failed", "cancelled"],
        )
        self.assertEqual(len(recorder.events), 4)
        self.assertNotIn("private failure detail", str(recorder.events))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
