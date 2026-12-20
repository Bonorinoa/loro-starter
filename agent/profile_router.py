# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. See the repository LICENSE.
# Experimental standalone component. Not a unified Hermes runtime.
"""Experimental standalone profile seam. Not a unified Hermes runtime.

Only trusted adapters call context()/voice()/telegram(), AFTER authenticating the
principal. A profile name or a client-supplied header is never authentication.
The profile set is the validated values of the trusted identity map, or an
explicit profiles argument that must cover those values. It is not a fixed roster.
EgressProxy is the sole model boundary; supply its trusted transport at assembly.
Profile capabilities are in-process, not OS or process isolation.
"""
from __future__ import annotations

from dataclasses import dataclass
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import stat
import threading
from typing import Protocol
import uuid

from egress_proxy import EgressProxy, VOICE_MODELS, TEXT_MODELS
from journal_checkpoint import genesis_for
from turn_shell import EventLog, PrivacyFlag, State, Surface, TurnShell



_PROFILE_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")


def _valid_profile(name):
    """One relative path component. Rejects separators, traversal, and non-ASCII."""
    return isinstance(name, str) and _PROFILE_NAME.fullmatch(name) is not None


def _resolve_profiles(identities, profiles):
    """Return (identity map, profile set). Fail closed before any filesystem use."""
    if identities is None:
        raise ValueError("empty_identities")
    try:
        mapping = dict(identities)
    except (TypeError, ValueError):
        raise ValueError("invalid_identities") from None
    if not mapping:
        raise ValueError("empty_identities")
    derived = set()
    for value in mapping.values():
        if not _valid_profile(value):
            raise ValueError("invalid_profile")
        derived.add(value)
    if len({name.casefold() for name in derived}) != len(derived):
        raise ValueError("ambiguous_profiles")
    if profiles is None:
        return mapping, frozenset(derived)
    if isinstance(profiles, (str, bytes)) or not isinstance(profiles, (set, frozenset, list, tuple)):
        raise ValueError("invalid_profiles")
    if len(profiles) == 0:
        raise ValueError("empty_profiles")
    try:
        chosen = set(profiles)
    except TypeError:
        raise ValueError("invalid_profiles") from None
    if any(not _valid_profile(name) for name in chosen):
        raise ValueError("invalid_profile")
    if len({name.casefold() for name in chosen}) != len(chosen):
        raise ValueError("ambiguous_profiles")
    if not derived <= chosen:
        raise ValueError("identity_outside_profiles")
    return mapping, frozenset(chosen)



class BackendUnavailable(RuntimeError):
    """Fail-closed error with no provider/input/credential text."""


class IsolationError(PermissionError):
    """Unsafe storage refused; paths and stored text are not exposed in errors."""


class FamilyReadHook(Protocol):
    """Future consent-aware aggregate boundary. No implementation is registered.

    A later owner-approved implementation must authorize each source profile;
    it must NOT relax ProfileContext's single-profile authorization check.
    """
    def read_shared_memory(self, requester: ProfileContext) -> list[str]: ...


