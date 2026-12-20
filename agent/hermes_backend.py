# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. See the repository LICENSE.
# Experimental standalone component. Not a unified Hermes runtime.
"""Authenticated turn admission in front of the unmodified Hermes profile API.

No legacy AgentLoop and no model/tool loop lives here. Only trusted adapters call
turn()/turn_stream(); the HTTP factory authenticates profile AND tier before
calling them.

Streaming: the injected `send(profile, wire, headers)` stays the one-shot transport
(``(completion, effective_session)``).  An optional `send_stream(profile, wire,
headers)` emits, in order, ``{"type": "delta", "text": ...}`` events and one final
``{"type": "done", "finish": "stop"|..., "session": ..., "usage": ...}``.  A turn
that streams still runs the same shell, lease, single-in-flight and idempotency
rules as `turn()`; the only difference is that content deltas are yielded while
the runner is still producing, so a caller can speak the first clause early.
"""
import hashlib
import json
import re
import time
import urllib.error
import urllib.request
import uuid

from journal_checkpoint import genesis_for
from turn_shell import EventLog, PrivacyFlag, State, Surface, TurnShell
from typed_memory import MemoryRefused


class BackendRefused(RuntimeError):
    def __init__(self, code, status=409):
        super().__init__(code)
        self.code, self.status = code, status


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A loopback runner must never redirect the request elsewhere."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_PROFILE_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
MAX_RUNNER_BODY = 2 * 1024 * 1024


