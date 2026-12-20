# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. See the repository LICENSE.
# Experimental standalone component. Not a unified Hermes runtime.
#!/usr/bin/env python3
"""Offline tests for the streaming turn path (backend -> runner transport -> SSE).

No model, provider or external network is touched: the "runner" is a loopback
fake that writes OpenAI-style SSE frames (or a JSON fallback) with a barrier so
the tests prove the first delta is observable before the completion is finished.
"""
from __future__ import annotations

import http.client
import json
import tempfile
import threading
import time
import unittest
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from hermes_api import make_server
from hermes_backend import BackendRefused, HermesBackend, HermesRunnerTransport
from typed_memory import TypedMemory

TOKENS = {
    "alice": {"voice": "alice-voice-" + "0" * 32, "text": "alice-text-" + "0" * 32},
    "bob": {"voice": "bob-voice-" + "0" * 32, "text": "bob-text-" + "0" * 32},
}


class FakeRunner:
    """Loopback runner: SSE deltas gated on an event, then a finish frame."""

    def __init__(self, *, frames=None, ctype="text/event-stream", status=200, gate=None,
                 entered=None, json_body=None):
        self.requests = []
        runner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length) or b"{}")
                runner.requests.append({"path": self.path, "headers": dict(self.headers), "body": body})
                if entered is not None:
                    entered.set()
                if status != 200:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", "2")
                    self.end_headers()
                    self.wfile.write(b"{}")
                    return
                if ctype == "application/json":
                    raw = json.dumps(json_body).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.send_header("X-Hermes-Session-Id", "sess-json")
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("X-Hermes-Session-Id", "sess-sse")
                self.end_headers()
                self.wfile.write(b'data: {"choices":[{"index":0,"delta":{"role":"assistant"},"finish_reason":null}]}\n\n')
                self.wfile.flush()
                for frame in (frames or []):
                    if frame == "GATED":
                        if gate is not None:
                            gate.wait(5)
                        continue
                    self.wfile.write(frame.encode())
                    self.wfile.flush()
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
                self.close_connection = True

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


def delta(text):
    return "data: " + json.dumps({"choices": [{"index": 0, "delta": {"content": text},
                                                "finish_reason": None}]}) + "\n\n"


def finish(reason="stop"):
    return "data: " + json.dumps({"choices": [{"index": 0, "delta": {}, "finish_reason": reason}],
                                  "usage": {"prompt_tokens": 3, "completion_tokens": 2}}) + "\n\n"


class RunnerTransportTest(unittest.TestCase):
    def test_loopback_and_key_are_enforced(self):
        with self.assertRaises(ValueError):
            HermesRunnerTransport(base_url="http://example.com", api_key="k")
        with self.assertRaises(ValueError):
            HermesRunnerTransport(base_url="http://127.0.0.1:1", api_key="")
        t = HermesRunnerTransport(base_url="http://127.0.0.1:1/", api_key="k")
        with self.assertRaises(RuntimeError):
            t.url("../bob")

    def test_stream_emits_deltas_before_completion_and_forwards_headers(self):
        gate = threading.Event()
        frames = [delta("Hello. "), "GATED", delta("World."), finish("stop")]
        with FakeRunner(frames=frames, gate=gate) as runner:
            transport = HermesRunnerTransport(base_url=f"http://127.0.0.1:{runner.server.server_port}",
                                              api_key="runner-key")
            events = transport.stream("alice", {"model": "loro-voice",
                                                  "messages": [{"role": "user", "content": "hi"}]},
                                      {"Idempotency-Key": "a" * 32, "X-Hermes-Session-Key": "k" * 32,
                                       "X-Hermes-Session-Id": "s" * 32})
            first = next(events)
            self.assertEqual(first, {"type": "delta", "text": "Hello. "})  # gate still shut
            self.assertFalse(gate.is_set())
            gate.set()
            rest = list(events)
            self.assertEqual(rest[0], {"type": "delta", "text": "World."})
            self.assertEqual(rest[-1]["type"], "done")
            self.assertEqual(rest[-1]["finish"], "stop")
            self.assertEqual(rest[-1]["session"], "sess-sse")
            self.assertEqual(rest[-1]["usage"]["prompt_tokens"], 3)
            sent = runner.requests[0]
            self.assertEqual(sent["path"], "/p/alice/v1/chat/completions")
            self.assertEqual(sent["body"]["model"], "hermes-agent")
            self.assertIs(sent["body"]["stream"], True)
            self.assertEqual(sent["headers"].get("Idempotency-Key"), "a" * 32)
            self.assertEqual(sent["headers"].get("X-Hermes-Session-Id"), "s" * 32)

    def test_non_stream_send_and_json_fallback(self):
        body = {"choices": [{"message": {"role": "assistant", "content": "One shot."},
                             "finish_reason": "stop"}]}
        with FakeRunner(ctype="application/json", json_body=body) as runner:
            transport = HermesRunnerTransport(base_url=f"http://127.0.0.1:{runner.server.server_port}",
                                              api_key="runner-key")
            response, session = transport.send("alice", {"model": "loro-text", "messages": []},
                                               {"X-Hermes-Session-Id": "s" * 32})
            self.assertEqual(response["choices"][0]["message"]["content"], "One shot.")
            self.assertEqual(session, "sess-json")
            events = list(transport.stream("alice", {"model": "loro-text", "messages": []},
                                           {"X-Hermes-Session-Id": "s" * 32}))
            self.assertEqual(events[0], {"type": "delta", "text": "One shot."})
            self.assertEqual(events[-1]["finish"], "stop")

    def test_runner_error_status_has_no_body_text(self):
        with FakeRunner(status=403) as runner:
            transport = HermesRunnerTransport(base_url=f"http://127.0.0.1:{runner.server.server_port}",
                                              api_key="runner-key")
            with self.assertRaises(RuntimeError) as cm:
                transport.send("alice", {"model": "loro-text", "messages": []}, {})
            self.assertEqual(str(cm.exception), "runner_http_403")


class BackendStreamTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.stores = {}
        for name in ("alice", "bob"):
            home = Path(self.tmp.name).resolve() / name
            home.mkdir(mode=0o700)
            self.stores[name] = TypedMemory(home, uuid.uuid4().hex)

    def backend(self, send=None, send_stream=None):
        def default_send(profile, wire, headers):
            return ({"choices": [{"message": {"role": "assistant", "content": "synthetic answer"},
                                  "finish_reason": "stop"}]}, "effective-session")
        return HermesBackend(self.stores, send=send or default_send, send_stream=send_stream,
                             cloud_consent={"alice": True, "bob": True})

    @staticmethod
    def payload(**kwargs):
        return {"messages": [{"role": "user", "content": "synthetic text"}],
                "privacy_flag": "standard", **kwargs}

    def test_turn_stream_yields_deltas_then_result_and_records_idempotency(self):
        closed = {"count": 0}

        def send_stream(profile, wire, headers):
            self.assertIs(wire["stream"], True)
            try:
                yield {"type": "delta", "text": "Hello. "}
                yield {"type": "delta", "text": "World."}
                yield {"type": "done", "finish": "stop", "session": "eff", "usage": {"total_tokens": 5}}
            finally:
                closed["count"] += 1

        backend = self.backend(send_stream=send_stream)
        key = uuid.uuid4().hex
        events = list(backend.turn_stream("alice", "voice", self.payload(stream=True), key))
        self.assertEqual([e for e in events if e[0] == "delta"],
                         [("delta", "Hello. "), ("delta", "World.")])
        self.assertEqual(events[-1][0], "result")
        result = events[-1][1]
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["completion"]["choices"][0]["message"]["content"], "Hello. World.")
        self.assertEqual(result["completion"]["usage"], {"total_tokens": 5})
        self.assertEqual(closed["count"], 1)
        # Same idempotency key: replay from the durable row, no second transport call.
        replay = list(backend.turn_stream("alice", "voice", self.payload(stream=True), key))
        self.assertEqual(replay[0], ("delta", "Hello. World."))
        self.assertEqual(replay[-1][1], result)
        self.assertEqual(closed["count"], 1)
        # Whole-turn accessor returns the same envelope.
        self.assertEqual(backend.turn("alice", "voice", self.payload(stream=True), key), result)

    def test_turn_without_send_stream_keeps_one_shot_behaviour(self):
        calls = []

        def send(profile, wire, headers):
            calls.append((profile, wire, headers))
            return ({"choices": [{"message": {"role": "assistant", "content": "synthetic answer"},
                                  "finish_reason": "stop"}]}, "effective-session")

        backend = self.backend(send=send)
        result = backend.turn("alice", "text", self.payload(), uuid.uuid4().hex)
        self.assertEqual(result["completion"]["choices"][0]["message"]["content"], "synthetic answer")
        self.assertEqual(calls[0][1]["stream"], False)

    def test_non_stop_or_missing_finish_is_refused(self):
        from types import GeneratorType  # noqa: F401

        for terminal in ({"type": "done", "finish": "length"}, None):
            def send_stream(profile, wire, headers, terminal=terminal):
                yield {"type": "delta", "text": "Hola."}
                if terminal is not None:
                    yield terminal

            backend = self.backend(send_stream=send_stream)
            with self.subTest(terminal=terminal):
                with self.assertRaises(BackendRefused) as cm:
                    list(backend.turn_stream("alice", "voice", self.payload(stream=True),
                                             uuid.uuid4().hex))
                self.assertEqual(cm.exception.code, "backend_incomplete")

    def test_closing_the_stream_early_releases_lease_and_closes_transport(self):
        closed = {"count": 0}

        def send_stream(profile, wire, headers):
            try:
                yield {"type": "delta", "text": "Hola."}
                yield {"type": "done", "finish": "stop"}
            finally:
                closed["count"] += 1

        backend = self.backend(send_stream=send_stream)
        events = backend.turn_stream("alice", "voice", self.payload(stream=True), uuid.uuid4().hex)
        self.assertEqual(next(events), ("delta", "Hola."))
        events.close()
        self.assertEqual(closed["count"], 1)
        self.assertFalse(self.stores["alice"].has_active_turn())
        self.assertFalse(self.stores["alice"].active_turn() if hasattr(self.stores["alice"], "active_turn") else False)


class ApiStreamTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.stores = {}
        for name in ("alice", "bob"):
            home = Path(self.tmp.name).resolve() / name
            home.mkdir(mode=0o700)
            self.stores[name] = TypedMemory(home, uuid.uuid4().hex)
        self.gate = threading.Event()
        self.entered = threading.Event()

        def send_stream(profile, wire, headers):
            yield {"type": "delta", "text": "Hello. "}
            self.entered.set()
            self.gate.wait(5)
            yield {"type": "delta", "text": "World."}
            yield {"type": "done", "finish": "stop", "session": "eff"}

        self.backend = HermesBackend(self.stores, send=self._unexpected, send_stream=send_stream,
                                     cloud_consent={"alice": True, "bob": True})
        self.server = make_server(self.backend, TOKENS, port=0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop)

    def _stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def _unexpected(self, *args):
        raise AssertionError("non-stream send must not be used for a stream request")

    def _frames(self, raw):
        out = []
        for line in raw.decode().splitlines():
            if line.startswith("data:"):
                data = line[5:].strip()
                out.append("[DONE]" if data == "[DONE]" else json.loads(data))
        return out

    def test_sse_delta_arrives_before_completion_and_ends_with_stop(self):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        connection.request("POST", "/p/alice/v1/chat/completions",
                           json.dumps({**ApiStreamTest.payload(), "stream": True}).encode(),
                           {"Authorization": "Bearer " + TOKENS["alice"]["voice"],
                            "Content-Type": "application/json", "Idempotency-Key": uuid.uuid4().hex})
        response = connection.getresponse()
        self.assertEqual(response.status, 200)
        self.assertEqual(response.getheader("Content-Type"), "text/event-stream")
        first = response.readline()
        self.assertIn(b"data:", first)
        self.assertTrue(self.entered.wait(2), "transport must have started before the gate opens")
        self.assertFalse(self.gate.is_set())
        self.assertIn(b"Hello. ", first)          # first delta visible while completion is blocked
        self.gate.set()
        raw = first + response.read()
        connection.close()
        frames = self._frames(raw)
        texts = [f["choices"][0]["delta"].get("content") for f in frames
                 if "choices" in f and "delta" in f["choices"][0] and f["choices"][0]["delta"].get("content")]
        self.assertEqual(texts, ["Hello. ", "World."])
        self.assertEqual(frames[-1], "[DONE]")
        finish = [f for f in frames if "choices" in f and f["choices"][0].get("finish_reason")]
        self.assertEqual(finish[-1]["choices"][0]["finish_reason"], "stop")
        meta = [f["loro"] for f in frames if "loro" in f]
        self.assertEqual(len(meta), 1)
        self.assertIn("conversation_id", meta[0])

    def test_stream_request_is_refused_before_any_bytes(self):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        connection.request("POST", "/p/bob/v1/chat/completions",
                           json.dumps({**ApiStreamTest.payload(), "stream": True}).encode(),
                           {"Authorization": "Bearer " + TOKENS["alice"]["voice"],
                            "Content-Type": "application/json", "Idempotency-Key": uuid.uuid4().hex})
        response = connection.getresponse()
        raw = response.read()
        connection.close()
        self.assertEqual(response.status, 401)
        self.assertEqual(json.loads(raw)["error"]["code"], "unauthorized_route")

    @staticmethod
    def payload():
        return {"messages": [{"role": "user", "content": "synthetic turn"}], "privacy_flag": "standard"}


if __name__ == "__main__":
    unittest.main()