@dataclass(frozen=True, eq=False)
class ProfileContext:
    """Opaque in-process capability, never deserialized from a user request."""
    _router: ProfileRouter
    _profile: str

    @property
    def profile(self):
        return self._profile

    @property
    def memory_file(self):
        self._router._authorize(self)
        return self._router._root / self.profile / "memory.json"

    def read_memory(self, *, profile=None):
        self._router._authorize(self, profile)
        with self._router._locks[self.profile]:
            return self._router._read(self.profile, "memory.json", [])

    def remember(self, text, *, profile=None):
        self._router._authorize(self, profile)
        self._router._text(text)
        with self._router._locks[self.profile]:
            values = self.read_memory()
            values.append(text)
            self._router._write(self.profile, "memory.json", values)

    def read_session(self, session="default", *, profile=None):
        self._router._authorize(self, profile)
        self._router._session(session)
        with self._router._locks[self.profile]:
            return self._router._read(self.profile, "sessions.json", {}).get(session, [])

    def read_events(self, *, profile=None):
        self._router._authorize(self, profile)
        with self._router._locks[self.profile]:
            path = self._router._root / self.profile / "events.jsonl"
            self._router._raw(self.profile, "events.jsonl")
            EventLog(path, genesis=genesis_for(path)).verify()
            raw = self._router._raw(self.profile, "events.jsonl")
            if raw is None:
                raise IsolationError("missing_journal")
            return [json.loads(line) for line in raw.splitlines()]

    def read_shared_memory(self):
        self._router._authorize(self)
        raise PermissionError("shared_family_disabled")

    def call_tool(self, name, arguments, *, profile=None):
        self._router._authorize(self, profile)
        if name not in self._router._tool_scopes[self.profile] or not isinstance(arguments, dict):
            raise PermissionError("tool_refused")
        # No caller-selected profile/path, arbitrary callbacks or general file tools.
        if name == "memory_read" and not arguments:
            return self.read_memory()
        if name == "session_read" and not set(arguments) - {"session"}:
            return self.read_session(arguments.get("session", "default"))
        raise PermissionError("tool_arguments_refused")


