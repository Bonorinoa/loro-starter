# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. See the repository LICENSE.
# Experimental standalone component. Not a unified Hermes runtime.
"""Offline egress policy contracts; metadata and model transports are spies."""
import copy
import http.client
import io
import json
import os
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


def unlimited_budget():
    """A budget large enough for the policy-only tests (micros USD)."""
    return proxy.EgressBudget(cap_micros=10**12)


class EgressPolicyTests(unittest.TestCase):
    def test_approved_request_pins_exact_endpoint_and_strict_flags(self):
        metadata = Mock(return_value=metadata_for(VOICE))
        response = object()
        forward = Mock(return_value=response)
        core = proxy.EgressProxy(metadata, forward, unlimited_budget())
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
                    core = proxy.EgressProxy(Mock(return_value=metadata_for(model)), forward, unlimited_budget())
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
        core = proxy.EgressProxy(transport.metadata, transport.forward, unlimited_budget())
        with self.assertRaises(proxy.Refused):
            core.open("voice", {"model": VOICE, "messages": []})
        self.assertEqual([call.args[0].get_method() for call in opener.open.call_args_list],
                         ["GET", "GET"])

    def test_non_allowlisted_model_never_reaches_transport(self):
        metadata = Mock()
        forward = Mock()
        core = proxy.EgressProxy(metadata, forward, unlimited_budget())
        with self.assertRaises(proxy.Refused):
            core.open("voice", {"model": "anthropic/not-allowed", "messages": []})
        metadata.assert_not_called()
        forward.assert_not_called()


    def test_retention_must_be_literal_false_before_forward(self):
        for value in (True, None, "false", 0, [], {}):
            with self.subTest(retention=value):
                forward = Mock()
                core = proxy.EgressProxy(Mock(return_value=metadata_for(VOICE, value)), forward, unlimited_budget())
                with self.assertRaises(proxy.Refused):
                    core.open("voice", {"model": VOICE, "messages": []})
                forward.assert_not_called()

    def test_voice_exhaustion_never_falls_through_to_text(self):
        metadata = Mock(return_value=metadata_for(VOICE, status=-1))
        forward = Mock()
        core = proxy.EgressProxy(metadata, forward, unlimited_budget())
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
                core = proxy.EgressProxy(Mock(side_effect=error), forward, unlimited_budget())
                with self.assertRaisesRegex(proxy.Refused, "^policy_unavailable$"):
                    core.open("voice", {"model": VOICE, "messages": []})
                forward.assert_not_called()

    def test_routing_override_fields_are_refused_not_forwarded(self):
        for field, value in (("provider", {"only": ["unsafe"], "zdr": False}),
                             ("models", [VOICE, TEXT]), ("route", "fallback"),
                             ("plugins", [{"id": "web"}]), ("base_url", "https://evil.example")):
            with self.subTest(field=field):
                forward = Mock()
                core = proxy.EgressProxy(Mock(return_value=metadata_for(VOICE)), forward, unlimited_budget())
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
                core = proxy.EgressProxy(Mock(return_value=case), forward, unlimited_budget())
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
        self.core = proxy.EgressProxy(self.metadata, self.forward, unlimited_budget())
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
        core = proxy.EgressProxy(transport.metadata, transport.forward, unlimited_budget())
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


