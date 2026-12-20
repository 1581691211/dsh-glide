"""Voice capture and HTTP tests. All audio comes from fake or dry-run recorders."""

import ctypes
import io
import json
import os
import struct
import threading
import unittest
import wave
from concurrent.futures import ThreadPoolExecutor
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import Mock, patch

from companion.server import CompanionServer
from companion.visuals import render_pill
from companion.voice import (VoiceBusy, VoiceEngine, VoiceIdle, WaveInRecorder,
                             WHDR_DONE, pcm_rms, pcm_to_wav)
from test_companion import request


PCM = struct.pack("<hhhh", 16384, -16384, 16384, -16384)
WAV = pcm_to_wav(PCM)


class FakeRecorder:
    def __init__(self):
        self.level = 0.0
        self.recording = False
        self.cancellations = 0

    def start(self):
        self.recording = True
        self.level = 0.5

    def stop(self):
        self.recording = False
        self.level = 0.0
        return WAV

    def cancel(self):
        self.recording = False
        self.level = 0.0
        self.cancellations += 1


class FakeWinMM:
    """Return one completed buffer and another partial buffer on stop."""

    def __init__(self):
        self.queued = []
        self.prepared = []
        self.closed = False

    def waveInOpen(self, handle, device, format, callback, instance, flags):
        handle._obj.value = 1
        self.format = format._obj
        return 0

    def waveInPrepareHeader(self, handle, header, size):
        self.prepared.append(header._obj)
        return 0

    def waveInAddBuffer(self, handle, header, size):
        header = header._obj
        header.flags &= ~WHDR_DONE
        self.queued.append(header)
        return 0

    def _complete(self, pcm):
        header = self.queued.pop(0)
        ctypes.memmove(header.data, pcm, len(pcm))
        header.recorded = len(pcm)
        header.flags |= WHDR_DONE

    def waveInStart(self, handle):
        self._complete(PCM)
        return 0

    def waveInStop(self, handle):
        self._complete(PCM[:2])
        return 0

    def waveInReset(self, handle):
        while self.queued:
            self._complete(b"")
        return 0

    def waveInUnprepareHeader(self, handle, header, size):
        self.prepared.remove(header._obj)
        return 0

    def waveInClose(self, handle):
        self.closed = True
        return 0


class RecorderTests(unittest.TestCase):
    def test_pcm_wav_and_rms(self):
        self.assertEqual(pcm_rms(PCM), 0.5)
        self.assertEqual(pcm_rms(b""), 0.0)
        self.assertEqual(pcm_rms(struct.pack("<h", -32768)), 1.0)
        with wave.open(io.BytesIO(WAV), "rb") as audio:
            self.assertEqual((audio.getframerate(), audio.getsampwidth(), audio.getnchannels()),
                             (16000, 2, 1))
            self.assertEqual(audio.readframes(4), PCM)

    def test_winmm_worker_level_and_partial_buffer_cleanup(self):
        winmm = FakeWinMM()
        heard = threading.Event()
        levels = []

        def on_level(level):
            levels.append(level)
            if level > 0:
                heard.set()

        recorder = WaveInRecorder(on_level=on_level)
        with patch("companion.voice._load_winmm", return_value=winmm):
            recorder.start()
            self.addCleanup(recorder.cancel)
            self.assertTrue(heard.wait(2))
            self.assertEqual(recorder.level, 0.5)
            wav = recorder.stop()
        with wave.open(io.BytesIO(wav), "rb") as audio:
            self.assertEqual(audio.readframes(5), PCM + PCM[:2])
        self.assertEqual(winmm.format.sample_rate, 16000)
        self.assertEqual(winmm.format.bits, 16)
        self.assertEqual(levels[-1], 0.0)
        self.assertEqual(winmm.prepared, [])
        self.assertTrue(winmm.closed)

    def test_dry_run_never_loads_winmm(self):
        with patch("companion.voice._load_winmm", side_effect=AssertionError("real microphone")):
            recorder = WaveInRecorder(dry_run=True)
            recorder.start()
            with wave.open(io.BytesIO(recorder.stop()), "rb") as audio:
                self.assertEqual(audio.getframerate(), 16000)
            recorder.start()
            recorder.cancel()
            self.assertEqual(recorder.level, 0.0)


