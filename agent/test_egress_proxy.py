# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. See the repository LICENSE.
# Experimental standalone component. Not a unified Hermes runtime.
"""Offline egress policy contracts; metadata and model transports are spies."""
import copy
import http.client
import io
import json
import threading
import unittest
from http.client import HTTPMessage
from unittest.mock import Mock
from urllib.error import HTTPError
from urllib.request import Request

import egress_proxy as proxy


VOICE = "google/gemma-4-31b-it"
TEXT = "thinkingmachines/inkling-2-small"


def metadata_for(model, retention: object = False, status=0):
    return (
        {"data": {"id": model, "endpoints": [{"tag": "example/fp8", "status": status}]}},
        {"data": [{"model_id": model, "tag": "example/fp8", "safety_retention": retention}]},
    )


class EgressPolicyTests(unittest.TestCase):
    def test_approved_request_pins_exact_endpoint_and_strict_flags(self):
        metadata = Mock(return_value=metadata_for(VOICE))
        response = object()
        forward = Mock(return_value=response)
        core = proxy.EgressProxy(metadata, forward)
        payload = {"model": VOICE, "messages": [{"role": "user", "content": "Synthetic"}], "stream": True}
        self.assertIs(core.open("voice", payload), response)
        metadata.assert_called_once_with(VOICE)
        forwarded = forward.call_args.args[0]
        self.assertEqual(forwarded["model"], VOICE)
        self.assertEqual(forwarded["provider"], {
            "only": ["example/fp8"], "allow_fallbacks": False, "zdr": True,
            "data_collection": "deny", "require_parameters": True,
        })
        self.assertEqual(forwarded["messages"], payload["messages"])
        self.assertTrue(forwarded["stream"])
        self.assertNotIn("provider", payload)

    def test_each_literal_model_is_confined_to_its_tier(self):
        for tier, models in proxy.MODEL_TIERS.items():
            for model in models:
                with self.subTest(tier=tier, model=model):
                    forward = Mock(return_value=object())
                    core = proxy.EgressProxy(Mock(return_value=metadata_for(model)), forward)
                    core.open(tier, {"model": model, "messages": []})
                    forward.assert_called_once()
                    forward.reset_mock()
                    other = "text" if tier == "voice" else "voice"
                    with self.assertRaises(proxy.Refused):
                        core.open(other, {"model": model, "messages": []})
                    forward.assert_not_called()

    def test_policy_failure_on_second_metadata_get_never_posts(self):
        opener = Mock()
        opener.open.side_effect = [SyntheticResponse(json.dumps(metadata_for(VOICE)[0]).encode()),
                                  TimeoutError("synthetic metadata outage")]
        transport = proxy.OpenRouterTransport("synthetic-key", opener=opener)
        core = proxy.EgressProxy(transport.metadata, transport.forward)
        with self.assertRaises(proxy.Refused):
            core.open("voice", {"model": VOICE, "messages": []})
        self.assertEqual([call.args[0].get_method() for call in opener.open.call_args_list],
                         ["GET", "GET"])

    def test_non_allowlisted_model_never_reaches_transport(self):
        metadata = Mock()
        forward = Mock()
        core = proxy.EgressProxy(metadata, forward)
        with self.assertRaises(proxy.Refused):
            core.open("voice", {"model": "anthropic/not-allowed", "messages": []})
        metadata.assert_not_called()
        forward.assert_not_called()


    def test_retention_must_be_literal_false_before_forward(self):
        for value in (True, None, "false", 0, [], {}):
            with self.subTest(retention=value):
                forward = Mock()
                core = proxy.EgressProxy(Mock(return_value=metadata_for(VOICE, value)), forward)
                with self.assertRaises(proxy.Refused):
                    core.open("voice", {"model": VOICE, "messages": []})
                forward.assert_not_called()

    def test_voice_exhaustion_never_falls_through_to_text(self):
        metadata = Mock(return_value=metadata_for(VOICE, status=-1))
        forward = Mock()
        core = proxy.EgressProxy(metadata, forward)
        with self.assertRaises(proxy.Refused):
            core.open("voice", {"model": VOICE, "messages": []})
        metadata.assert_called_once_with(VOICE)
        forward.assert_not_called()
        metadata.reset_mock()
        with self.assertRaises(proxy.Refused):
            core.open("voice", {"model": TEXT, "messages": []})
        metadata.assert_not_called()

    def test_policy_check_exception_never_forwards(self):
        for error in (TimeoutError("sensitive"), ValueError("sensitive"), RuntimeError("sensitive")):
            with self.subTest(error=type(error).__name__):
                forward = Mock()
                core = proxy.EgressProxy(Mock(side_effect=error), forward)
                with self.assertRaisesRegex(proxy.Refused, "^policy_unavailable$"):
                    core.open("voice", {"model": VOICE, "messages": []})
                forward.assert_not_called()

    def test_routing_override_fields_are_refused_not_forwarded(self):
        for field, value in (("provider", {"only": ["unsafe"], "zdr": False}),
                             ("models", [VOICE, TEXT]), ("route", "fallback"),
                             ("plugins", [{"id": "web"}]), ("base_url", "https://evil.example")):
            with self.subTest(field=field):
                forward = Mock()
                core = proxy.EgressProxy(Mock(return_value=metadata_for(VOICE)), forward)
                with self.assertRaises(proxy.Refused):
                    core.open("voice", {"model": VOICE, "messages": [], field: value})
                forward.assert_not_called()

    def test_missing_duplicate_and_mismatched_metadata_are_refused(self):
        original = metadata_for(VOICE)
        cases = [(None, None), ({"data": {}}, {"data": []})]
        detail, zdr = copy.deepcopy(original)
        zdr["data"].append(dict(zdr["data"][0]))
        cases.append((detail, zdr))
        detail, zdr = copy.deepcopy(original)
        detail["data"]["id"] = "different/model"
        cases.append((detail, zdr))
        detail, zdr = copy.deepcopy(original)
        detail["data"]["endpoints"].append(dict(detail["data"]["endpoints"][0], status=-1))
        cases.append((detail, zdr))
        for case in cases:
            with self.subTest(metadata=case):
                forward = Mock()
                core = proxy.EgressProxy(Mock(return_value=case), forward)
                with self.assertRaises(proxy.Refused):
                    core.open("voice", {"model": VOICE, "messages": []})
                forward.assert_not_called()