class HermesRunnerTransport:
    """Stdlib loopback transport to the real Hermes profile API.

    `base_url` is the runner's loopback origin (e.g. ``http://127.0.0.1:8642``);
    the request goes to ``/p/<profile>/v1/chat/completions``.  The runner supplies
    its configured harness model (the Loro tier alias in ``wire["model"]`` is not a
    provider model id), so only ``model`` = ``self.model`` is sent.  Non-streaming
    `send` returns ``(completion, effective_session)``; `stream` requests SSE and
    yields the delta/done event contract above.  Never follows environment proxies
    or redirects, and never puts response text into exception messages.
    """

    def __init__(self, *, base_url, api_key, model="hermes-agent", timeout=120.0, opener=None):
        from urllib.parse import urlparse

        parsed = urlparse(base_url.rstrip("/"))
        if parsed.scheme != "http" or parsed.hostname not in _LOOPBACK_HOSTS:
            raise ValueError("runner_transport_loopback_only")
        if not isinstance(api_key, str) or not api_key:
            raise ValueError("missing_runner_key")
        if not isinstance(model, str) or not model:
            raise ValueError("missing_runner_model")
        self.base_url = base_url.rstrip("/")
        self._api_key = api_key
        self.model = model
        self.timeout = timeout
        self._opener = opener if opener is not None else urllib.request.build_opener(
            urllib.request.ProxyHandler({}), _NoRedirect())

    def url(self, profile):
        if not isinstance(profile, str) or not _PROFILE_RE.fullmatch(profile):
            raise RuntimeError("runner_route_refused")
        return f"{self.base_url}/p/{profile}/v1/chat/completions"

    def _request(self, profile, wire, headers, *, stream):
        body = json.dumps({"model": self.model, "messages": list(wire["messages"]),
                           "stream": stream}, allow_nan=False).encode("utf-8")
        hdrs = {"Authorization": "Bearer " + self._api_key,
                "Content-Type": "application/json",
                "Accept": "text/event-stream, application/json" if stream else "application/json"}
        for name in ("X-Hermes-Session-Id", "X-Hermes-Session-Key", "Idempotency-Key"):
            value = headers.get(name)
            if isinstance(value, str) and value:
                hdrs[name] = value
        return urllib.request.Request(self.url(profile), data=body, headers=hdrs, method="POST")

    def _open(self, request):
        try:
            return self._opener.open(request, timeout=self.timeout)
        except urllib.error.HTTPError as error:
            error.close()
            raise RuntimeError(f"runner_http_{error.code}") from None
        except (urllib.error.URLError, OSError):
            raise RuntimeError("runner_unavailable") from None

    def send(self, profile, wire, headers):
        with self._open(self._request(profile, wire, headers, stream=False)) as response:
            raw = response.read(MAX_RUNNER_BODY + 1)
            if response.status != 200 or len(raw) > MAX_RUNNER_BODY:
                raise RuntimeError(f"runner_http_{response.status}")
            session = response.headers.get("X-Hermes-Session-Id") or None
        return json.loads(raw), session

    def stream(self, profile, wire, headers):
        response = self._open(self._request(profile, wire, headers, stream=True))
        try:
            if response.status != 200:
                raise RuntimeError(f"runner_http_{response.status}")
            content_type = (response.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            session = response.headers.get("X-Hermes-Session-Id") or None
            if content_type == "text/event-stream":
                finish, usage = None, None
                for raw_line in response:
                    line = raw_line.decode("utf-8", "replace").strip()
                    if not line or line.startswith(":") or not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        frame = json.loads(data)
                    except ValueError:
                        continue
                    choices = frame.get("choices") if isinstance(frame, dict) else None
                    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
                        continue
                    choice = choices[0]
                    if isinstance(choice.get("finish_reason"), str) and choice["finish_reason"]:
                        finish = choice["finish_reason"]
                    if isinstance(frame.get("usage"), dict):
                        usage = frame["usage"]
                    delta = choice.get("delta") if isinstance(choice.get("delta"), dict) else {}
                    text = delta.get("content")
                    if isinstance(text, str) and text:
                        yield {"type": "delta", "text": text}
                yield {"type": "done", "finish": finish, "session": session, "usage": usage}
            else:
                # The runner answered with one JSON envelope despite stream:true.
                raw = response.read(MAX_RUNNER_BODY + 1)
                if len(raw) > MAX_RUNNER_BODY:
                    raise RuntimeError("runner_oversize")
                obj = json.loads(raw)
                try:
                    choice = obj["choices"][0]
                    text = choice["message"]["content"]
                    finish = choice.get("finish_reason")
                except (KeyError, IndexError, TypeError):
                    raise RuntimeError("runner_invalid") from None
                if isinstance(text, str) and text:
                    yield {"type": "delta", "text": text}
                yield {"type": "done", "finish": finish if isinstance(finish, str) else None,
                       "session": session,
                       "usage": obj.get("usage") if isinstance(obj.get("usage"), dict) else None}
        finally:
            try:
                response.close()
            except Exception:
                pass


class HermesBackend:
    def __init__(self, stores, *, send, cloud_consent, send_stream=None):
        self.stores = dict(stores)
        self.send = send
        self.send_stream = send_stream
        self.cloud_consent = dict(cloud_consent)
        for store in self.stores.values():
            with store.connect() as db:
                db.executescript('''
                    CREATE TABLE IF NOT EXISTS requests(
                        principal TEXT NOT NULL, client_key TEXT NOT NULL,
                        digest TEXT NOT NULL, turn_id TEXT NOT NULL, result TEXT,
                        PRIMARY KEY(principal,client_key));
                    CREATE TABLE IF NOT EXISTS conversations(
                        id TEXT PRIMARY KEY, principal TEXT NOT NULL, tier TEXT NOT NULL,
                        session_id TEXT NOT NULL);
                ''')

    @staticmethod
    def _id(value):
        return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{32}", value) is not None

    def turn(self, profile, tier, payload, idempotency_key):
        """Whole-turn result: same envelope as before, consuming the streaming path."""
        result = None
        for kind, value in self._turn_events(profile, tier, payload, idempotency_key):
            if kind == "result":
                result = value
        if result is None:
            raise BackendRefused("backend_incomplete", 502)
        return result

    def turn_stream(self, profile, tier, payload, idempotency_key):
        """Iterator of ("delta", text) events ending in ("result", result)."""
        return self._turn_events(profile, tier, payload, idempotency_key)

    def _turn_events(self, profile, tier, payload, idempotency_key):
        if profile not in self.stores or tier not in {"voice", "text"}:
            raise BackendRefused("route_refused", 404)
        # ``stream`` is an accepted client hint (a streaming client asks for it); it
        # selects turn_stream(), never a different admission or model policy.
        if (not isinstance(payload, dict)
                or set(payload) - {"messages", "privacy_flag", "conversation_id", "stream"}
                or ("stream" in payload and not isinstance(payload["stream"], bool))
                or not self._id(idempotency_key)):
            raise BackendRefused("request_refused", 400)
        if payload.get("privacy_flag") != "standard" or self.cloud_consent.get(profile) is not True:
            raise BackendRefused("private_processing_required", 403)
        messages = payload.get("messages")
        if (not isinstance(messages, list) or len(messages) != 1 or not isinstance(messages[0], dict)
                or set(messages[0]) != {"role", "content"} or messages[0]["role"] != "user"
                or not isinstance(messages[0]["content"], str) or not 0 < len(messages[0]["content"]) <= 8192):
            raise BackendRefused("request_refused", 400)
        digest = hashlib.sha256(json.dumps([tier, payload], sort_keys=True).encode()).hexdigest()
        store = self.stores[profile]
        if store.has_active_turn():
            raise BackendRefused("turn_in_flight")
        journal = store.home / "data/events.jsonl"
        shell = TurnShell(EventLog(journal, genesis=genesis_for(journal)))
        transport = None
        try:
            replay = None
            with store.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                prior = db.execute("SELECT * FROM requests WHERE principal=? AND client_key=?",
                                   (store.principal, idempotency_key)).fetchone()
                if prior:
                    if prior["digest"] != digest or prior["result"] is None:
                        raise BackendRefused("unknown_execution")
                    replay = json.loads(prior["result"])
                else:
                    conversation = payload.get("conversation_id")
                    session_id = uuid.uuid4().hex
                    if conversation is not None:
                        if not self._id(conversation):
                            raise BackendRefused("conversation_refused", 404)
                        row = db.execute("SELECT * FROM conversations WHERE id=? AND principal=? AND tier=?",
                                         (conversation, store.principal, tier)).fetchone()
                        if row is None:
                            raise BackendRefused("conversation_refused", 404)
                        session_id = row["session_id"]
                    else:
                        conversation = uuid.uuid4().hex
                        db.execute("INSERT INTO conversations VALUES (?,?,?,?)",
                                   (conversation, store.principal, tier, session_id))
                    generation = shell.start_turn(Surface.TEXT if tier == "text" else Surface.VOICE,
                                                  privacy_flag=PrivacyFlag.STANDARD)
                    shell.transition(State.GATED, generation)
                    # TurnShell owns this random id, never a client string/PII.
                    turn_id = shell._turn_id
                    db.execute("INSERT INTO requests VALUES (?,?,?,?,NULL)",
                               (store.principal, idempotency_key, digest, turn_id))
            if replay is not None:
                content = replay["completion"]["choices"][0]["message"]["content"]
                if isinstance(content, str) and content:
                    yield ("delta", content)
                yield ("result", replay)
                return
            shell.transition(State.ADMITTED, generation)
            try:
                store.admit(turn_id, turn_id, time.monotonic() + 12)
            except MemoryRefused:
                # Lost a race with another foreground turn for this principal.
                raise BackendRefused("turn_in_flight") from None
            shell.transition(State.THINKING, generation)
            wire = {"model": "loro-" + tier, "messages": messages,
                    "stream": self.send_stream is not None}
            headers = {"Idempotency-Key": turn_id, "X-Hermes-Session-Key": turn_id,
                       "X-Hermes-Session-Id": session_id}
            shell.guard(generation)
            if self.send_stream is None:
                response, effective_session = self.send(profile, {**wire, "stream": False}, headers)
                shell.guard(generation)
                if (response["choices"][0]["finish_reason"] != "stop"
                        or not isinstance(response["choices"][0]["message"]["content"], str)):
                    raise BackendRefused("backend_incomplete", 502)
                text = response["choices"][0]["message"]["content"]
                if text:
                    yield ("delta", text)
            else:
                parts = []
                finish, usage, effective_session = None, None, None
                transport = self.send_stream(profile, wire, headers)
                for event in transport:
                    shell.guard(generation)
                    kind = event.get("type") if isinstance(event, dict) else None
                    if kind == "delta":
                        text = event.get("text")
                        if not isinstance(text, str) or not text:
                            raise BackendRefused("backend_incomplete", 502)
                        parts.append(text)
                        yield ("delta", text)
                    elif kind == "done":
                        finish = event.get("finish")
                        effective_session = event.get("session") or effective_session
                        usage = event.get("usage")
                        break
                    else:
                        raise BackendRefused("backend_incomplete", 502)
                shell.guard(generation)
                if finish != "stop":
                    raise BackendRefused("backend_incomplete", 502)
                response = {"choices": [{"message": {"role": "assistant", "content": "".join(parts)},
                                         "finish_reason": "stop"}]}
                if isinstance(usage, dict):
                    response["usage"] = usage
            shell.transition(State.VERIFYING, generation)
            result = {"turn_id": turn_id, "conversation_id": conversation,
                      "status": "completed", "completion": response}
            with shell._lock:
                shell.guard(generation)
                with store.connect() as db:
                    db.execute("UPDATE conversations SET session_id=? WHERE id=? AND principal=?",
                               (effective_session or session_id, conversation, store.principal))
                    db.execute("UPDATE requests SET result=? WHERE principal=? AND client_key=?",
                               (json.dumps(result), store.principal, idempotency_key))
                if tier == "voice":
                    shell.transition(State.SPEAKING, generation)
                shell.end_turn(generation)
            yield ("result", result)
        finally:
            if transport is not None:
                close = getattr(transport, "close", None)
                if close is not None:
                    try:
                        close()
                    except Exception:
                        pass
            if shell._turn_id:
                store.revoke(shell._turn_id)
            shell.close()