class EngineTests(unittest.TestCase):
    def test_dry_run_takes_priority_over_http(self):
        with patch.dict(os.environ, {"GLIDE_STT_URL": "http://unused.invalid"}), \
                patch("companion.voice.urllib.request.urlopen", side_effect=AssertionError("network")):
            engine = VoiceEngine(dry_run=True, recorder=FakeRecorder())
            engine.start()
            self.assertEqual(engine.stop()["text"], "[dry-run voice transcript]")
            self.assertEqual(engine.status()["engine"], "dry-run")

    def test_injected_transcriber_priority_and_state(self):
        calls = []
        recorder = FakeRecorder()

        def transcribe(wav, language):
            calls.append((wav, language))
            return "hello"

        with patch.dict(os.environ, {"GLIDE_STT_URL": "http://unused.invalid"}), \
                patch("companion.voice._load_winmm", side_effect=AssertionError("real microphone")):
            engine = VoiceEngine(dry_run=True, recorder=recorder, transcriber=transcribe)
            with self.assertRaises(VoiceIdle):
                engine.stop()
            engine.start("en")
            self.assertTrue(engine.status()["recording"])
            self.assertEqual(engine.status()["level"], 0.5)
            with self.assertRaises(VoiceBusy):
                engine.start()
            self.assertEqual(engine.stop(), {"text": "hello", "duration_ms": 0, "engine": "injected"})
            self.assertEqual(calls, [(WAV, "en")])
            self.assertFalse(engine.status()["recording"])
            engine.start()
            engine.cancel()
            with self.assertRaises(VoiceIdle):
                engine.stop()
            self.assertFalse(recorder.recording)
            self.assertEqual(recorder.cancellations, 1)

    def test_http_transcriber_posts_openai_multipart(self):
        received = {}

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                received["path"] = self.path
                received["authorization"] = self.headers.get("Authorization")
                raw = self.rfile.read(int(self.headers["Content-Length"]))
                envelope = (f'Content-Type: {self.headers["Content-Type"]}\r\n\r\n'.encode() + raw)
                parts = BytesParser(policy=policy.default).parsebytes(envelope)
                received["parts"] = {part.get_param("name", header="content-disposition"):
                                     part.get_payload(decode=True) for part in parts.iter_parts()}
                body = json.dumps({"text": "你好"}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                with patch.dict(os.environ, {"GLIDE_STT_URL": f"http://127.0.0.1:{server.server_port}/v1/audio/transcriptions",
                                             "GLIDE_STT_API_KEY": "test", "GLIDE_STT_MODEL": "whisper-1"}):
                    engine = VoiceEngine(recorder=FakeRecorder())
                    engine.start("zh")
                    self.assertEqual(engine.stop()["text"], "你好")
                    self.assertEqual(engine.status()["engine"], "http")
            finally:
                server.shutdown()
                thread.join()
        self.assertEqual(received["path"], "/v1/audio/transcriptions")
        self.assertEqual(received["authorization"], "Bearer test")
        self.assertEqual(received["parts"], {"model": b"whisper-1", "language": b"zh", "file": WAV})

    def test_local_model_is_lazy_and_unavailable_error_recovers(self):
        with patch.dict(os.environ, {"GLIDE_STT_URL": "", "GLIDE_WHISPER_MODEL": "missing-test"}), \
                patch.dict("sys.modules", {"faster_whisper": None}):
            engine = VoiceEngine(recorder=FakeRecorder())
            engine.start()
            with self.assertRaisesRegex(RuntimeError, "missing-test.*unavailable"):
                engine.stop()
            engine.start()
            engine.cancel()

    def test_local_model_is_reused_and_receives_wav_and_language(self):
        model = Mock()
        model.transcribe.return_value = ([SimpleNamespace(text=" hello"), SimpleNamespace(text=" world")], None)
        constructor = Mock(return_value=model)
        with patch.dict(os.environ, {"GLIDE_STT_URL": "", "GLIDE_WHISPER_MODEL": "tiny"}), \
                patch.dict("sys.modules", {"faster_whisper": SimpleNamespace(WhisperModel=constructor)}):
            engine = VoiceEngine(recorder=FakeRecorder())
            engine.start("en")
            constructor.assert_not_called()
            self.assertEqual(engine.stop()["text"], "hello world")
            engine.start("zh")
            self.assertEqual(engine.stop()["text"], "hello world")
        constructor.assert_called_once_with("tiny", device="cpu", compute_type="int8")
        for call, language in zip(model.transcribe.call_args_list, ("en", "zh")):
            self.assertEqual(call.args[0].getvalue(), WAV)
            self.assertEqual(call.kwargs, {"language": language})


class VoiceHTTPTests(unittest.TestCase):
    def setUp(self):
        self.server = CompanionServer(headless=True, dry_run=True)
        self.thread = threading.Thread(target=self.server.serve_forever)
        self.thread.start()
        self.addCleanup(self.close_server)

    def close_server(self):
        try:
            if self.thread.is_alive():
                self.server.request_shutdown()
        finally:
            self.thread.join(timeout=5)
            self.server.server_close()
        self.assertFalse(self.thread.is_alive())

    def post(self, path, body=None):
        return request(self.server.port, path, body, self.server.token)

    def test_voice_routes_require_bearer(self):
        for endpoint in ("/voice/start", "/voice/stop", "/voice/status"):
            with self.subTest(endpoint=endpoint):
                self.assertEqual(request(self.server.port, endpoint)[0], 401)
                self.assertEqual(request(self.server.port, endpoint, token="wrong")[0], 401)

    def test_dry_run_lifecycle_and_pill(self):
        with patch.dict(os.environ, {"GLIDE_STT_URL": "http://unused.invalid"}), \
                patch("companion.voice._load_winmm", side_effect=AssertionError("real microphone")):
            self.assertEqual(self.post("/voice/stop")[0], 409)
            self.assertEqual(self.post("/voice/start", {"language": 123})[0], 400)
            self.assertEqual(self.post("/voice/start", {"language": "en"}),
                             (200, {"ok": True, "recording": True}))
            self.assertEqual(self.server.overlay.pill, {"text": "Listening...", "visible": True})
            self.assertFalse(self.server.overlay.pill_auto_hide)
            self.assertEqual(self.post("/voice/start")[0], 409)
            status, state = self.post("/voice/status")
            self.assertEqual(status, 200)
            self.assertTrue(state["recording"])
            self.assertEqual(state["level"], 0.0)
            self.assertEqual(state["engine"], "dry-run")
            self.assertGreaterEqual(state["duration_ms"], 0)
            status, result = self.post("/voice/stop")
            self.assertEqual(status, 200)
            self.assertEqual(result["text"], "[dry-run voice transcript]")
            self.assertEqual(result["engine"], "dry-run")
            self.assertGreaterEqual(result["duration_ms"], 0)
            self.assertFalse(self.server.overlay.pill["visible"])
            self.assertFalse(self.post("/voice/status")[1]["recording"])

    def test_stop_and_shutdown_cancel_recording(self):
        recorder = FakeRecorder()
        self.server.voice = VoiceEngine(recorder=recorder, dry_run=True)
        self.assertEqual(self.post("/voice/start")[0], 200)
        self.assertEqual(self.post("/stop")[0], 200)
        self.assertFalse(recorder.recording)
        self.assertEqual(recorder.cancellations, 1)
        self.assertEqual(self.post("/voice/stop")[0], 409)
        self.assertEqual(self.post("/voice/start")[0], 409)
        self.assertEqual(self.post("/resume")[0], 200)
        self.assertEqual(self.post("/voice/start")[0], 200)
        self.assertEqual(self.post("/shutdown")[0], 200)
        self.thread.join(timeout=5)
        self.assertFalse(recorder.recording)
        self.assertEqual(recorder.cancellations, 2)

    def test_emergency_stop_during_transcription(self):
        entered, release = threading.Event(), threading.Event()

        def transcribe(wav, language):
            entered.set()
            release.wait(5)
            return "late transcript"

        self.server.voice = VoiceEngine(dry_run=True, transcriber=transcribe)
        self.assertEqual(self.post("/voice/start")[0], 200)
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(self.post, "/voice/stop")
            try:
                self.assertTrue(entered.wait(2))
                self.assertEqual(self.server.overlay.pill, {"text": "Transcribing...", "visible": True})
                self.assertEqual(self.post("/voice/start")[0], 409)
                self.assertFalse(self.post("/voice/status")[1]["recording"])
                self.assertEqual(self.post("/stop")[0], 200)
            finally:
                release.set()
            self.assertEqual(pending.result(timeout=5)[0], 409)
        self.assertEqual(self.server.overlay.pill, {"text": "Stopped", "visible": True})

    def test_failed_transcription_hides_pill_and_allows_retry(self):
        def fail(wav, language):
            raise RuntimeError("backend unavailable")

        self.server.voice = VoiceEngine(dry_run=True, transcriber=fail)
        self.assertEqual(self.post("/voice/start")[0], 200)
        self.assertEqual(self.post("/voice/stop")[0], 500)
        self.assertFalse(self.server.overlay.pill["visible"])
        self.assertEqual(self.post("/voice/start")[0], 200)

    def test_local_streaming_emits_live_partial_captions_and_status(self):
        loud_pcm = PCM * 3000  # > 600ms of non-silent PCM

        class StreamingRecorder(FakeRecorder):
            def snapshot_pcm(self):
                return loud_pcm if self.recording else b""

        model = Mock()
        model.transcribe.return_value = ([SimpleNamespace(text="打开记事本")], None)
        partials = []
        partial_seen = threading.Event()

        def on_partial(text, speaker, final):
            partials.append((text, speaker, final))
            partial_seen.set()

        with patch.dict(os.environ, {"GLIDE_STT_URL": "", "DASHSCOPE_API_KEY": "", "GLIDE_GEMINI_LIVE_KEY": ""}, clear=False), \
                patch("companion.voice.STREAM_POLL_INTERVAL_S", 0.03), \
                patch.dict("sys.modules", {"faster_whisper": SimpleNamespace(WhisperModel=Mock(return_value=model))}):
            engine = VoiceEngine(recorder=StreamingRecorder())
            self.assertEqual(engine.engine, "faster-whisper")
            self.assertTrue(engine.status()["streaming"])
            engine.start("zh", on_partial=on_partial)
            self.assertTrue(partial_seen.wait(2.0), "expected live partial caption during recording")
            st = engine.status()
            self.assertEqual(st["partial_text"], "打开记事本")
            self.assertEqual(partials[0], ("打开记事本", "user", False))
            result = engine.stop()
            self.assertEqual(result["text"], "打开记事本")

    def test_cloud_streaming_engine_selection_dashscope_and_gemini_live(self):
        with patch.dict(os.environ, {"DASHSCOPE_API_KEY": "sk-test", "GLIDE_GEMINI_LIVE_KEY": ""}, clear=False):
            eng = VoiceEngine(recorder=FakeRecorder())
            self.assertEqual(eng.engine, "dashscope-realtime")
            self.assertTrue(eng.status()["streaming"])
        with patch.dict(os.environ, {"GLIDE_GEMINI_LIVE_KEY": "gm-test", "DASHSCOPE_API_KEY": "sk-test"}, clear=False):
            eng2 = VoiceEngine(recorder=FakeRecorder())
            self.assertEqual(eng2.engine, "gemini-live")
            self.assertTrue(eng2.status()["streaming"])

    def test_voice_configure_hot_updates_engine_and_start_shows_caption_immediately(self):
        with patch.dict(os.environ, {"GLIDE_STT_URL": "", "DASHSCOPE_API_KEY": "", "GLIDE_GEMINI_LIVE_KEY": ""}, clear=False):
            eng = VoiceEngine(recorder=FakeRecorder())
            self.assertEqual(eng.engine, "faster-whisper")
            cfg = eng.configure(engine="dashscope-realtime", api_key="sk-live-123", model="paraformer-realtime-v2")
            self.assertEqual(cfg, {"engine": "dashscope-realtime", "streaming": True})
            self.assertEqual(eng.engine, "dashscope-realtime")
            cfg2 = eng.configure(engine="gemini-live", api_key="gm-live-456")
            self.assertEqual(cfg2, {"engine": "gemini-live", "streaming": True})

        # HTTP /voice/start must immediately show CaptionBar so user sees live subtitles at 0ms.
        self.assertEqual(self.post("/voice/start", {"language": "zh"})[0], 200)
        self.assertTrue(self.server.overlay.caption["visible"])
        self.assertEqual(self.server.overlay.caption["speaker"], "user")
        self.assertTrue(self.server.overlay.caption["partial"])
        self.assertIn("聆听", self.server.overlay.caption["text"])
        self.assertEqual(self.post("/voice/stop")[0], 200)

    def test_continuous_vad_auto_commits_utterance_on_silence_pause(self):
        loud_pcm = PCM * 3000
        silent_pcm = b"\x00\x00" * 4000

        class VadRecorder(FakeRecorder):
            def __init__(self):
                super().__init__()
                self.buf = bytearray(loud_pcm)
                self.consumed = 0

            def snapshot_pcm(self):
                return bytes(self.buf) if self.recording else b""

            def consume_pcm(self):
                data = bytes(self.buf)
                self.buf.clear()
                self.consumed += 1
                return data

        rec = VadRecorder()
        model = Mock()
        model.transcribe.return_value = ([SimpleNamespace(text="打开反重力")], None)
        with patch.dict(os.environ, {"GLIDE_STT_URL": "", "DASHSCOPE_API_KEY": "", "GLIDE_GEMINI_LIVE_KEY": ""}, clear=False), \
                patch("companion.voice.VAD_CHECK_INTERVAL_S", 0.02), \
                patch("companion.voice.STREAM_POLL_INTERVAL_S", 0.02), \
                patch("companion.voice.SILENCE_COMMIT_S", 0.05), \
                patch.dict("sys.modules", {"faster_whisper": SimpleNamespace(WhisperModel=Mock(return_value=model))}):
            engine = VoiceEngine(recorder=rec)
            engine.start("zh", continuous=True)
            # Let speech get detected first, then append silence to trigger VAD commit.
            threading.Event().wait(0.06)
            rec.level = 0.0
            rec.buf.extend(silent_pcm)
            deadline = threading.Event()
            for _ in range(40):
                st = engine.status()
                if st["utterances"]:
                    break
                deadline.wait(0.025)
            st = engine.status()
            self.assertTrue(st["recording"])
            self.assertTrue(st["continuous"])
            self.assertEqual(st["utterances"], [{"seq": 1, "text": "打开反重力"}])
            self.assertGreaterEqual(rec.consumed, 1)
            # Acknowledging seq=1 clears dispatched utterances while keeping mic live.
            st_after = engine.status(ack_seq=1)
            self.assertEqual(st_after["utterances"], [])
            self.assertTrue(st_after["recording"])
            engine.cancel()

    def test_v0412_voice_config_rejects_unsafe_urls_and_silence_never_commits(self):
        # Reject remote plaintext HTTP URL and untrusted HF mirror.
        self.assertEqual(self.post("/voice/config", {"engine": "http", "url": "http://evil.example/stt"})[0], 400)
        self.assertEqual(self.post("/voice/config", {"hf_endpoint": "https://evil-mirror.example"})[0], 400)
        # Accept HTTPS, loopback HTTP, and allowlisted HF mirror.
        self.assertEqual(self.post("/voice/config", {"engine": "http", "url": "https://api.openai.com/v1/audio/transcriptions"})[0], 200)
        self.assertEqual(self.post("/voice/config", {"engine": "http", "url": "http://127.0.0.1:8080/stt"})[0], 200)
        self.assertEqual(self.post("/voice/config", {"engine": "faster-whisper", "hf_endpoint": "https://hf-mirror.com"})[0], 200)

        # Pure silence in continuous VAD mode must NEVER commit a phantom utterance.
        silent_pcm = b"\x00\x00" * 16000

        class SilentRecorder(FakeRecorder):
            def snapshot_pcm(self):
                return silent_pcm if self.recording else b""

        rec = SilentRecorder()
        rec.level = 0.0
        model = Mock()
        with patch.dict(os.environ, {"GLIDE_STT_URL": "", "DASHSCOPE_API_KEY": "", "GLIDE_GEMINI_LIVE_KEY": ""}, clear=False), \
                patch("companion.voice.VAD_CHECK_INTERVAL_S", 0.02), \
                patch("companion.voice.SILENCE_COMMIT_S", 0.04), \
                patch.dict("sys.modules", {"faster_whisper": SimpleNamespace(WhisperModel=Mock(return_value=model))}):
            engine = VoiceEngine(recorder=rec)
            engine.start("zh", continuous=True)
            threading.Event().wait(0.12)
            self.assertEqual(engine.status()["utterances"], [])
            model.transcribe.assert_not_called()
            engine.cancel()


class ListeningVisualTests(unittest.TestCase):
    def test_audio_level_changes_listening_bars_without_moving_stop(self):
        quiet, quiet_hits = render_pill("Listening...", "listening", 0.3, audio_level=0)
        loud, loud_hits = render_pill("Listening...", "listening", 0.3, audio_level=1)
        self.assertEqual(quiet_hits, loud_hits)
        self.assertNotEqual(quiet.tobytes(), loud.tobytes())
        self.assertEqual(quiet.size, loud.size)


if __name__ == "__main__":
    unittest.main()