class ProfileRouter:
    """One shared namespace per validated profile, independent of ingress surface."""

    def __init__(self, root, *, proxy, identities=None, shared_family_enabled=False,
                 tool_scopes=None, profiles=None):
        if shared_family_enabled is not False:
            raise NotImplementedError("shared_family_not_implemented")
        if not isinstance(proxy, EgressProxy):
            raise TypeError("egress_proxy_required")
        mapping, chosen = _resolve_profiles(identities, profiles)
        self._root = Path(root).absolute()
        if self._root.resolve() != self._root:
            raise IsolationError("unsafe_storage")
        self._root.mkdir(exist_ok=True, mode=0o700)
        self._check_stat(self._root.lstat(), directory=True)
        self._root_identity = self._inode(self._root.lstat())
        self._identities = mapping
        self._proxy = proxy
        # Resolved set, not a fixed roster. Names were validated before any mkdir.
        self._locks = {p: threading.RLock() for p in chosen}
        self._request_lock = threading.Lock()
        self._pending = {p: False for p in self._locks}
        scopes = tool_scopes if tool_scopes is not None else {p: {"memory_read"} for p in self._locks}
        if set(scopes) != set(self._locks) or any(
                set(scope) - {"memory_read", "session_read"} for scope in scopes.values()):
            raise ValueError("invalid_tool_scopes")
        self._tool_scopes = {p: frozenset(scopes[p]) for p in self._locks}
        for profile in self._locks:
            path = self._root / profile
            path.mkdir(exist_ok=True, mode=0o700)
            self._check_stat(path.lstat(), directory=True)
        self._dir_identities = {p: self._inode((self._root / p).lstat()) for p in self._locks}

        self._contexts = {p: ProfileContext(self, p) for p in self._locks}

    @property
    def shared_family_enabled(self):
        return False  # A mutable runtime flag must not create shared authority.

    def _authorize(self, context, target=None):
        if (self._contexts.get(context.profile) is not context
                or target is not None and target != context.profile):
            raise PermissionError("profile_refused")

    def context(self, surface, principal):
        profile = self._identities.get((surface, principal))
        if profile not in self._locks:
            raise PermissionError("identity_refused")
        return self._contexts[profile]

    @staticmethod
    def _inode(info):
        return info.st_dev, info.st_ino

    @staticmethod
    def _check_stat(info, *, directory=False):
        if (info.st_uid != os.getuid() or info.st_mode & 0o077
                or not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode))
                or not directory and info.st_nlink != 1):
            raise IsolationError("unsafe_storage")

    @contextmanager
    def _directory(self, profile):
        root_fd = folder_fd = None
        try:
            root_fd = os.open(self._root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            self._check_stat(os.fstat(root_fd), directory=True)
            if self._inode(os.fstat(root_fd)) != self._root_identity:
                raise IsolationError("unsafe_storage")
            folder_fd = os.open(profile, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root_fd)
            self._check_stat(os.fstat(folder_fd), directory=True)
            if self._inode(os.fstat(folder_fd)) != self._dir_identities[profile]:
                raise IsolationError("unsafe_storage")
            yield folder_fd
        except OSError:
            raise IsolationError("unsafe_storage") from None
        finally:
            if folder_fd is not None:
                os.close(folder_fd)
            if root_fd is not None:
                os.close(root_fd)

    def _raw(self, profile, name):
        with self._directory(profile) as folder_fd:
            try:
                fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder_fd)
            except FileNotFoundError:
                return None
            with os.fdopen(fd, "rb") as stream:
                self._check_stat(os.fstat(stream.fileno()))
                raw = stream.read(2 * 1024 * 1024 + 1)
                if len(raw) > 2 * 1024 * 1024:
                    raise IsolationError("storage_limit")
                return raw

    def _read(self, profile, name, default):
        raw = self._raw(profile, name)
        if raw is None:
            return default
        try:
            value = json.loads(raw)
            if name == "memory.json":
                if not isinstance(value, list):
                    raise ValueError("invalid_memory")
                for item in value:
                    self._text(item)
            elif name == "sessions.json":
                if not isinstance(value, dict):
                    raise ValueError("invalid_sessions")
                for session, messages in value.items():
                    self._session(session)
                    if not isinstance(messages, list):
                        raise ValueError("invalid_session")
                    for item in messages:
                        if (not isinstance(item, dict) or set(item) != {"role", "content"}
                                or item["role"] not in {"user", "assistant"}):
                            raise ValueError("invalid_message")
                        self._text(item["content"])
            return value
        except (ValueError, TypeError):
            raise IsolationError("invalid_storage") from None

    @staticmethod
    def _text(text):
        if not isinstance(text, str) or not 0 < len(text) <= 32768:
            raise ValueError("invalid_text")
        text.encode("utf-8")

    @staticmethod
    def _session(session):
        if not isinstance(session, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", session):
            raise ValueError("invalid_session")

    def _write(self, profile, name, value):
        self._raw(profile, name)  # Refuse aliases rather than silently replacing them.
        raw = json.dumps(value, allow_nan=False).encode()
        if len(raw) > 2 * 1024 * 1024:
            raise IsolationError("storage_limit")
        with self._directory(profile) as folder_fd:
            temporary = ".write-" + uuid.uuid4().hex
            try:
                fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                             0o600, dir_fd=folder_fd)
                with os.fdopen(fd, "wb") as stream:
                    stream.write(raw)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, name, src_dir_fd=folder_fd, dst_dir_fd=folder_fd)
                os.fsync(folder_fd)
            finally:
                try:
                    os.unlink(temporary, dir_fd=folder_fd)
                except FileNotFoundError:
                    pass

    def voice(self, principal, text, *, session="default", privacy_flag=PrivacyFlag.UNKNOWN):
        return self._turn(self.context("voice", principal), Surface.VOICE, text, session, privacy_flag)

    def telegram(self, principal, text, *, session="default", privacy_flag=PrivacyFlag.UNKNOWN):
        return self._turn(self.context("telegram", principal), Surface.TEXT, text, session, privacy_flag)

    def _tools(self, context):
        return [{"type": "function", "function": {
            "name": name, "description": "Read only the authenticated profile's " + name,
            "parameters": {"type": "object", "additionalProperties": False,
                           "properties": {"session": {"type": "string"}} if name == "session_read" else {}}
        }} for name in sorted(self._tool_scopes[context.profile])]

    def _request(self, context, shell, generation, tier, payload):
        # A blocking transport cannot hold the caller past the independent shell
        # deadline. Its worker may only return bytes, never write state/use tools.
        # Keep at most one outstanding worker per profile, even after timeout.
        profile = context.profile
        payload = json.loads(json.dumps(payload, allow_nan=False))
        with self._request_lock:
            if self._pending[profile]:
                raise BackendUnavailable("backend_busy")
            self._pending[profile] = True
        done = threading.Event()
        result = []
        proxy = self._proxy

        def guarded_metadata(model):
            shell.guard(generation)
            result = proxy.metadata(model)
            shell.guard(generation)
            return result

        def guarded_forward(wire):
            shell.guard(generation)  # Fence again after metadata, before inference.
            return proxy.forward(wire)

        guarded_proxy = EgressProxy(guarded_metadata, guarded_forward, proxy.budget)

        def run():
            try:
                with guarded_proxy.open(tier, payload) as response:
                    if response.status != 200:
                        raise BackendUnavailable("backend_unavailable")
                    raw = response.read(2 * 1024 * 1024 + 1)
                    if len(raw) > 2 * 1024 * 1024:
                        raise BackendUnavailable("completion_limit")
                    result.append(json.loads(raw)["choices"][0]["message"])
            except Exception:
                pass  # Never forward provider exception text to logs/caller.
            finally:
                with self._request_lock:
                    self._pending[profile] = False
                done.set()

        threading.Thread(target=run, daemon=True).start()
        while not done.wait(0.01):
            shell.guard(generation)
        shell.guard(generation)
        if not result:
            raise BackendUnavailable("backend_unavailable")
        return result[0]

    def _complete(self, context, shell, generation, tier, model, messages):
        while True:
            shell.guard(generation)
            payload = {"model": model, "messages": messages, "stream": False,
                       "tools": self._tools(context)}
            message = self._request(context, shell, generation, tier, payload)
            shell.guard(generation)
            calls = message.get("tool_calls")
            if not calls:
                answer = message["content"]
                self._text(answer)
                return answer
            messages.append({"role": "assistant", "content": None, "tool_calls": calls})
            for call in calls:
                shell.transition(State.TOOL_WAIT, generation)  # Enforces four-hop bound.
                shell.guard(generation)
                result = context.call_tool(call["function"]["name"], json.loads(call["function"]["arguments"]))
                shell.guard(generation)
                messages.append({"role": "tool", "tool_call_id": call["id"], "content": json.dumps(result)})
                shell.transition(State.THINKING, generation)

    def _turn(self, context, surface, text, session, privacy_flag):
        self._authorize(context)
        # Trusted adapter attests the ENTIRE payload: memory, history and input.
        # No classifier or local backend exists here; unknown/private/PII stop.
        if privacy_flag is not PrivacyFlag.STANDARD:
            raise PermissionError("cloud_privacy_refused")
        self._text(text)
        self._session(session)
        with self._locks[context.profile]:
            self._raw(context.profile, "events.jsonl")
            journal = self._root / context.profile / "events.jsonl"
            shell = TurnShell(EventLog(journal, genesis=genesis_for(journal)))
            try:
                generation = shell.start_turn(surface, privacy_flag=privacy_flag)
                for state in (State.GATED, State.ADMITTED, State.THINKING):
                    shell.transition(state, generation)
                history = context.read_session(session)
                messages = [{"role": "system", "content": json.dumps(context.read_memory())}]
                messages += history + [{"role": "user", "content": text}]
                tier = "voice" if surface is Surface.VOICE else "text"
                model = VOICE_MODELS[0] if surface is Surface.VOICE else TEXT_MODELS[0]
                answer = self._complete(context, shell, generation, tier, model, messages)
                shell.transition(State.VERIFYING, generation)
                # Upstream exposes guard(), not an atomic commit primitive. Hold
                # its existing RLock at the local commit boundary so a watchdog
                # cannot invalidate the captured generation between check/write.
                # This private API dependency is covered by integration tests.
                with shell._lock:
                    shell.guard(generation)
                    sessions = self._read(context.profile, "sessions.json", {})
                    sessions[session] = history + [{"role": "user", "content": text},
                                                    {"role": "assistant", "content": answer}]
                    self._write(context.profile, "sessions.json", sessions)
                    if surface is Surface.VOICE:
                        shell.transition(State.SPEAKING, generation)
                    shell.end_turn(generation)
                return answer
            except Exception:
                raise BackendUnavailable("backend_unavailable") from None
            finally:
                shell.close()
