# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. See the repository LICENSE.
# Experimental standalone component. Not a unified Hermes runtime.
"""Offline tests for the one aggregate pre-effect budget ledger.

Every paid effect - model, STT, TTS, background - reserves from the same
USD-micro ledger BEFORE its upstream call; a reservation that would pass the
cap is refused with zero upstream calls. No network, no paid calls.
"""
from __future__ import annotations

import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock

import egress_proxy as proxy


class AggregateLedgerTests(unittest.TestCase):
    def test_one_aggregate_ledger_covers_model_stt_tts_background(self):
        b = proxy.EgressBudget(cap_micros=10_000)
        r_model = b.reserve(4080, kind="model")
        r_stt = b.reserve(b.stt_micros(8), kind="stt")
        r_tts = b.reserve(b.tts_micros(120), kind="tts")
        r_bg = b.reserve(1000, kind="background")
        self.assertEqual((r_model.kind, r_stt.kind, r_tts.kind, r_bg.kind),
                         ("model", "stt", "tts", "background"))
        self.assertEqual(b.spent_by_kind(), {"model": 4080, "stt": 574, "tts": 3600, "background": 1000})
        self.assertEqual(b.spent_micros(), 4080 + 574 + 3600 + 1000)
        # The one cap is shared: a reservation of any kind that passes it is refused.
        self.assertEqual(b.stt_micros(30.0), 2150)
        self.assertEqual(b.tts_micros(120), 3600)
        with self.assertRaisesRegex(proxy.Refused, "^budget_exhausted$"):
            b.reserve(10_000 - b.spent_micros() + 1, kind="tts")
        with self.assertRaises(ValueError):
            b.reserve(1, kind="not_a_kind")

    def test_stt_reservation_is_worst_case_and_settles_to_measured_duration(self):
        b = proxy.EgressBudget(cap_micros=10_000)
        r = b.reserve(b.stt_micros(30.0), kind="stt")
        self.assertEqual(b.spent_micros(), 2150)  # 30 s worst case before the call
        b.settle(r, b.stt_micros(8.0))
        self.assertEqual(b.spent_micros(), 574)
        self.assertEqual(b.spent_by_kind()["stt"], 574)
        # An "actual" above the worst-case reservation never refunds or under-charges.
        b.settle(r, 99_999)
        self.assertGreaterEqual(b.spent_micros(), 574)
        # A larger-but-valid settlement keeps the charge.
        r2 = b.reserve(1000, kind="stt")
        b.settle(r2, 2000)
        self.assertEqual(b.spent_by_kind()["stt"], 574 + 1000)

    def test_speech_reservation_release_restores_spend(self):
        b = proxy.EgressBudget(cap_micros=10_000)
        r = b.reserve(3600, kind="tts")
        b.release(r)
        self.assertEqual(b.spent_micros(), 0)
        self.assertEqual(b.spent_by_kind(), {"model": 0, "stt": 0, "tts": 0, "background": 0})

    def test_ledger_persists_exhaustion_across_restart_and_resets_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "budget.json")
            dec, jan = 1_793_000_000, 1_800_000_000
            clock = Mock(return_value=dec)
            first = proxy.EgressBudget(cap_micros=10_000, path=path, clock=clock)
            first.reserve(8000, kind="model")
            first.reserve(2000, kind="stt")
            restarted = proxy.EgressBudget(cap_micros=10_000, path=path, clock=clock)
            self.assertEqual(restarted.spent_micros(), 10_000)
            self.assertEqual(restarted.spent_by_kind(), {"model": 8000, "stt": 2000, "tts": 0, "background": 0})
            with self.assertRaisesRegex(proxy.Refused, "^budget_exhausted$"):
                restarted.reserve(1, kind="tts")
            clock.return_value = jan
            next_month = proxy.EgressBudget(cap_micros=10_000, path=path, clock=clock)
            self.assertEqual(next_month.spent_micros(), 0)
            next_month.reserve(10_000, kind="background")
            self.assertEqual(next_month.spent_by_kind()["background"], 10_000)
            self.assertEqual(oct(os.stat(path).st_mode & 0o777), oct(0o600))

    def test_cap_mismatch_between_processes_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "budget.json")
            first = proxy.EgressBudget(cap_micros=10_000, path=path)
            first.reserve(100, kind="model")
            other = proxy.EgressBudget(cap_micros=20_000, path=path)
            with self.assertRaisesRegex(proxy.Refused, "^budget_cap_mismatch$"):
                other.reserve(100, kind="stt")
            self.assertEqual(first.spent_micros(), 100)
            self.assertEqual(first.spent_by_kind()["stt"], 0)

    def test_concurrent_cross_instance_reservations_never_exceed_the_cap(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "budget.json")
            a = proxy.EgressBudget(cap_micros=1_000, path=path)
            b = proxy.EgressBudget(cap_micros=1_000, path=path)
            results, lock = [], threading.Lock()
            kinds = ("model", "stt", "tts", "background")

            def worker(i):
                budget = a if i % 2 else b
                try:
                    budget.reserve(100, kind=kinds[i % len(kinds)])
                    value = True
                except proxy.Refused:
                    value = False
                with lock:
                    results.append(value)

            threads = [threading.Thread(target=worker, args=(i,)) for i in range(30)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=10)
            self.assertEqual(results.count(True), 10)
            self.assertEqual(a.spent_micros(), 1_000)
            self.assertEqual(sum(a.spent_by_kind().values()), 1_000)

    def test_config_carries_aggregate_cap_speech_rates_and_window(self):
        budget = proxy.EgressBudget.from_env({
            "LORO_EGRESS_BUDGET_USD": "5.44",
            "LORO_EGRESS_BUDGET_WINDOW": "month",
            "LORO_EGRESS_BUDGET_LEDGER": "/tmp/x/budget.json",
        })
        self.assertEqual(budget.cap_micros, 5_440_000)
        self.assertEqual(budget.stt_micros_per_min, 4_300)
        self.assertEqual(budget.tts_micros_per_char, 30)
        budget = proxy.EgressBudget.from_env({
            "LORO_EGRESS_BUDGET_USD": "5.44",
            "LORO_EGRESS_STT_USD_PER_MIN": "0.0060",
            "LORO_EGRESS_TTS_USD_PER_KCHAR": "0.045",
        })
        self.assertEqual(budget.stt_micros_per_min, 6_000)
        self.assertEqual(budget.tts_micros_per_char, 45)
        for env, error in (
            ({}, "missing_budget"),
            ({"LORO_EGRESS_BUDGET_USD": "5.44", "LORO_EGRESS_STT_USD_PER_MIN": "0"}, "bad_rate"),
            ({"LORO_EGRESS_BUDGET_USD": "5.44", "LORO_EGRESS_TTS_USD_PER_KCHAR": "-1"}, "bad_rate"),
        ):
            with self.subTest(env=env), self.assertRaisesRegex(ValueError, error):
                proxy.EgressBudget.from_env(env)

    def test_shared_file_ledger_charges_model_and_speech_against_one_cap(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "budget.json")
            cap = 6_000
            speech = proxy.EgressBudget(cap_micros=cap, path=path)
            model = proxy.EgressBudget(cap_micros=cap, path=path)
            speech.reserve(speech.stt_micros(30.0), kind="stt")  # 2150 worst case
            forwarded = []

            def metadata(model_name):
                return ({"data": {"id": model_name, "endpoints": [{"tag": "fixture", "status": 0}]}},
                        {"data": [{"model_id": model_name, "tag": "fixture", "safety_retention": False}]})

            egress = proxy.EgressProxy(metadata, forwarded.append, model)
            payload = {"model": proxy.TEXT_MODELS[0],
                       "messages": [{"role": "user", "content": "synthetic"}]}
            egress.open("text", payload)
            self.assertEqual(len(forwarded), 1)
            self.assertEqual(speech.spent_micros(), model.spent_micros())
            self.assertGreater(model.spent_by_kind()["model"], 0)
            speech.reserve(cap - speech.spent_micros(), kind="background")
            with self.assertRaisesRegex(proxy.Refused, "^budget_exhausted$"):
                egress.open("text", payload)
            self.assertEqual(len(forwarded), 1)


if __name__ == "__main__":
    unittest.main()