class BudgetTests(unittest.TestCase):
    """Aggregate reservation/exhaustion: refused before any upstream request."""

    def make(self, budget, metadata=None, forward=None):
        metadata = metadata or Mock(side_effect=lambda model: metadata_for(model))
        forward = forward or Mock(side_effect=lambda payload: SyntheticResponse(b'{"synthetic":true}'))
        return proxy.EgressProxy(metadata, forward, budget), metadata, forward

    def test_601_request_run_is_refused_before_any_upstream_call(self):
        budget = proxy.EgressBudget(cap_micros=100_000)  # in-memory synthetic cap
        core, metadata, forward = self.make(budget)
        payload = {"model": VOICE, "messages": [{"role": "user", "content": "synthetic"}],
                   "max_tokens": 400}
        forwarded = 0
        for _ in range(601):
            try:
                core.open("voice", payload)
                forwarded += 1
            except proxy.Refused as exc:
                self.assertEqual(str(exc), "budget_exhausted")
                break
        else:
            self.fail("601 synthetic requests were all forwarded; no aggregate cap")
        self.assertGreater(forwarded, 0)
        self.assertLess(forwarded, 601)
        self.assertEqual(metadata.call_count, forwarded)
        self.assertEqual(forward.call_count, forwarded)
        self.assertLessEqual(budget.spent_micros(), budget.cap_micros)

    def test_absurd_max_tokens_is_refused_before_metadata_or_forward(self):
        for field in ("max_tokens", "max_completion_tokens"):
            for bad in (1_000_000, 401, 0, -1, 1.5, "400", True):
                with self.subTest(field=field, bad=bad):
                    budget = proxy.EgressBudget(cap_micros=10**12)
                    core, metadata, forward = self.make(budget)
                    with self.assertRaises(proxy.Refused) as ctx:
                        core.open("voice", {"model": VOICE, "messages": [], field: bad})
                    self.assertIn(str(ctx.exception), ("output_cap_refused", "invalid_max_tokens"))
                    metadata.assert_not_called()
                    forward.assert_not_called()
                    self.assertEqual(budget.spent_micros(), 0)

    def test_missing_max_tokens_is_bounded_in_the_forwarded_wire(self):
        budget = proxy.EgressBudget(cap_micros=10**12)
        core, _, forward = self.make(budget)
        core.open("voice", {"model": VOICE, "messages": []})
        self.assertEqual(forward.call_args.args[0]["max_tokens"], 400)
        self.assertEqual(budget.spent_micros(), budget.estimate(
            {"model": VOICE, "messages": []})[1])

    def test_oversized_input_is_refused_before_upstream(self):
        budget = proxy.EgressBudget(cap_micros=10**12, max_input_tokens=100)
        core, metadata, forward = self.make(budget)
        with self.assertRaisesRegex(proxy.Refused, "^input_cap_refused$"):
            core.open("voice", {"model": VOICE, "messages": [
                {"role": "user", "content": "x" * 5000}]})
        metadata.assert_not_called()
        forward.assert_not_called()

    def test_per_request_reservation_uses_worst_case_tokens(self):
        budget = proxy.EgressBudget(cap_micros=10**12)
        wire, micros = budget.estimate({"model": VOICE, "messages": [{"role": "user", "content": "hi"}],
                                        "max_tokens": 5})
        self.assertEqual(wire["max_tokens"], 5)
        # 45 prompt chars -> 15 worst-case input tokens (ceil 15*0.30) = 5 micros;
        # 5 output tokens -> ceil(5*1.20) = 6 micros.
        self.assertEqual(micros, 11)

    def test_policy_refusal_releases_the_reservation(self):
        budget = proxy.EgressBudget(cap_micros=10_000)
        core, _, forward = self.make(budget, metadata=Mock(side_effect=RuntimeError("outage")))
        with self.assertRaises(proxy.Refused):
            core.open("voice", {"model": VOICE, "messages": []})
        self.assertEqual(budget.spent_micros(), 0)
        metadata = Mock(return_value=metadata_for(VOICE))
        core2, _, _ = self.make(budget, metadata=metadata)
        core2.open("voice", {"model": VOICE, "messages": []})
        self.assertGreater(budget.spent_micros(), 0)

    def test_forward_exception_keeps_the_reservation(self):
        budget = proxy.EgressBudget(cap_micros=10_000)
        core, _, forward = self.make(budget, forward=Mock(side_effect=TimeoutError("down")))
        with self.assertRaises(TimeoutError):
            core.open("voice", {"model": VOICE, "messages": []})
        self.assertGreater(budget.spent_micros(), 0)

    def test_ledger_persists_across_instances_and_resets_with_the_window(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "egress_budget.json")
            dec = 1_793_000_000  # 2026-10-26 UTC
            jan = 1_800_000_000  # 2027-01-15 UTC
            clock = Mock(return_value=dec)
            first = proxy.EgressBudget(cap_micros=1_000, path=path, clock=clock)
            first.reserve(600)
            second = proxy.EgressBudget(cap_micros=1_000, path=path, clock=clock)
            with self.assertRaisesRegex(proxy.Refused, "^budget_exhausted$"):
                second.reserve(500)
            second.reserve(400)
            self.assertEqual(second.spent_micros(), 1_000)
            clock.return_value = jan
            next_month = proxy.EgressBudget(cap_micros=1_000, path=path, clock=clock)
            self.assertEqual(next_month.spent_micros(), 0)
            next_month.reserve(1_000)
            self.assertEqual(next_month.spent_micros(), 1_000)
            self.assertEqual(oct(os.stat(path).st_mode & 0o777), oct(0o600))

    def test_window_keys_and_backward_clock_fail_closed(self):
        import tempfile
        b = proxy.EgressBudget(cap_micros=10, window="hour")
        self.assertEqual(b.window_key(1_793_000_000), "2026-10-26T07")
        b = proxy.EgressBudget(cap_micros=10, window="day")
        self.assertEqual(b.window_key(1_793_000_000), "2026-10-26")
        b = proxy.EgressBudget(cap_micros=10, window="month")
        self.assertEqual(b.window_key(1_793_000_000), "2026-10")
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "ledger.json")
            clock = Mock(return_value=1_800_000_000)
            proxy.EgressBudget(cap_micros=1_000, path=path, clock=clock).reserve(10)
            clock.return_value = 1_793_000_000  # time moved backwards
            backward = proxy.EgressBudget(cap_micros=1_000, path=path, clock=clock)
            with self.assertRaisesRegex(proxy.Refused, "^budget_unavailable$"):
                backward.reserve(10)

    def test_concurrent_reservations_never_exceed_the_cap(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "ledger.json")
            budget = proxy.EgressBudget(cap_micros=1_000, path=path)
            results = []
            lock = threading.Lock()

            def worker():
                try:
                    budget.reserve(100)
                    value = True
                except proxy.Refused:
                    value = False
                with lock:
                    results.append(value)

            threads = [threading.Thread(target=worker) for _ in range(20)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=5)
            self.assertEqual(results.count(True), 10)
            self.assertEqual(budget.spent_micros(), 1_000)

    def test_corrupt_or_unreachable_ledger_fails_closed(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "ledger.json")
            with open(path, "w") as fh:
                fh.write("{not json")
            budget = proxy.EgressBudget(cap_micros=10**6, path=path)
            core, metadata, forward = self.make(budget)
            with self.assertRaisesRegex(proxy.Refused, "^budget_unavailable$"):
                core.open("voice", {"model": VOICE, "messages": []})
            metadata.assert_not_called()
            forward.assert_not_called()
            missing_dir = proxy.EgressBudget(cap_micros=10**6,
                                             path=os.path.join(tmp, "nope", "ledger.json"))
            with self.assertRaisesRegex(proxy.Refused, "^budget_unavailable$"):
                missing_dir.reserve(1)

    def test_config_carries_cap_value_and_reset_window(self):
        budget = proxy.EgressBudget.from_env({
            "LORO_EGRESS_BUDGET_USD": "2.93",
            "LORO_EGRESS_BUDGET_WINDOW": "month",
            "LORO_EGRESS_BUDGET_LEDGER": "/tmp/x/egress_budget.json",
        })
        self.assertEqual(budget.cap_micros, 2_930_000)
        self.assertEqual(budget.window, "month")
        self.assertEqual(budget.path, "/tmp/x/egress_budget.json")
        self.assertEqual(proxy.EgressBudget.from_env(
            {"LORO_EGRESS_BUDGET_USD": "15"}).window, "month")
        for env, error in (
            ({}, "missing_budget"),
            ({"LORO_EGRESS_BUDGET_USD": "nan"}, "bad_budget_usd"),
            ({"LORO_EGRESS_BUDGET_USD": "-1"}, "bad_budget_usd"),
            ({"LORO_EGRESS_BUDGET_USD": "2.93", "LORO_EGRESS_BUDGET_WINDOW": "week"}, "bad_window"),
            ({"LORO_EGRESS_BUDGET_USD": "2.93", "LORO_EGRESS_PRICE_IN_USD_PER_M": "0"}, "bad_price"),
            ({"LORO_EGRESS_BUDGET_USD": "2.93", "LORO_EGRESS_MAX_OUTPUT_TOKENS": "0"}, "bad_max_tokens"),
        ):
            with self.subTest(env=env):
                with self.assertRaisesRegex(ValueError, error):
                    proxy.EgressBudget.from_env(env)

    def test_startup_refuses_when_budget_config_is_missing(self):
        from unittest.mock import patch
        env = {"OPENROUTER_API_KEY": "synthetic-key"}
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaises(SystemExit) as ctx:
                proxy.main([])
        self.assertEqual(ctx.exception.code, 2)

    def test_http_budget_exhaustion_is_403_with_zero_model_posts(self):
        budget = proxy.EgressBudget(cap_micros=0)
        core, metadata, forward = self.make(budget)
        server = proxy.make_server(core, {"voice": "v" * 32, "text": "t" * 32}, port=0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=2)
            connection.request("POST", "/voice/v1/chat/completions",
                               json.dumps({"model": VOICE, "messages": []}).encode(),
                               {"Authorization": "Bearer " + "v" * 32,
                                "Content-Type": "application/json"})
            response = connection.getresponse()
            body = response.read()
            connection.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
        self.assertEqual(response.status, 403)
        self.assertEqual(json.loads(body)["error"]["code"], "policy_refused")
        metadata.assert_not_called()
        forward.assert_not_called()


if __name__ == "__main__":
    unittest.main()