class SyntheticResponse(io.BytesIO):
    def __init__(self, body, content_type="application/json", status=200):
        super().__init__(body)
        self.status = status
        self.headers = {"Content-Type": content_type}


class HttpBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.metadata = Mock(side_effect=lambda model: metadata_for(model))
        self.forward = Mock(side_effect=lambda payload: SyntheticResponse(b'{"synthetic":true}'))
        self.core = proxy.EgressProxy(self.metadata, self.forward)
        self.server = proxy.make_server(self.core, {"voice": "v" * 32, "text": "t" * 32}, port=0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def request(self, body=None, path="/voice/v1/chat/completions", token=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=2)
        values = {"Authorization": "Bearer " + (token if token is not None else "v" * 32),
                  "Content-Type": "application/json"}
        values.update(headers or {})
        if body is None:
            body = json.dumps({"model": VOICE, "messages": []}).encode()
        connection.request("POST", path, body, values)
        response = connection.getresponse()
        result = response.status, response.read(), dict(response.getheaders())
        connection.close()
        return result

    def test_http_success_uses_real_policy(self):
        status, body, _ = self.request()
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"synthetic": True})
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        self.assertEqual(self.forward.call_args.args[0]["provider"]["only"], ["example/fp8"])

    def test_voice_credential_cannot_select_text_route(self):
        status, _, _ = self.request(path="/text/v1/chat/completions")
        self.assertEqual(status, 401)
        self.metadata.assert_not_called()
        self.forward.assert_not_called()
        status, _, _ = self.request(path="/text/v1/chat/completions", token="t" * 32,
                                    body=json.dumps({"model": TEXT, "messages": []}).encode())
        self.assertEqual(status, 200)

    def test_policy_failure_is_http_error_with_zero_model_posts(self):
        self.metadata.side_effect = RuntimeError("secret-family-content")
        status, body, _ = self.request()
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(body)["error"]["code"], "policy_refused")
        self.assertNotIn(b"secret-family-content", body)
        self.forward.assert_not_called()

    def test_unexpected_guard_failure_is_not_forwarded(self):
        self.core.open = Mock(side_effect=RuntimeError("sensitive"))
        status, body, _ = self.request()
        self.assertEqual(status, 502)
        self.assertNotIn(b"sensitive", body)
        self.forward.assert_not_called()

    def test_invalid_json_framing_and_routes_fail_before_metadata(self):
        for body, path, extra in (
            (b'[]', "/voice/v1/chat/completions", {}),
            (b'{', "/voice/v1/chat/completions", {}),
            (b'{"model":"bad","model":"' + VOICE.encode() + b'","messages":[]}',
             "/voice/v1/chat/completions", {}),
            (b'{}', "/voice/v1/chat/completions?upstream=evil", {}),
            (b'{}', "/voice/v1/chat/completions", {"Content-Type": "text/plain"}),
            (b'{}', "/voice/v1/chat/completions", {"Content-Length": "-1"}),
            (b'{}', "/voice/v1/chat/completions", {"Transfer-Encoding": "chunked"}),
            (b'{}', "/voice/v1/chat/completions", {"Content-Length": str(proxy.MAX_BODY + 1)}),
        ):
            with self.subTest(body=body, path=path, headers=extra):
                status, _, _ = self.request(body=body, path=path, headers=extra)
                self.assertGreaterEqual(status, 400)
        self.metadata.assert_not_called()
        self.forward.assert_not_called()

    def test_stream_bytes_are_not_buffered_until_completion(self):
        first_read = threading.Event()
        release = threading.Event()

        class LiveStream(SyntheticResponse):
            def read1(self, size: int | None = -1):
                if not first_read.is_set():
                    first_read.set()
                    return b'data: {"synthetic":true}\n\n'
                if not release.wait(2):
                    raise TimeoutError("client did not receive first event")
                return b""

        stream = LiveStream(b"", "text/event-stream")
        self.forward.side_effect = lambda payload: stream
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=2)
        try:
            connection.request("POST", "/voice/v1/chat/completions",
                               json.dumps({"model": VOICE, "messages": [], "stream": True}),
                               {"Authorization": "Bearer " + "v" * 32, "Content-Type": "application/json"})
            response = connection.getresponse()
            self.assertEqual(response.status, 200)
            self.assertEqual(response.readline(), b'data: {"synthetic":true}\n')
            release.set()
            response.read()
        finally:
            release.set()
            connection.close()
        self.assertTrue(stream.closed)

    def test_upstream_failure_is_sanitized_without_retry(self):
        self.forward.side_effect = TimeoutError("secret")
        status, body, _ = self.request()
        self.assertEqual(status, 502)
        self.assertNotIn(b"secret", body)
        self.forward.assert_called_once()

    def test_bad_startup_tokens_are_rejected(self):
        for tokens in ({}, {"voice": "x", "text": "y"}, {"voice": "x" * 32, "text": "x" * 32}):
            with self.subTest(tokens=tokens):
                with self.assertRaises(ValueError):
                    proxy.make_server(self.core, tokens, port=0)


