# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. See the repository LICENSE.
# Experimental standalone component. Not a unified Hermes runtime.
"""Authenticated per-profile HTTP admission in front of HermesBackend.

Binds IPv4 loopback only. A bearer token confers exactly one ``(profile, tier)``
route; the path, body and headers never select a different profile. No model call
is made here: HermesBackend forwards to a loopback Hermes profile API, whose
provider ``base_url`` points at the loopback egress proxy.

The profile set is the set of the backend's store keys. Tokens are supplied by
the caller and validated at startup; this module ships no credentials.
"""
from __future__ import annotations

import hmac
import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from hermes_backend import BackendRefused

MAX_BODY = 2 * 1024 * 1024
TIERS = ("voice", "text")
ROUTE = re.compile(r"^/p/(?P<profile>[a-z][a-z0-9_-]{0,31})/v1/chat/completions$")


def _invalid_constant(value):
    raise ValueError("non_finite_json")


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_json_key")
        result[key] = value
    return result


def _json_loads(raw):
    return json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_invalid_constant)


def make_server(backend, tokens, port=8644):
    """Bind IPv4 loopback only. ``tokens`` is ``{profile: {tier: token}}``.

    The required profile set is ``set(backend.stores)``. Every profile needs
    exactly one ``voice`` and one ``text`` token, all at least 32 printable
    ASCII characters and pairwise distinct.
    """
    profiles = set(backend.stores)
    if not profiles or set(tokens) != profiles:
        raise ValueError("distinct_profile_tier_tokens_required")
    seen = set()
    normalized = {}
    for profile, tiers in tokens.items():
        if not isinstance(tiers, dict) or set(tiers) != set(TIERS):
            raise ValueError("distinct_profile_tier_tokens_required")
        normalized[profile] = {}
        for tier, token in tiers.items():
            if (not isinstance(token, str) or len(token) < 32 or not token.isascii()
                    or not token.isprintable() or " " in token or token in seen):
                raise ValueError("distinct_profile_tier_tokens_required")
            seen.add(token)
            normalized[profile][tier] = token

    class Handler(BaseHTTPRequestHandler):
        # HTTP/1.0 close-delimits every response; no chunking, no keep-alive.
        timeout = 30

        def log_message(self, format, *args):
            pass  # No paths, bodies, headers, tokens or exception strings.

        def _send_json(self, status, payload):
            raw = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            self.wfile.write(raw)

        def _error(self, status, code):
            self._send_json(status, {"error": {"code": code, "message": code,
                                               "type": "backend_error"}})

        def _parse(self):
            match = ROUTE.match(self.path)
            if match is None or match.group("profile") not in normalized:
                self._error(404, "unknown_route")
                return None
            profile = match.group("profile")
            tier = None
            authorization = self.headers.get_all("Authorization", [])
            if len(authorization) == 1:
                presented = authorization[0].encode()
                for name, token in normalized[profile].items():
                    if hmac.compare_digest(presented, ("Bearer " + token).encode()):
                        tier = name
                        break
            if tier is None:
                self._error(401, "unauthorized_route")
                return None
            lengths = self.headers.get_all("Content-Length", [])
            if (self.headers.get_all("Transfer-Encoding") or len(lengths) != 1
                    or not lengths[0].isascii() or not lengths[0].isdigit()
                    or not 0 < int(lengths[0]) <= MAX_BODY
                    or self.headers.get_content_type() != "application/json"
                    or self.headers.get_all("Content-Encoding")):
                self._error(400, "invalid_request_framing")
                return None
            keys = self.headers.get_all("Idempotency-Key", [])
            if len(keys) != 1:
                self._error(400, "idempotency_key_required")
                return None
            raw = self.rfile.read(int(lengths[0]))
            if len(raw) != int(lengths[0]):
                self._error(400, "incomplete_request")
                return None
            try:
                payload = _json_loads(raw)
                if not isinstance(payload, dict):
                    raise ValueError("object_required")
            except (ValueError, UnicodeError):
                self._error(400, "invalid_json")
                return None
            return profile, tier, payload, keys[0]

        def _write_sse(self, payload):
            self.wfile.write(b"data: " + json.dumps(payload).encode("utf-8") + b"\n\n")
            self.wfile.flush()

        def _send_event_stream(self, profile, tier, payload, idempotency_key):
            """Relay HermesBackend.turn_stream as close-delimited HTTP/1.0 SSE.

            The first event is pulled before the 200 status line so admission
            refusals keep their JSON status codes. A terminal `finish_reason: stop`
            frame plus `[DONE]` is written only when the backend yielded a result;
            any mid-stream failure ends with `finish_reason: error`, never a fake stop.
            """
            events = backend.turn_stream(profile, tier, payload, idempotency_key)
            try:
                try:
                    first = next(events)
                except StopIteration:
                    self._error(502, "backend_incomplete")
                    return
                except BackendRefused as error:
                    self._error(error.status, error.code)
                    return
                except Exception:
                    self._error(502, "backend_unavailable")
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True
                result = None
                event = first
                while True:
                    kind, value = event
                    if kind == "delta":
                        if not isinstance(value, str) or not value:
                            raise BackendRefused("backend_incomplete", 502)
                        self._write_sse({"choices": [{"index": 0, "delta": {"content": value},
                                                      "finish_reason": None}]})
                    elif kind == "result":
                        if not isinstance(value, dict):
                            raise BackendRefused("backend_incomplete", 502)
                        result = value
                    else:
                        raise BackendRefused("backend_incomplete", 502)
                    try:
                        event = next(events)
                    except StopIteration:
                        break
                if result is None:
                    raise BackendRefused("backend_incomplete", 502)
                meta = {k: result[k] for k in ("turn_id", "conversation_id")
                        if isinstance(result.get(k), str)}
                if meta:
                    self._write_sse({"loro": meta})
                self._write_sse({"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]})
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass  # client went away; finally closes the generator and revokes the turn
            except Exception:
                try:
                    self._write_sse({"choices": [{"index": 0, "delta": {},
                                                  "finish_reason": "error"}]})
                    self.wfile.write(b"data: [DONE]\n\n")
                    self.wfile.flush()
                except Exception:
                    pass
            finally:
                close = getattr(events, "close", None)
                if close is not None:
                    try:
                        close()
                    except Exception:
                        pass

        def do_POST(self):
            request = self._parse()
            if request is None:
                return  # _parse already answered with an error.
            profile, tier, payload, idempotency_key = request
            if payload.get("stream") is True:
                self._send_event_stream(profile, tier, payload, idempotency_key)
                return
            try:
                result = backend.turn(profile, tier, payload, idempotency_key)
            except BackendRefused as error:
                self._error(error.status, error.code)
                return
            except Exception:
                self._error(502, "backend_unavailable")
                return
            self._send_json(200, result)

    class LoopbackServer(ThreadingHTTPServer):
        daemon_threads = True

        def handle_error(self, request, client_address):
            pass  # Suppress default raw traceback logging on disconnect/errors.

    return LoopbackServer(("127.0.0.1", port), Handler)
