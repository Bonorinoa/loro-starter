# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. See the repository LICENSE.
# Experimental standalone component. Not a unified Hermes runtime.
"""Cohere Transcribe 2.0 Nano through a loopback llama-server.

Select with STT_BACKEND=llama; the speech factory resolves make_stt by convention.
No model download, process launch, health probe, network call or paid fallback at
construction. The server side owns the model and projector files.

Config: STT_LLAMA_URL (default http://127.0.0.1:8181), STT_LLAMA_FFMPEG
(default ffmpeg), STT_LLAMA_TIMEOUT_S (default 60). Invalid settings raise before
startup. Every clip is decoded to 16kHz mono PCM, length-checked and energy-gated
before HTTP. Empty text is returned as a no_speech result.

Requires ``httpx`` (the only third-party dependency in this repository).
"""
from __future__ import annotations

import asyncio
import io
import math
import re
import shutil
import struct
import subprocess
import wave
from typing import Mapping

import httpx

from speech import STTBackend

DEFAULT_URL = "http://127.0.0.1:8181"
_URL_RE = re.compile(r"http://(127\.0\.0\.1|\[::1\])(?::([0-9]{1,5}))?/?")


MAX_CLIP_S = 30
SAMPLE_RATE = 16000
MAX_FRAMES = MAX_CLIP_S * SAMPLE_RATE
MAX_UPLOAD_BYTES = 2 * 1024 * 1024


def _read_pcm(wav: bytes) -> bytes:
    with wave.open(io.BytesIO(wav), "rb") as w:
        if (w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getcomptype()) != (1, 2, SAMPLE_RATE, "NONE"):
            raise ValueError("expected_16khz_mono_pcm_wav")
        pcm = w.readframes(MAX_FRAMES + 1)
    if len(pcm) > MAX_FRAMES * 2:
        raise ValueError("clip_too_long")
    if not pcm or len(pcm) % 2:
        raise ValueError("empty_or_invalid_pcm")
    return pcm


def transcode_to_wav(audio: bytes, *, ffmpeg: str = "ffmpeg") -> bytes:
    """Decode every input, bounded at 30s + one sample; reject, never transcribe a truncation.

    Only stdin/stdout protocols are allowed: media cannot open local files or URLs.
    Rebuild the WAV header because ffmpeg's piped output uses unknown frame counts.
    """
    if not audio or len(audio) > MAX_UPLOAD_BYTES:
        raise ValueError("empty_or_oversized_audio")
    args = [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-xerror",
            "-protocol_whitelist", "pipe", "-threads", "1", "-i", "pipe:0",
            "-map", "0:a:0", "-vn", "-sn", "-dn", "-threads", "1",
            "-t", f"{(MAX_FRAMES + 1) / SAMPLE_RATE:.7f}", "-ac", "1",
            "-ar", str(SAMPLE_RATE), "-c:a", "pcm_s16le", "-f", "wav", "pipe:1"]
    try:
        result = subprocess.run(args, input=audio, capture_output=True, check=True, timeout=10)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("audio_transcode_failed") from exc
    pcm = _read_pcm(result.stdout)
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setparams((1, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
        w.writeframes(pcm)
    return out.getvalue()


def has_speech_energy(wav: bytes) -> bool:
    """Conservative silence gate, not a learned speech/non-speech classifier.

    Require >=60ms of 20ms frames above -55 dBFS AC RMS (ignore DC offset).
    This rejects silence/quantization noise/isolated clicks, not arbitrary background
    noise. Keep thresholds fixed until the committed speech-set gate is re-run.
    """
    pcm = _read_pcm(wav)
    frame_samples = SAMPLE_RATE // 50
    active_frames = 0
    threshold_squared = (32768 * 10 ** (-55 / 20)) ** 2
    for start in range(0, len(pcm) - frame_samples * 2 + 1, frame_samples * 2):
        samples = struct.unpack_from(f"<{frame_samples}h", pcm, start)
        mean = sum(samples) / frame_samples
        energy = sum(s * s for s in samples) / frame_samples - mean * mean
        if energy > threshold_squared:
            active_frames += 1
            if active_frames >= 3:
                return True
    return False


class LlamaSTT(STTBackend):
    name = "llama"
    paid = False  # self-hosted: no per-minute API spend

    def __init__(self, url=DEFAULT_URL, *, ffmpeg="ffmpeg", timeout_s=60.0,
                 client: httpx.AsyncClient | None = None):
        match = _URL_RE.fullmatch(url)
        if not match or not 1 <= int(match[2] or 80) <= 65535:
            raise ValueError("STT_LLAMA_URL must be an http literal-loopback origin")
        timeout_s = float(timeout_s)
        if not math.isfinite(timeout_s) or not 0 < timeout_s <= 180:
            raise ValueError("STT_LLAMA_TIMEOUT_S must be finite and in (0, 180]")
        executable = shutil.which(ffmpeg)
        if not executable:
            raise ValueError("STT_LLAMA_FFMPEG must name an installed executable")
        self.url = url.rstrip("/")
        self.ffmpeg = executable
        self.timeout_s = timeout_s
        self._owns_client = client is None
        # Do not send private audio through HTTP(S)_PROXY / ALL_PROXY.
        self._client = client if client is not None else httpx.AsyncClient(
            http2=False, trust_env=False, follow_redirects=False, timeout=timeout_s)

    async def transcribe(self, audio: bytes, mime: str) -> tuple[str, dict]:
        # MIME is advisory: sniff/decode bytes even if a caller mislabels them.
        wav = await asyncio.to_thread(transcode_to_wav, audio, ffmpeg=self.ffmpeg)
        duration_s = len(_read_pcm(wav)) / (SAMPLE_RATE * 2)
        meta = {"backend": self.name, "duration_s": duration_s}
        if not has_speech_energy(wav):
            return "", {**meta, "reason": "no_speech"}
        response = await self._client.post(
            self.url + "/v1/audio/transcriptions",
            data={"model": "cohere-transcribe-2.0-nano", "language": "", "response_format": "json"},
            files={"file": ("clip.wav", wav, "audio/wav")},
            timeout=self.timeout_s, follow_redirects=False)
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict) or not isinstance(payload.get("text"), str):
            raise ValueError("invalid_llama_transcription_response")
        text = payload["text"].strip()
        return text, {**meta, "reason": "ok" if text else "no_speech"}

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()


def make_stt(env: Mapping[str, str]) -> LlamaSTT:
    return LlamaSTT(env.get("STT_LLAMA_URL", DEFAULT_URL),
                    ffmpeg=env.get("STT_LLAMA_FFMPEG", "ffmpeg"),
                    timeout_s=env.get("STT_LLAMA_TIMEOUT_S", "60"))