class OpenRouterTransportTests(unittest.TestCase):
    def test_final_serialized_wire_and_metadata_urls(self):
        opener = Mock()
        detail, zdr = metadata_for(VOICE)
        opener.open.side_effect = [SyntheticResponse(json.dumps(detail).encode()),
                                  SyntheticResponse(json.dumps(zdr).encode()),
                                  SyntheticResponse(b"synthetic")]
        transport = proxy.OpenRouterTransport("synthetic-upstream-key", opener=opener)
        core = proxy.EgressProxy(transport.metadata, transport.forward)
        with core.open("voice", {"model": VOICE, "messages": []}) as response:
            self.assertEqual(response.read(), b"synthetic")
        calls = opener.open.call_args_list
        self.assertEqual([c.args[0].full_url for c in calls], [
            "https://openrouter.ai/api/v1/models/" + VOICE + "/endpoints",
            "https://openrouter.ai/api/v1/endpoints/zdr",
            "https://openrouter.ai/api/v1/chat/completions",
        ])
        for call in calls[:2]:
            self.assertIsNone(call.args[0].get_header("Authorization"))
            self.assertEqual(call.args[0].get_header("Cache-control"), "no-cache")
        request = calls[-1].args[0]
        wire = json.loads(request.data)
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.get_header("Authorization"), "Bearer synthetic-upstream-key")
        self.assertEqual(wire["provider"]["only"], ["example/fp8"])
        self.assertIs(wire["provider"]["allow_fallbacks"], False)
        self.assertIs(wire["provider"]["zdr"], True)

    def test_http_errors_close_upstream_body_without_disclosing_it(self):
        for path in ("metadata", "forward"):
            with self.subTest(path=path):
                body = SyntheticResponse(b"sensitive upstream diagnostic")
                opener = Mock()
                opener.open.side_effect = HTTPError("https://openrouter.ai", 429, "sensitive", HTTPMessage(), body)
                transport = proxy.OpenRouterTransport("synthetic-key", opener=opener)
                with self.assertRaisesRegex(RuntimeError, "^upstream_unavailable$"):
                    if path == "metadata":
                        transport.metadata(VOICE)
                    else:
                        transport.forward({"model": VOICE})
                self.assertTrue(body.closed)
                opener.open.assert_called_once()

    def test_redirects_are_never_followed(self):
        self.assertIsNone(proxy.NoRedirect().redirect_request(
            Request("https://openrouter.ai"), io.BytesIO(), 307, "redirect", HTTPMessage(),
            "https://other.example"))


if __name__ == "__main__":
    unittest.main()
