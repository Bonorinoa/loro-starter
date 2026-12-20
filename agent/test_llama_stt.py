# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. See the repository LICENSE.
# Experimental standalone component. Not a unified Hermes runtime.
"""Offline implementation tests: no model downloads or live inference."""
import asyncio
import io
import math
import shutil
import struct
import subprocess
import unittest
import wave
from unittest.mock import patch

import httpx
import speech


def wav_clip(seconds=0.2, amplitude=2000, rate=16000):
    pcm = (b"\0\0" * round(seconds * rate) if amplitude == 0 else
           b"".join(struct.pack("<h", int(amplitude * math.sin(2 * math.pi * 440 * i / rate)))
                    for i in range(round(seconds * rate))))
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        w.writeframes(pcm)
    return out.getvalue()


class FactoryTest(unittest.TestCase):
    def test_llama_resolves_without_deepgram_key(self):
        backend = speech.make_stt({"STT_BACKEND": "llama"})
        self.assertEqual(backend.name, "llama")
        asyncio.run(backend.aclose())

    def test_bad_llama_config_fails_closed(self):
        for key, value in [
            ("STT_LLAMA_URL", "https://example.com"),
            ("STT_LLAMA_URL", "http://localhost:8181"),
            ("STT_LLAMA_URL", "http://127.0.0.1:8181/elsewhere"),
            ("STT_LLAMA_URL", "http://user:pass@127.0.0.1:8181"),
            ("STT_LLAMA_URL", "http://127.0.0.1:8181?next=outside"),
            ("STT_LLAMA_URL", ""),
            ("STT_LLAMA_TIMEOUT_S", "nan"),
            ("STT_LLAMA_TIMEOUT_S", "inf"),
            ("STT_LLAMA_TIMEOUT_S", "0"),
            ("STT_LLAMA_TIMEOUT_S", "181"),
            ("STT_LLAMA_TIMEOUT_S", "bad"),
            ("STT_LLAMA_FFMPEG", "/not/an/executable"),
        ]:
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                speech.make_stt({"STT_BACKEND": "llama", key: value})


class TranscodeTest(unittest.TestCase):
    def test_browser_containers_become_16khz_mono_pcm_wav(self):
        from speech.llama import transcode_to_wav
        for container, codec in [("webm", "libopus"), ("mp4", "aac")]:
            with self.subTest(container=container):
                args = [shutil.which("ffmpeg"), "-v", "error", "-i", "pipe:0",
                        "-ac", "2", "-ar", "48000", "-c:a", codec, "-f", container]
                if container == "mp4":
                    args += ["-movflags", "frag_keyframe+empty_moov"]
                encoded = subprocess.run(args + ["pipe:1"], input=wav_clip(),
                                         capture_output=True, check=True, timeout=10).stdout
                result = transcode_to_wav(encoded)
                with wave.open(io.BytesIO(result)) as w:
                    self.assertEqual((w.getnchannels(), w.getsampwidth(), w.getframerate()),
                                     (1, 2, 16000))
                    self.assertGreater(w.getnframes(), 2000)
                    self.assertLess(w.getnframes(), 4000)
                    self.assertEqual(len(w.readframes(w.getnframes())), 2 * w.getnframes())

    def test_decode_rejects_long_audio_instead_of_silently_truncating(self):
        from speech.llama import transcode_to_wav
        for seconds in (30.01, 30 + 1 / 16000):
            with self.subTest(seconds=seconds), self.assertRaisesRegex(ValueError, "clip_too_long"):
                transcode_to_wav(wav_clip(seconds, amplitude=0))
        with wave.open(io.BytesIO(transcode_to_wav(wav_clip(30, amplitude=0)))) as w:
            self.assertEqual(w.getnframes(), 480000)

    def test_decode_rejects_empty_or_corrupt_audio(self):
        from speech.llama import transcode_to_wav
        for audio in (b"", b"not an audio container"):
            with self.subTest(audio=audio), self.assertRaises(ValueError):
                transcode_to_wav(audio)


class EnergyGateTest(unittest.TestCase):
    def test_gate_rejects_silence_near_silence_and_clicks_not_short_speech(self):
        from speech.llama import has_speech_energy
        self.assertFalse(has_speech_energy(wav_clip(3, amplitude=0)))
        self.assertFalse(has_speech_energy(wav_clip(3, amplitude=2)))
        self.assertFalse(has_speech_energy(wav_clip(3, amplitude=50)))
        self.assertFalse(has_speech_energy(wav_clip(0.02, amplitude=20000)))
        self.assertTrue(has_speech_energy(wav_clip(0.1, amplitude=200)))
        self.assertTrue(has_speech_energy(wav_clip(3)))


class BackendTest(unittest.IsolatedAsyncioTestCase):
    async def test_transcode_and_gate_precede_the_loopback_request(self):
        from speech.llama import LlamaSTT
        requests = []

        def handler(request):
            requests.append(request)
            self.assertEqual(str(request.url), "http://127.0.0.1:8181/v1/audio/transcriptions")
            self.assertIn(b'filename="clip.wav"', request.content)
            self.assertIn(b"Content-Type: audio/wav", request.content)
            self.assertIn(b"RIFF", request.content)
            return httpx.Response(200, json={"text": "  A real transcript.  "})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            backend = LlamaSTT(client=client)
            text, meta = await backend.transcribe(wav_clip(3, amplitude=0), "audio/webm")
            self.assertEqual(text, "")
            self.assertEqual(meta["reason"], "no_speech")
            self.assertEqual(meta["duration_s"], 3)
            self.assertEqual(requests, [])
            with self.assertRaisesRegex(ValueError, "clip_too_long"):
                await backend.transcribe(wav_clip(30.01, amplitude=0), "audio/wav")
            self.assertEqual(requests, [])
            text, meta = await backend.transcribe(wav_clip(), "audio/wav")
            self.assertEqual(text, "A real transcript.")
            self.assertEqual(meta["backend"], "llama")
            self.assertAlmostEqual(meta["duration_s"], 0.2)
            self.assertEqual(len(requests), 1)
            # A supplied client remains owned by the caller.
            await backend.aclose()
            self.assertFalse(client.is_closed)

    async def test_http_redirect_errors_and_bad_payloads_never_fall_back(self):
        from speech.llama import LlamaSTT
        responses = [httpx.Response(307, headers={"Location": "https://example.com"}),
                     httpx.Response(500), httpx.Response(200, json={}),
                     httpx.Response(200, json={"text": 4}),
                     httpx.Response(200, text="not json")]
        for response in responses:
            requests = []

            def handler(request):
                requests.append(request)
                return response

            async with httpx.AsyncClient(transport=httpx.MockTransport(handler),
                                         follow_redirects=True) as client:
                backend = LlamaSTT(client=client)
                with self.assertRaises((ValueError, httpx.HTTPStatusError)):
                    await backend.transcribe(wav_clip(), "audio/wav")
                self.assertEqual(len(requests), 1)


if __name__ == "__main__":
    unittest.main()
