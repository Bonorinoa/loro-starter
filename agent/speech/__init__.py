# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. See the repository LICENSE.
# Experimental standalone component. Not a unified Hermes runtime.
"""Pluggable speech backends: two tiny interfaces and a fail-closed factory.

Nothing in this package talks to the network unless a backend's own method is
called.

    STTBackend.transcribe(audio: bytes, mime: str) -> (text, meta)
    TTSBackend.synthesize(text) -> async iterator of audio chunks; TTSBackend.mime

Backend selection is by env name, resolved by convention so a new backend never
has to edit this file:

    STT_BACKEND=llama   -> module speech.llama,   function make_stt(env)

Only the local llama-server STT backend is published here. A missing or
malformed name raises ValueError (fail closed: nothing falls back to a paid or
a broken backend).
"""
from __future__ import annotations

import importlib
import os
import re
from typing import AsyncIterator, Mapping

DEFAULT_BACKEND = "llama"
_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,40}$")


class STTBackend:
    """Prerecorded speech-to-text: one clip in, one transcript out."""

    name = "base"
    paid = True  # paid per audio minute; free local backends override to False

    async def transcribe(self, audio: bytes, mime: str) -> tuple[str, dict]:
        """Return (text, meta). meta carries at least {"backend", "duration_s"} when known."""
        raise NotImplementedError

    async def aclose(self) -> None:
        return None


class TTSBackend:
    """Text-to-speech: text in, an async stream of encoded audio chunks out."""

    name = "base"
    paid = True  # paid per character; free local backends override to False
    mime = "audio/mpeg"

    def synthesize(self, text: str) -> AsyncIterator[bytes]:
        raise NotImplementedError

    def voice_for(self, lang: str) -> str | None:
        """Optional per-turn voice for a detected language; None keeps the configured voice."""
        return None

    async def aclose(self) -> None:
        return None


def _resolve(kind: str, env: Mapping[str, str]):
    var = "STT_BACKEND" if kind == "stt" else "TTS_BACKEND"
    name = (env.get(var) or DEFAULT_BACKEND).strip().lower()
    if not _NAME_RE.match(name):
        raise ValueError(f"{var}={name!r} is not a valid backend name")
    try:
        mod = importlib.import_module(f"speech.{name}")
    except ModuleNotFoundError as exc:
        raise ValueError(f"{var}={name!r}: no module speech.{name}") from exc
    factory = getattr(mod, f"make_{kind}", None)
    if factory is None:
        raise ValueError(f"{var}={name!r}: speech.{name} has no make_{kind}()")
    return factory(env)


def make_stt(env: Mapping[str, str] | None = None) -> STTBackend:
    return _resolve("stt", os.environ if env is None else env)


def make_tts(env: Mapping[str, str] | None = None) -> TTSBackend:
    return _resolve("tts", os.environ if env is None else env)
