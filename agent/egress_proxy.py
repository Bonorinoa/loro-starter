# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. See the repository LICENSE.
# Experimental standalone component. Not a unified Hermes runtime.
"""Fail-closed loopback egress boundary for experimental standalone use.

Not a unified Hermes runtime. Model slugs are an inherited allowlist, not an
availability or endpoint-certification guarantee. No model/provider retries,
persisted requests, or inference on import/startup. Production credentials are
read only by main(), from the process environment, and are not read by the
offline tests or demo.
"""
import argparse
import hmac
import json
import os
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


class Refused(Exception):
    """A local policy refusal, never a successful model completion."""


class EgressProxy:
    def __init__(self, metadata, forward):
        self.metadata = metadata
        self.forward = forward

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
            wire = dict(payload)
            wire["provider"] = {
                "only": [sorted(eligible)[0]], "allow_fallbacks": False, "zdr": True,
                "data_collection": "deny", "require_parameters": True,
            }
        except Refused:
            raise
        except Exception:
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
        server = make_server(EgressProxy(transport.metadata, transport.forward), {
            "voice": os.environ.get("LORO_EGRESS_VOICE_TOKEN"),
            "text": os.environ.get("LORO_EGRESS_TEXT_TOKEN"),
        }, port=args.port)
    except (ValueError, OSError):
        parser.exit(2, "Egress startup refused: check VPS credentials and loopback port.\n")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
