# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. See the repository LICENSE.
# Experimental standalone component. Not a unified Hermes runtime.
"""Fail-closed loopback egress boundary for model traffic.

No model/provider retries, persisted requests, or inference on import/startup.
Credentials are read only by main(), from the process environment. Every paid
effect reserves from one aggregate budget ledger before its upstream call.
"""
import argparse
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_HALF_UP
import fcntl
import hmac
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

MAX_BODY = 2 * 1024 * 1024
MAX_METADATA = 16 * 1024 * 1024
OPENROUTER_BASE = "https://openrouter.ai/api/v1/"

VOICE_MODELS = (
    "google/gemma-4-31b-it",
    "deepseek/deepseek-v4.1-flash",
    "google/gemma-4-26b-a4b-it",
)
TEXT_MODELS = ("thinkingmachines/inkling-2-small", "z-ai/glm-5.3-flash")
MODEL_TIERS = {"voice": VOICE_MODELS, "text": TEXT_MODELS}

# One aggregate budget ledger: USD micros, UTC calendar window, worst-case
# reservations per paid effect (model, STT, TTS, background).
# Every value is overridable by environment.
BUDGET_WINDOWS = ("hour", "day", "month")
BUDGET_KINDS = ("model", "stt", "tts", "background")
DEFAULT_BUDGET_LEDGER = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                     "egress_budget.json")
DEFAULT_PRICE_IN_MICROS_PER_M = 300_000      # $0.30 / 1M input tokens
DEFAULT_PRICE_OUT_MICROS_PER_M = 1_200_000   # $1.20 / 1M output tokens
DEFAULT_MAX_INPUT_TOKENS = 12_000            # aggregate input bound per request
DEFAULT_MAX_OUTPUT_TOKENS = 400              # billed output bound per request
DEFAULT_STT_MICROS_PER_MIN = 4_300           # $0.0043 / minute  (example cloud STT rate)
DEFAULT_TTS_MICROS_PER_CHAR = 30             # $0.030 / 1000 characters (example cloud TTS rate)
# Default aggregate variable cap for a month ($5.44) - an example, not a finding.
DEFAULT_BUDGET_CAP_MICROS = 5_440_000


class Refused(Exception):
    """A local policy refusal, never a successful model completion."""


@dataclass(frozen=True)
class Reservation:
    amount_micros: int
    window: str
    kind: str = "model"


def _tokens_cost(tokens, price_micros_per_m):
    return (tokens * price_micros_per_m + 999_999) // 1_000_000


def _env_decimal(env, key, error, default=None):
    raw = env.get(key)
    if raw is None or str(raw).strip() == "":
        if default is None:
            raise ValueError("missing_budget")
        return default
    try:
        value = Decimal(str(raw).strip())
    except (InvalidOperation, ValueError):
        raise ValueError(error) from None
    if not value.is_finite():
        raise ValueError(error)
    return value


def _env_int(env, key, default):
    raw = env.get(key)
    if raw is None or str(raw).strip() == "":
        return default
    try:
        value = int(str(raw).strip())
    except ValueError:
        raise ValueError("bad_max_tokens") from None
    if value <= 0:
        raise ValueError("bad_max_tokens")
    return value


class EgressBudget:
    """One aggregate, durable, all-person budget ledger for every paid effect.

    Kinds: ``model`` (egress proxy, worst-case tokens), ``stt`` (worst-case clip
    seconds, settled to the measured duration), ``tts`` (exact text characters) and
    ``background`` (out-of-band extraction). All kinds share one cap and one ledger
    file; each effect is charged BEFORE its upstream call. A charge is retained
    when the upstream call fails or its receipt is unknown, and released only for a
    local policy refusal that never reached the provider. The ledger is a small
    JSON state file (0600, atomic replace, flock across processes, thread lock
    in-process) keyed by the UTC calendar window; a new window starts at zero spend.
    Corrupt state, an unreachable ledger, a cap that differs from the stored cap, or
    a clock that moves backwards fails closed.
    """

    def __init__(self, *, cap_micros, window="month", path=None, clock=None,
                 price_in_micros_per_m=DEFAULT_PRICE_IN_MICROS_PER_M,
                 price_out_micros_per_m=DEFAULT_PRICE_OUT_MICROS_PER_M,
                 max_input_tokens=DEFAULT_MAX_INPUT_TOKENS,
                 max_output_tokens=DEFAULT_MAX_OUTPUT_TOKENS,
                 stt_micros_per_min=DEFAULT_STT_MICROS_PER_MIN,
                 tts_micros_per_char=DEFAULT_TTS_MICROS_PER_CHAR):
        if type(cap_micros) is not int or cap_micros < 0:
            raise ValueError("bad_cap")
        if window not in BUDGET_WINDOWS:
            raise ValueError("bad_window")
        if type(max_input_tokens) is not int or max_input_tokens <= 0:
            raise ValueError("bad_max_tokens")
        if type(max_output_tokens) is not int or max_output_tokens <= 0:
            raise ValueError("bad_max_tokens")
        if (type(price_in_micros_per_m) is not int or price_in_micros_per_m <= 0
                or type(price_out_micros_per_m) is not int or price_out_micros_per_m <= 0):
            raise ValueError("bad_price")
        if (type(stt_micros_per_min) is not int or stt_micros_per_min <= 0
                or type(tts_micros_per_char) is not int or tts_micros_per_char <= 0):
            raise ValueError("bad_rate")
        self.cap_micros = cap_micros
        self.window = window
        self.path = path
        self.clock = clock or time.time
        self.price_in_micros_per_m = price_in_micros_per_m
        self.price_out_micros_per_m = price_out_micros_per_m
        self.max_input_tokens = max_input_tokens
        self.max_output_tokens = max_output_tokens
        self.stt_micros_per_min = stt_micros_per_min
        self.tts_micros_per_char = tts_micros_per_char
        self._thread_lock = threading.Lock()
        self._memory = self._fresh_state(None)

    @classmethod
    def from_env(cls, env):
        cap = _env_decimal(env, "LORO_EGRESS_BUDGET_USD", "bad_budget_usd")
        if cap < 0:
            raise ValueError("bad_budget_usd")
        cap_micros = int((cap * 1_000_000).to_integral_value(rounding=ROUND_HALF_UP))
        window = (env.get("LORO_EGRESS_BUDGET_WINDOW") or "month").strip().lower()
        if window not in BUDGET_WINDOWS:
            raise ValueError("bad_window")
        price_in = _env_decimal(env, "LORO_EGRESS_PRICE_IN_USD_PER_M", "bad_price", Decimal("0.30"))
        price_out = _env_decimal(env, "LORO_EGRESS_PRICE_OUT_USD_PER_M", "bad_price", Decimal("1.20"))
        if price_in <= 0 or price_out <= 0:
            raise ValueError("bad_price")
        price_in_micros = int((price_in * 1_000_000).to_integral_value(rounding=ROUND_HALF_UP))
        price_out_micros = int((price_out * 1_000_000).to_integral_value(rounding=ROUND_HALF_UP))
        if price_in_micros <= 0 or price_out_micros <= 0:
            raise ValueError("bad_price")
        stt_rate = _env_decimal(env, "LORO_EGRESS_STT_USD_PER_MIN", "bad_rate",
                                Decimal("0.0043"))
        tts_rate = _env_decimal(env, "LORO_EGRESS_TTS_USD_PER_KCHAR", "bad_rate",
                                Decimal("0.030"))
        if stt_rate <= 0 or tts_rate <= 0:
            raise ValueError("bad_rate")
        stt_micros = int((stt_rate * 1_000_000).to_integral_value(rounding=ROUND_HALF_UP))
        tts_micros = int((tts_rate * 1_000).to_integral_value(rounding=ROUND_HALF_UP))
        if stt_micros <= 0 or tts_micros <= 0:
            raise ValueError("bad_rate")
        path = env.get("LORO_EGRESS_BUDGET_LEDGER") or DEFAULT_BUDGET_LEDGER
        if not isinstance(path, str) or not path.strip():
            raise ValueError("bad_budget_ledger")
        return cls(
            cap_micros=cap_micros, window=window, path=path,
            price_in_micros_per_m=price_in_micros,
            price_out_micros_per_m=price_out_micros,
            max_input_tokens=_env_int(env, "LORO_EGRESS_MAX_INPUT_TOKENS",
                                      DEFAULT_MAX_INPUT_TOKENS),
            max_output_tokens=_env_int(env, "LORO_EGRESS_MAX_OUTPUT_TOKENS",
                                       DEFAULT_MAX_OUTPUT_TOKENS),
            stt_micros_per_min=stt_micros,
            tts_micros_per_char=tts_micros,
        )

    @classmethod
    def from_env_or_default(cls, env):
        """Env-configured ledger when LORO_EGRESS_BUDGET_USD is set, else a bounded
        in-memory default. Production entrypoints call ``from_env`` directly and refuse
        to start without the config; this keeps library/test construction bounded."""
        if not (env.get("LORO_EGRESS_BUDGET_USD") or "").strip():
            return cls(cap_micros=DEFAULT_BUDGET_CAP_MICROS)
        return cls.from_env(env)

    def window_key(self, ts=None):
        moment = datetime.fromtimestamp(self.clock() if ts is None else ts, timezone.utc)
        if self.window == "hour":
            return moment.strftime("%Y-%m-%dT%H")
        if self.window == "day":
            return moment.strftime("%Y-%m-%d")
        return moment.strftime("%Y-%m")

    def estimate(self, payload):
        """Worst-case reservation for one request; returns (wire copy, micros)."""
        wire = dict(payload)
        requested = []
        for field in ("max_tokens", "max_completion_tokens"):
            if field in payload:
                value = payload[field]
                if type(value) is not int or value <= 0:
                    raise Refused("invalid_max_tokens")
                if value > self.max_output_tokens:
                    raise Refused("output_cap_refused")
                requested.append(value)
        if not requested:
            wire["max_tokens"] = self.max_output_tokens
            requested = [self.max_output_tokens]
        output_tokens = max(requested)
        prompt_bits = {key: payload[key] for key in
                       ("messages", "tools", "tool_choice", "response_format") if key in payload}
        try:
            chars = len(json.dumps(prompt_bits, ensure_ascii=False, separators=(",", ":"),
                                   allow_nan=False))
        except (TypeError, ValueError):
            raise Refused("invalid_request_json") from None
        input_tokens = max(1, (chars + 2) // 3)
        if input_tokens > self.max_input_tokens:
            raise Refused("input_cap_refused")
        micros = (_tokens_cost(input_tokens, self.price_in_micros_per_m)
                  + _tokens_cost(output_tokens, self.price_out_micros_per_m))
        return wire, micros

    def stt_micros(self, seconds):
        """Worst-case STT reservation for `seconds` of audio, rounded up to the micro."""
        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
            raise Refused("bad_audio_seconds")
        value = Decimal(str(seconds))
        if not value.is_finite() or value < 0:
            raise Refused("bad_audio_seconds")
        return int((value * self.stt_micros_per_min / Decimal(60)).to_integral_value(
            rounding=ROUND_CEILING))

    def tts_micros(self, chars):
        """Exact TTS reservation for `chars` of text (one upstream attempt)."""
        if type(chars) is not int or chars < 0:
            raise Refused("bad_tts_chars")
        return chars * self.tts_micros_per_char

    def _fresh_state(self, key):
        return {"window": key, "cap_micros": self.cap_micros, "spent_micros": 0,
                "by_kind": {kind: 0 for kind in BUDGET_KINDS}}

    def reserve(self, micros, kind="model"):
        if type(micros) is not int or micros < 0:
            raise Refused("budget_unavailable")
        if kind not in BUDGET_KINDS:
            raise ValueError("bad_budget_kind")
        key = self.window_key()
        with self._thread_lock:
            if self.path is None:
                state = self._advance(dict(self._memory), key)
                self._charge(state, micros, kind)
                self._memory = state
            else:
                with self._flock():
                    state = self._advance(self._read_state(), key)
                    self._charge(state, micros, kind)
                    self._write_state(state)
        return Reservation(micros, key, kind)

    def _charge(self, state, micros, kind):
        if state["spent_micros"] + micros > self.cap_micros:
            raise Refused("budget_exhausted")
        state["spent_micros"] += micros
        state["by_kind"][kind] += micros

    def release(self, reservation):
        if not isinstance(reservation, Reservation):
            return
        self._refund(reservation, reservation.amount_micros)

    def settle(self, reservation, actual_micros):
        """Refund the unused part of a worst-case reservation once the actual is known.

        An actual at or above the reservation changes nothing (fail closed: never
        under-charge); an invalid actual also changes nothing (the charge is kept).
        """
        if not isinstance(reservation, Reservation):
            return
        if type(actual_micros) is not int or actual_micros < 0:
            return
        if actual_micros >= reservation.amount_micros:
            return
        self._refund(reservation, reservation.amount_micros - actual_micros)

    def _refund(self, reservation, amount):
        if reservation.amount_micros <= 0 or amount <= 0:
            return
        kind = reservation.kind if reservation.kind in BUDGET_KINDS else "model"
        try:
            key = self.window_key()
            with self._thread_lock:
                if self.path is None:
                    state = self._advance(dict(self._memory), key)
                    if state["window"] != reservation.window:
                        return
                    self._reduce(state, kind, amount)
                    self._memory = state
                else:
                    with self._flock():
                        state = self._advance(self._read_state(), key)
                        if state["window"] != reservation.window:
                            return
                        self._reduce(state, kind, amount)
                        self._write_state(state)
        except Exception:
            pass  # An unrefunded reservation is fail-closed; it never enables a forward.

    @staticmethod
    def _reduce(state, kind, amount):
        cut = min(amount, state["spent_micros"], state["by_kind"][kind])
        state["spent_micros"] -= cut
        state["by_kind"][kind] -= cut

    def spent_micros(self):
        key = self.window_key()
        with self._thread_lock:
            if self.path is None:
                return self._advance(dict(self._memory), key)["spent_micros"]
            with self._flock():
                return self._advance(self._read_state(), key)["spent_micros"]

    def spent_by_kind(self):
        key = self.window_key()
        with self._thread_lock:
            if self.path is None:
                state = self._advance(dict(self._memory), key)
            else:
                with self._flock():
                    state = self._advance(self._read_state(), key)
        return dict(state["by_kind"])

    def preflight(self):
        if self.path is None:
            return
        directory = os.path.dirname(os.path.abspath(self.path))
        if not os.path.isdir(directory) or not os.access(directory, os.W_OK | os.X_OK):
            raise ValueError("bad_budget_ledger")
        try:
            fd = os.open(self.path + ".lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            os.close(fd)
        except OSError:
            raise ValueError("bad_budget_ledger") from None
        with self._thread_lock:
            try:
                with self._flock():
                    if os.path.exists(self.path):
                        self._advance(self._read_state(), self.window_key())
            except Refused:
                raise ValueError("bad_budget_ledger") from None

    def _advance(self, state, key):
        stored = state.get("window")
        spent = state.get("spent_micros")
        if type(spent) is not int or spent < 0:
            raise Refused("budget_unavailable")
        if stored is None:
            return self._fresh_state(key)
        if not isinstance(stored, str):
            raise Refused("budget_unavailable")
        if stored > key:
            raise Refused("budget_unavailable")  # clock moved backwards or corrupt window
        if stored < key:
            return self._fresh_state(key)
        if state.get("cap_micros") != self.cap_micros:
            raise Refused("budget_cap_mismatch")
        by_kind = state.get("by_kind")
        if (not isinstance(by_kind, dict) or set(by_kind) != set(BUDGET_KINDS)
                or any(type(value) is not int or value < 0 for value in by_kind.values())
                or sum(by_kind.values()) != spent):
            raise Refused("budget_unavailable")
        return {"window": stored, "cap_micros": self.cap_micros, "spent_micros": spent,
                "by_kind": dict(by_kind)}

    @contextmanager
    def _flock(self):
        try:
            fd = os.open(self.path + ".lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        except OSError:
            raise Refused("budget_unavailable") from None
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)

    def _read_state(self):
        try:
            with open(self.path, encoding="utf-8") as fh:
                raw = fh.read(65537)
        except FileNotFoundError:
            return self._fresh_state(None)
        except OSError:
            raise Refused("budget_unavailable") from None
        if len(raw) > 65536:
            raise Refused("budget_unavailable")
        try:
            state = _json_loads(raw)
        except (ValueError, UnicodeError):
            raise Refused("budget_unavailable") from None
        if not isinstance(state, dict):
            raise Refused("budget_unavailable")
        if set(state) == {"window", "spent_micros"}:  # legacy model-only ledger
            spent = state.get("spent_micros")
            if type(spent) is not int or spent < 0:
                raise Refused("budget_unavailable")
            return self._advance({"window": state.get("window"), "cap_micros": self.cap_micros,
                                  "spent_micros": spent,
                                  "by_kind": {"model": spent, "stt": 0, "tts": 0,
                                              "background": 0}}, self.window_key())
        if set(state) != {"window", "cap_micros", "spent_micros", "by_kind"}:
            raise Refused("budget_unavailable")
        return state

    def _write_state(self, state):
        directory = os.path.dirname(os.path.abspath(self.path))
        raw = json.dumps(state, sort_keys=True, separators=(",", ":")).encode("utf-8")
        temporary = self.path + ".tmp." + str(os.getpid())
        try:
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        except OSError:
            raise Refused("budget_unavailable") from None
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
            dir_fd = os.open(directory, os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            raise Refused("budget_unavailable") from None
        finally:
            try:
                os.unlink(temporary)
            except OSError:
                pass


class EgressProxy:
    def __init__(self, metadata, forward, budget):
        if not isinstance(budget, EgressBudget):
            raise TypeError("egress_budget_required")
        self.metadata = metadata
        self.forward = forward
        self.budget = budget

    def open(self, tier, payload):
        if tier not in MODEL_TIERS or payload.get("model") not in MODEL_TIERS[tier]:
            raise Refused("model_not_allowed")
        allowed_fields = {
            "model", "messages", "tools", "tool_choice", "parallel_tool_calls",
            "stream", "stream_options", "temperature", "top_p", "top_k", "min_p",
            "frequency_penalty", "presence_penalty", "repetition_penalty",
            "max_tokens", "max_completion_tokens", "stop", "seed", "response_format",
            "reasoning", "reasoning_effort", "include_reasoning", "logprobs", "top_logprobs",
        }
        if set(payload) - allowed_fields:
            raise Refused("unsupported_request_field")
        # Aggregate budget first: refused before ANY upstream request (metadata included).
        try:
            wire_payload, micros = self.budget.estimate(payload)
            reservation = self.budget.reserve(micros)
        except Refused:
            raise
        except Exception:
            raise Refused("budget_unavailable") from None
        try:
            detail, zdr = self.metadata(payload["model"])
            data = detail["data"]
            if data["id"] != payload["model"]:
                raise Refused("model_metadata_mismatch")
            eligible = []
            tags = [endpoint["tag"] for endpoint in data["endpoints"]]
            if len(tags) != len(set(tags)):
                raise Refused("ambiguous_endpoint")
            for endpoint in data["endpoints"]:
                tag = endpoint["tag"]
                matches = [row for row in zdr["data"]
                           if row.get("model_id") == payload["model"] and row.get("tag") == tag]
                if (isinstance(tag, str) and tag and type(endpoint["status"]) is int
                        and endpoint["status"] == 0 and len(matches) == 1
                        and matches[0].get("safety_retention") is False):
                    eligible.append(tag)
            if not eligible:
                raise Refused("no_eligible_endpoint")
            wire = dict(wire_payload)
            wire["provider"] = {
                "only": [sorted(eligible)[0]], "allow_fallbacks": False, "zdr": True,
                "data_collection": "deny", "require_parameters": True,
            }
        except Refused:
            self.budget.release(reservation)
            raise
        except Exception:
            self.budget.release(reservation)
            raise Refused("policy_unavailable") from None
        return self.forward(wire)


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_json_key")
        result[key] = value
    return result


def _invalid_constant(value):
    raise ValueError("non_finite_json")


def _json_loads(raw):
    return json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_invalid_constant)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class OpenRouterTransport:
    """Fixed TLS destination; never forwards caller auth, proxies or redirects."""

    def __init__(self, api_key, opener=None):
        if not api_key:
            raise ValueError("missing_upstream_key")
        self.api_key = api_key
        self.opener = opener if opener is not None else build_opener(ProxyHandler({}), NoRedirect())

    def _open(self, request, timeout):
        try:
            return self.opener.open(request, timeout=timeout)
        except HTTPError as error:
            error.close()
            raise RuntimeError("upstream_unavailable") from None

    def _metadata_get(self, path):
        request = Request(OPENROUTER_BASE + path, headers={
            "Accept": "application/json", "Cache-Control": "no-cache",
            "User-Agent": "Loro-egress/1.0",
        })
        with self._open(request, timeout=10) as response:
            if response.status != 200:
                raise Refused("metadata_unavailable")
            raw = response.read(MAX_METADATA + 1)
            if len(raw) > MAX_METADATA:
                raise Refused("metadata_too_large")
            return _json_loads(raw)

    def metadata(self, model):
        # Fresh for every request: no disk snapshot or failed-refresh grace period.
        if not any(model in models for models in MODEL_TIERS.values()):
            raise Refused("model_not_allowed")
        return (self._metadata_get("models/" + model + "/endpoints"),
                self._metadata_get("endpoints/zdr"))

    def forward(self, wire):
        request = Request(OPENROUTER_BASE + "chat/completions",
                          data=json.dumps(wire, allow_nan=False).encode("utf-8"),
                          headers={"Authorization": "Bearer " + self.api_key,
                                   "Content-Type": "application/json", "Accept-Encoding": "identity"},
                          method="POST")
        return self._open(request, timeout=30)


def make_server(core, tokens, port=8643):
    """Bind IPv4 loopback only. Tokens confer a tier, never a person/profile."""
    if (set(tokens) != set(MODEL_TIERS)
            or any(not isinstance(token, str) or len(token) < 32 or not token.isascii()
                   or not token.isprintable() or " " in token for token in tokens.values())
            or len(set(tokens.values())) != len(MODEL_TIERS)):
        raise ValueError("distinct_tier_tokens_required")
    tokens = dict(tokens)

    class Handler(BaseHTTPRequestHandler):
        # HTTP/1.0 close-delimits streamed bytes without buffering or fake [DONE].
        timeout = 10

        def log_message(self, format, *args):
            pass  # No paths, request bodies, headers, tokens or exception strings.

        def _error(self, status, code):
            raw = json.dumps({"error": {"code": code, "message": code,
                                        "type": "egress_error"}}).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            self.wfile.write(raw)

        def do_POST(self):
            response_started = False
            try:
                tier = next((name for name in MODEL_TIERS
                             if self.path == "/" + name + "/v1/chat/completions"), None)
                if tier is None:
                    self._error(404, "unknown_route")
                    return
                authorization = self.headers.get_all("Authorization", [])
                if (len(authorization) != 1 or not hmac.compare_digest(
                        authorization[0].encode(), ("Bearer " + tokens[tier]).encode())):
                    self._error(401, "unauthorized_tier")
                    return
                lengths = self.headers.get_all("Content-Length", [])
                if (self.headers.get_all("Transfer-Encoding") or len(lengths) != 1
                        or not lengths[0].isascii() or not lengths[0].isdigit()
                        or not 0 < int(lengths[0]) <= MAX_BODY
                        or self.headers.get_content_type() != "application/json"
                        or self.headers.get_all("Content-Encoding")):
                    self._error(400, "invalid_request_framing")
                    return
                raw = self.rfile.read(int(lengths[0]))
                if len(raw) != int(lengths[0]):
                    self._error(400, "incomplete_request")
                    return
                try:
                    payload = _json_loads(raw)
                    if not isinstance(payload, dict):
                        raise ValueError("object_required")
                except (ValueError, UnicodeError):
                    self._error(400, "invalid_json")
                    return
                try:
                    upstream = core.open(tier, payload)
                except Refused:
                    self._error(403, "policy_refused")
                    return
                with upstream:
                    if upstream.status != 200:
                        self._error(502, "upstream_unavailable")
                        return
                    content_type = upstream.headers.get("Content-Type", "").split(";")[0].strip()
                    if content_type not in ("application/json", "text/event-stream"):
                        self._error(502, "invalid_upstream_response")
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", content_type)
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    response_started = True
                    while chunk := upstream.read1(65536):
                        self.wfile.write(chunk)
                        self.wfile.flush()
            except Exception:
                if not response_started:
                    self._error(502, "egress_unavailable")
                # A midstream failure closes without fabricating successful completion.
            finally:
                self.close_connection = True

    class LoopbackServer(ThreadingHTTPServer):
        daemon_threads = True

        def handle_error(self, request, client_address):
            pass  # Suppress default raw traceback logging on disconnect/errors.

    return LoopbackServer(("127.0.0.1", port), Handler)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8643)
    args = parser.parse_args(argv)
    try:
        transport = OpenRouterTransport(os.environ.get("OPENROUTER_API_KEY"))
        budget = EgressBudget.from_env(os.environ)
        budget.preflight()
        server = make_server(EgressProxy(transport.metadata, transport.forward, budget), {
            "voice": os.environ.get("LORO_EGRESS_VOICE_TOKEN"),
            "text": os.environ.get("LORO_EGRESS_TEXT_TOKEN"),
        }, port=args.port)
    except (ValueError, OSError):
        parser.exit(2, "Egress startup refused: check provider credentials, budget config and loopback port.\n")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
