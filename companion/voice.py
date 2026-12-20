"""Win32 microphone capture and real-time streaming speech-to-text backends."""

import base64
import ctypes
import io
import json
import math
import os
import queue
import struct
import threading
import time
import urllib.parse
import urllib.request
import uuid
import wave
from collections import deque
from ctypes import wintypes


ALLOWED_HF_ENDPOINTS = frozenset({"https://huggingface.co", "https://hf-mirror.com"})


def _validate_stt_url(raw):
    value = raw.strip()
    if not value:
        return ""
    parsed = urllib.parse.urlparse(value)
    host = (parsed.hostname or "").lower()
    if parsed.scheme == "https" and host:
        return value
    if parsed.scheme == "http" and host in ("127.0.0.1", "localhost", "::1"):
        return value
    raise ValueError("STT url must use https:// (or http://127.0.0.1 / localhost)")


def _validate_hf_endpoint(raw):
    value = raw.strip().rstrip("/")
    if not value:
        return ""
    if value not in ALLOWED_HF_ENDPOINTS:
        raise ValueError(f"hf_endpoint must be one of {', '.join(sorted(ALLOWED_HF_ENDPOINTS))}")
    return value


SAMPLE_RATE = 16000
SAMPLE_WIDTH = 2
CHANNELS = 1
BUFFER_SIZE = SAMPLE_RATE * SAMPLE_WIDTH // 10  # 100 ms of PCM
WHDR_DONE = 0x00000001
STREAM_MIN_PCM_BYTES = SAMPLE_RATE * SAMPLE_WIDTH * 6 // 10  # 600 ms
STREAM_POLL_INTERVAL_S = 0.85
VAD_CHECK_INTERVAL_S = 0.20
SILENCE_COMMIT_S = 1.15
SPEECH_RMS_THRESHOLD = 0.012


def pcm_to_wav(pcm):
    """Wrap signed little-endian, 16-bit mono PCM in a WAV container."""
    output = io.BytesIO()
    with wave.open(output, "wb") as stream:
        stream.setparams((CHANNELS, SAMPLE_WIDTH, SAMPLE_RATE, 0, "NONE", "not compressed"))
        stream.writeframes(pcm)
    return output.getvalue()


def pcm_rms(pcm):
    """Return normalized RMS amplitude in the range 0..1."""
    if not pcm:
        return 0.0
    squares = sum(sample * sample for (sample,) in struct.iter_unpack("<h", pcm))
    return math.sqrt(squares / (len(pcm) // SAMPLE_WIDTH)) / 32768


class VoiceBusy(RuntimeError):
    pass


class VoiceIdle(RuntimeError):
    pass


class VoiceCancelled(RuntimeError):
    pass


class _WaveFormat(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("tag", wintypes.WORD), ("channels", wintypes.WORD),
                ("sample_rate", wintypes.DWORD), ("byte_rate", wintypes.DWORD),
                ("block_align", wintypes.WORD), ("bits", wintypes.WORD),
                ("extra_size", wintypes.WORD)]


class _WaveHeader(ctypes.Structure):
    pass


_WaveHeader._fields_ = [
    ("data", ctypes.c_void_p), ("length", wintypes.DWORD),
    ("recorded", wintypes.DWORD), ("user", ctypes.c_size_t),
    ("flags", wintypes.DWORD), ("loops", wintypes.DWORD),
    ("next", ctypes.POINTER(_WaveHeader)), ("reserved", ctypes.c_size_t),
]


def _load_winmm():
    if os.name != "nt":
        raise RuntimeError("microphone capture requires Windows")
    winmm = ctypes.WinDLL("winmm.dll")
    handle = wintypes.HANDLE
    header_args = (handle, ctypes.POINTER(_WaveHeader), wintypes.UINT)
    signatures = {
        "waveInOpen": (ctypes.POINTER(handle), wintypes.UINT, ctypes.POINTER(_WaveFormat),
                       ctypes.c_size_t, ctypes.c_size_t, wintypes.DWORD),
        "waveInPrepareHeader": header_args,
        "waveInAddBuffer": header_args,
        "waveInUnprepareHeader": header_args,
        "waveInStart": (handle,),
        "waveInStop": (handle,),
        "waveInReset": (handle,),
        "waveInClose": (handle,),
    }
    for name, args in signatures.items():
        function = getattr(winmm, name)
        function.argtypes = args
        function.restype = wintypes.UINT
    return winmm


class WaveInRecorder:
    """Capture PCM using four queued WinMM buffers and a polling worker.

    Polling keeps Python and waveInAddBuffer outside WinMM driver callbacks.
    The optional on_level callback runs on the capture worker as audio arrives.
    start/stop/cancel are serialized by the owning VoiceEngine.
    """

    def __init__(self, *, dry_run=False, on_level=None, on_pcm=None):
        self.dry_run = dry_run
        self.on_level = on_level
        self.on_pcm = on_pcm
        self._level_lock = threading.Lock()
        self._chunks_lock = threading.Lock()
        self._level = 0.0
        self._started = None
        self._handle = wintypes.HANDLE()
        self._prepared = []
        self._queued = deque()
        self._chunks = []
        self._halt = threading.Event()
        self._worker = None
        self._error = None

    def snapshot_pcm(self):
        """Return a thread-safe copy of PCM bytes captured so far for live streaming."""
        with self._chunks_lock:
            return b"".join(self._chunks)

    def consume_pcm(self):
        """Atomically take and clear accumulated PCM bytes while keeping capture live."""
        with self._chunks_lock:
            data = b"".join(self._chunks)
            self._chunks.clear()
            return data

    @property
    def level(self):
        with self._level_lock:
            return self._level

    def _set_level(self, level):
        with self._level_lock:
            self._level = level
        if self.on_level is not None:
            self.on_level(level)

    def _call(self, name, *args):
        result = getattr(self._winmm, name)(*args)
        if result:
            raise RuntimeError(f"{name} failed (WinMM error {result})")

    def start(self):
        if self._started is not None or self._handle:
            raise VoiceBusy("microphone is already recording or awaiting cleanup")
        with self._chunks_lock:
            self._chunks.clear()
        self._error = None
        self._halt.clear()
        self._set_level(0.0)
        if not self.dry_run:
            self._winmm = _load_winmm()
            format = _WaveFormat(1, CHANNELS, SAMPLE_RATE, SAMPLE_RATE * SAMPLE_WIDTH,
                                 SAMPLE_WIDTH, 16, 0)
            # WAVE_MAPPER chooses the default input device; CALLBACK_NULL uses polling.
            self._call("waveInOpen", ctypes.byref(self._handle), 0xFFFFFFFF,
                       ctypes.byref(format), 0, 0, 0)
            try:
                for _ in range(4):
                    data = ctypes.create_string_buffer(BUFFER_SIZE)
                    header = _WaveHeader(ctypes.addressof(data), BUFFER_SIZE)
                    self._call("waveInPrepareHeader", self._handle, ctypes.byref(header),
                               ctypes.sizeof(header))
                    self._prepared.append((header, data))
                    self._enqueue(header)
                self._call("waveInStart", self._handle)
                self._worker = threading.Thread(target=self._capture, name="glide-voice")
                self._worker.start()
            except Exception:
                self._close_device(keep_audio=False)
                raise
        self._started = time.monotonic()

    def _enqueue(self, header):
        header.recorded = 0
        self._call("waveInAddBuffer", self._handle, ctypes.byref(header), ctypes.sizeof(header))
        self._queued.append(header)

    def _collect(self, requeue):
        while self._queued and self._queued[0].flags & WHDR_DONE:
            header = self._queued.popleft()
            count = min(header.recorded, header.length)
            pcm = ctypes.string_at(header.data, count - count % SAMPLE_WIDTH)
            if pcm:
                with self._chunks_lock:
                    self._chunks.append(pcm)
                if requeue:
                    self._set_level(pcm_rms(pcm))
                    if self.on_pcm is not None:
                        try:
                            self.on_pcm(pcm)
                        except Exception:
                            pass
            if requeue:
                self._enqueue(header)
                if self._halt.is_set():
                    break

    def _capture(self):
        try:
            while not self._halt.wait(0.02):
                self._collect(requeue=True)
        except Exception as exc:
            self._error = exc

    def _close_device(self, keep_audio):
        self._halt.set()
        if self._worker is not None:
            if self._worker.ident is not None:
                self._worker.join()
            self._worker = None
        # Reset returns even partially filled buffers before they are unprepared.
        try:
            self._call("waveInStop", self._handle)
        finally:
            self._call("waveInReset", self._handle)
            try:
                if keep_audio:
                    self._collect(requeue=False)
            finally:
                for header, data in self._prepared[:]:
                    self._call("waveInUnprepareHeader", self._handle, ctypes.byref(header),
                               ctypes.sizeof(header))
                    self._prepared.remove((header, data))
                self._call("waveInClose", self._handle)
                self._handle = wintypes.HANDLE()
                self._queued.clear()

    def _finish(self, keep_audio):
        try:
            if self._handle:
                self._close_device(keep_audio)
            if keep_audio:
                if self._error is not None:
                    raise RuntimeError(f"microphone capture failed: {self._error}") from self._error
                if self.dry_run:
                    frames = round((time.monotonic() - self._started) * SAMPLE_RATE)
                    return pcm_to_wav(b"\0" * frames * SAMPLE_WIDTH)
                with self._chunks_lock:
                    return pcm_to_wav(b"".join(self._chunks))
        finally:
            self._started = None
            with self._chunks_lock:
                self._chunks.clear()
            self._set_level(0.0)

    def stop(self):
        if self._started is None:
            raise VoiceIdle("microphone is not recording")
        return self._finish(keep_audio=True)

    def cancel(self):
        self._finish(keep_audio=False)


class _DashScopeRealtimeSession:
    """Real-time streaming STT over Aliyun DashScope Paraformer WebSocket."""

    WS_URL = "wss://dashscope.aliyuncs.com/api-ws/v1/inference"

    def __init__(self, api_key, language=None, model=None, on_partial=None, on_utterance=None):
        self.api_key = api_key
        self.language = language
        self.model = model or os.environ.get("GLIDE_DASHSCOPE_MODEL", "paraformer-realtime-v2")
        self.on_partial = on_partial
        self.on_utterance = on_utterance
        self._pcm_queue = queue.Queue(maxsize=256)
        self._stop_event = threading.Event()
        self._done_event = threading.Event()
        self._task_id = uuid.uuid4().hex
        self._committed = []
        self._current = ""
        self._error = None
        self._thread = None

    def start(self):
        self._thread = threading.Thread(target=self._run, name="glide-dashscope-ws", daemon=True)
        self._thread.start()

    def push_pcm(self, pcm):
        if not self._stop_event.is_set() and pcm:
            try:
                self._pcm_queue.put_nowait(pcm)
            except queue.Full:
                pass

    def _emit_partial(self, final=False):
        text = "".join(self._committed + ([self._current] if self._current else [])).strip()
        if text and self.on_partial is not None:
            try:
                self.on_partial(text, "user", final)
            except Exception:
                pass
        return text

    def _run(self):
        try:
            from websockets.sync.client import connect
        except Exception as exc:
            self._error = RuntimeError(f"websockets package is unavailable: {exc}")
            self._done_event.set()
            return
        headers = {"Authorization": f"bearer {self.api_key}"}
        params = {"format": "pcm", "sample_rate": SAMPLE_RATE}
        if self.language:
            params["language_hints"] = [self.language]
        start_msg = {
            "header": {"action": "run-task", "task_id": self._task_id, "streaming": "duplex"},
            "payload": {"task_group": "audio", "task": "asr", "function": "recognition",
                        "model": self.model, "parameters": params, "input": {}},
        }
        finish_msg = {
            "header": {"action": "finish-task", "task_id": self._task_id, "streaming": "duplex"},
            "payload": {"input": {}},
        }
        try:
            with connect(self.WS_URL, additional_headers=headers, open_timeout=10) as ws:
                ws.send(json.dumps(start_msg))

                def reader():
                    try:
                        for raw in ws:
                            if not isinstance(raw, str):
                                continue
                            msg = json.loads(raw)
                            event = msg.get("header", {}).get("event")
                            if event == "result-generated":
                                sentence = msg.get("payload", {}).get("output", {}).get("sentence") or {}
                                text = str(sentence.get("text") or "").strip()
                                if sentence.get("sentence_end"):
                                    if text:
                                        if self.on_utterance is not None:
                                            self._current = ""
                                            self._committed.clear()
                                            try:
                                                self.on_utterance(text, "")
                                            except Exception:
                                                pass
                                        else:
                                            self._committed.append(text)
                                            self._current = ""
                                            self._emit_partial(final=False)
                                    else:
                                        self._current = ""
                                elif text:
                                    self._current = text
                                    self._emit_partial(final=False)
                            elif event in ("task-finished", "task-failed"):
                                if event == "task-failed":
                                    self._error = RuntimeError(msg.get("header", {}).get("error_message") or "DashScope ASR failed")
                                break
                    except Exception as exc:
                        if not self._stop_event.is_set():
                            self._error = exc
                    finally:
                        self._done_event.set()

                recv_thread = threading.Thread(target=reader, name="glide-dashscope-rx", daemon=True)
                recv_thread.start()
                while not self._stop_event.is_set():
                    try:
                        chunk = self._pcm_queue.get(timeout=0.05)
                        ws.send(chunk)
                    except queue.Empty:
                        continue
                while True:
                    try:
                        ws.send(self._pcm_queue.get_nowait())
                    except queue.Empty:
                        break
                ws.send(json.dumps(finish_msg))
                recv_thread.join(timeout=6)
        except Exception as exc:
            self._error = exc
        finally:
            self._done_event.set()

    def finish(self, timeout=8.0):
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
        if self._error is not None:
            raise RuntimeError(f"DashScope realtime STT failed: {self._error}") from self._error
        return self._emit_partial(final=True)

    def cancel(self):
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=1.5)


class _GeminiLiveSubtitleSession:
    """Real-time Gemini Live WebSocket session in pure silent subtitle mode (TEXT only)."""

    WS_TEMPLATE = (
        "wss://generativelanguage.googleapis.com/ws/"
        "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent?key={key}"
    )

    def __init__(self, api_key, language=None, model=None, on_partial=None, on_utterance=None):
        self.api_key = api_key
        self.language = language
        self.model = model or os.environ.get("GLIDE_GEMINI_LIVE_MODEL", "models/gemini-2.0-flash-exp")
        self.on_partial = on_partial
        self.on_utterance = on_utterance
        self._pcm_queue = queue.Queue(maxsize=256)
        self._stop_event = threading.Event()
        self._turn_done = threading.Event()
        self._user_parts = []
        self._assistant_parts = []
        self._error = None
        self._thread = None

    def start(self):
        self._thread = threading.Thread(target=self._run, name="glide-gemini-live", daemon=True)
        self._thread.start()

    def push_pcm(self, pcm):
        if not self._stop_event.is_set() and pcm:
            try:
                self._pcm_queue.put_nowait(pcm)
            except queue.Full:
                pass

    def _run(self):
        try:
            from websockets.sync.client import connect
        except Exception as exc:
            self._error = RuntimeError(f"websockets package is unavailable: {exc}")
            self._turn_done.set()
            return
        setup = {
            "setup": {
                "model": self.model,
                "generationConfig": {"responseModalities": ["TEXT"]},
                "inputAudioTranscription": {},
            }
        }
        if self.language:
            setup["setup"]["systemInstruction"] = {
                "parts": [{"text": f"Respond concisely as live desktop subtitles in {self.language}. No markdown."}]
            }
        url = self.WS_TEMPLATE.format(key=self.api_key)
        try:
            with connect(url, open_timeout=10) as ws:
                ws.send(json.dumps(setup))

                def reader():
                    try:
                        for raw in ws:
                            msg = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
                            sc = msg.get("serverContent") or {}
                            inp = sc.get("inputTranscription") or {}
                            if isinstance(inp.get("text"), str) and inp["text"]:
                                self._user_parts.append(inp["text"])
                                if self.on_partial is not None:
                                    self.on_partial("".join(self._user_parts).strip(), "user", False)
                            turn = sc.get("modelTurn") or {}
                            for part in turn.get("parts") or []:
                                if isinstance(part.get("text"), str) and part["text"]:
                                    self._assistant_parts.append(part["text"])
                                    if self.on_partial is not None:
                                        self.on_partial("".join(self._assistant_parts).strip(), "assistant", False)
                            if sc.get("turnComplete"):
                                u_text = "".join(self._user_parts).strip()
                                a_text = "".join(self._assistant_parts).strip()
                                if a_text and self.on_partial is not None:
                                    self.on_partial(a_text, "assistant", True)
                                if self.on_utterance is not None and (u_text or a_text):
                                    self._user_parts.clear()
                                    self._assistant_parts.clear()
                                    try:
                                        self.on_utterance(u_text, a_text)
                                    except Exception:
                                        pass
                                self._turn_done.set()
                                if self._stop_event.is_set():
                                    break
                    except Exception as exc:
                        if not self._stop_event.is_set():
                            self._error = exc
                    finally:
                        self._turn_done.set()

                recv_thread = threading.Thread(target=reader, name="glide-gemini-live-rx", daemon=True)
                recv_thread.start()
                while not self._stop_event.is_set():
                    try:
                        chunk = self._pcm_queue.get(timeout=0.05)
                    except queue.Empty:
                        continue
                    ws.send(json.dumps({
                        "realtimeInput": {
                            "mediaChunks": [{
                                "mimeType": f"audio/pcm;rate={SAMPLE_RATE}",
                                "data": base64.b64encode(chunk).decode("ascii"),
                            }]
                        }
                    }))
                ws.send(json.dumps({"realtimeInput": {"audioStreamEnd": True}}))
                recv_thread.join(timeout=8)
        except Exception as exc:
            self._error = exc
        finally:
            self._turn_done.set()

    def finish(self, timeout=10.0):
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
        if self._error is not None:
            raise RuntimeError(f"Gemini Live subtitle session failed: {self._error}") from self._error
        return "".join(self._user_parts).strip(), "".join(self._assistant_parts).strip()

    def cancel(self):
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=1.5)


class VoiceEngine:
    """One recording/transcription at a time, with real-time streaming & live subtitles.

    Recorders implement start(), stop() -> WAV bytes, cancel(), and level.
    Optional recorder.snapshot_pcm() and recorder.on_pcm enable live partial
    transcription during recording (local faster-whisper chunked streaming,
    DashScope Paraformer Realtime, or Gemini Live silent text-only subtitles).
    """

    def __init__(self, *, dry_run=False, recorder=None, transcriber=None):
        self._recorder = recorder if recorder is not None else WaveInRecorder(dry_run=dry_run)
        self._dry_run = dry_run
        self._injected_transcriber = transcriber
        self._lock = threading.RLock()
        self._state = "idle"
        self._started = None
        self._duration_ms = 0
        self._language = None
        self._cancelled = False
        self._model = None
        self._model_name = None
        self._partial_text = ""
        self._assistant_text = ""
        self._last_error = None
        self._continuous = False
        self._utterances = deque(maxlen=32)
        self._utterance_seq = 0
        self._on_partial = None
        self._stream_halt = threading.Event()
        self._stream_thread = None
        self._ws_session = None
        self._prev_on_pcm = getattr(self._recorder, "on_pcm", None)
        self._cfg_engine = "auto"
        self._cfg_api_key = ""
        self._cfg_url = ""
        self._cfg_model = ""
        self._cfg_hf_endpoint = ""
        self._resolve_backend()

    def _resolve_backend(self):
        self._url = self._cfg_url or os.environ.get("GLIDE_STT_URL") or ""
        self._dashscope_key = (
            (self._cfg_api_key if self._cfg_engine == "dashscope-realtime" else "")
            or os.environ.get("DASHSCOPE_API_KEY")
            or os.environ.get("GLIDE_DASHSCOPE_KEY")
            or ""
        )
        self._gemini_live_key = (
            (self._cfg_api_key if self._cfg_engine == "gemini-live" else "")
            or os.environ.get("GLIDE_GEMINI_LIVE_KEY")
            or (os.environ.get("GEMINI_API_KEY") if os.environ.get("GLIDE_VOICE_ENGINE") == "gemini-live" else "")
            or ""
        )
        if self._injected_transcriber is not None:
            self.engine, self._transcriber = "injected", self._injected_transcriber
        elif self._dry_run:
            self.engine, self._transcriber = "dry-run", lambda wav, language: "[dry-run voice transcript]"
        elif self._cfg_engine == "gemini-live":
            self.engine, self._transcriber = "gemini-live", None
        elif self._cfg_engine == "dashscope-realtime":
            self.engine, self._transcriber = "dashscope-realtime", None
        elif self._cfg_engine == "http":
            self.engine, self._transcriber = "http", self._transcribe_http
        elif self._cfg_engine == "faster-whisper":
            self.engine, self._transcriber = "faster-whisper", self._transcribe_local
        elif self._gemini_live_key:
            self.engine, self._transcriber = "gemini-live", None
        elif self._dashscope_key:
            self.engine, self._transcriber = "dashscope-realtime", None
        elif self._url:
            self.engine, self._transcriber = "http", self._transcribe_http
        else:
            self.engine, self._transcriber = "faster-whisper", self._transcribe_local

    def configure(self, engine=None, api_key=None, url=None, model=None, hf_endpoint=None):
        """Hot-update voice backend settings from DSH UI without restarting."""
        valid = ("auto", "faster-whisper", "dashscope-realtime", "gemini-live", "http")
        if engine is not None and engine not in valid:
            raise ValueError(f"engine must be one of {', '.join(valid)}")
        for name, val in (("api_key", api_key), ("url", url), ("model", model), ("hf_endpoint", hf_endpoint)):
            if val is not None and not isinstance(val, str):
                raise ValueError(f"{name} must be a string")
        with self._lock:
            if self._state != "idle":
                raise VoiceBusy("cannot reconfigure voice while recording or transcribing")
            if engine is not None:
                self._cfg_engine = engine
            if api_key is not None:
                self._cfg_api_key = api_key.strip()
            if url is not None:
                self._cfg_url = _validate_stt_url(url)
            if model is not None:
                next_model = model.strip()
                if next_model != self._cfg_model:
                    self._model = None
                    self._model_name = None
                self._cfg_model = next_model
            if hf_endpoint is not None:
                self._cfg_hf_endpoint = _validate_hf_endpoint(hf_endpoint)
                if self._cfg_hf_endpoint:
                    os.environ["HF_ENDPOINT"] = self._cfg_hf_endpoint
            self._last_error = None
            self._resolve_backend()
            return {"engine": self.engine, "streaming": self.engine in ("faster-whisper", "dashscope-realtime", "gemini-live")}

    @property
    def level(self):
        # The recorder's level is already thread-safe, and the GUI never has
        # to wait for device shutdown or transcription to render a frame.
        return self._recorder.level

    def _emit_partial(self, text, speaker="user", final=False):
        with self._lock:
            if speaker == "assistant":
                self._assistant_text = text
            else:
                self._partial_text = text
            callback = self._on_partial
        if callback is not None and text:
            try:
                callback(text, speaker, final)
            except Exception:
                pass

    def _commit_utterance(self, text, assistant_text=""):
        cleaned = str(text or "").strip()
        cleaned_ai = str(assistant_text or "").strip()
        if not cleaned and not cleaned_ai:
            return
        with self._lock:
            self._utterance_seq += 1
            item = {"seq": self._utterance_seq, "text": cleaned}
            if cleaned_ai:
                item["assistant_text"] = cleaned_ai
            self._utterances.append(item)
            self._partial_text = ""
            if cleaned_ai:
                self._assistant_text = cleaned_ai
            callback = self._on_partial
        if callback is not None:
            try:
                if cleaned_ai:
                    callback(cleaned_ai, "assistant", True)
                elif cleaned:
                    callback(cleaned, "user", True)
            except Exception:
                pass

    def _local_stream_loop(self, language):
        last_len = 0
        last_partial_at = 0.0
        speech_started = False
        silence_since = None
        tick = min(VAD_CHECK_INTERVAL_S, STREAM_POLL_INTERVAL_S)
        while not self._stream_halt.wait(tick):
            if self._cancelled or self._state != "recording":
                return
            snapshot_fn = getattr(self._recorder, "snapshot_pcm", None)
            if not callable(snapshot_fn):
                return
            pcm = snapshot_fn()
            now = time.monotonic()
            new_bytes = pcm[last_len:] if len(pcm) > last_len else b""
            tail_rms = pcm_rms(new_bytes) if new_bytes else self.level
            if tail_rms >= SPEECH_RMS_THRESHOLD:
                speech_started = True
                silence_since = None
            elif speech_started and silence_since is None:
                silence_since = now

            # Continuous hands-free VAD endpointing: auto-commit utterance on silence pause.
            if (self._continuous and speech_started and silence_since is not None
                    and (now - silence_since) >= SILENCE_COMMIT_S
                    and len(pcm) >= STREAM_MIN_PCM_BYTES):
                consume_fn = getattr(self._recorder, "consume_pcm", None)
                segment = consume_fn() if callable(consume_fn) else pcm
                last_len = 0
                last_partial_at = now
                speech_started = False
                silence_since = None
                try:
                    final_text = self._transcribe_local(pcm_to_wav(segment), language)
                except Exception as exc:
                    with self._lock:
                        self._last_error = str(exc)
                    return
                if final_text and not self._cancelled and self._state == "recording":
                    self._commit_utterance(final_text)
                continue

            if len(pcm) < STREAM_MIN_PCM_BYTES or len(pcm) <= last_len:
                continue
            if (now - last_partial_at) < STREAM_POLL_INTERVAL_S:
                continue
            if not speech_started or tail_rms < SPEECH_RMS_THRESHOLD:
                continue
            last_len = len(pcm)
            last_partial_at = now
            try:
                partial = self._transcribe_local(pcm_to_wav(pcm), language)
            except Exception as exc:
                with self._lock:
                    self._last_error = str(exc)
                return
            if partial and not self._cancelled and self._state == "recording":
                self._emit_partial(partial, "user", False)

    def start(self, language=None, *, on_started=None, on_partial=None, continuous=False):
        with self._lock:
            if self._state != "idle":
                raise VoiceBusy("voice recording or transcription is already in progress")
            if language is not None and (not isinstance(language, str) or not language.strip()):
                raise ValueError("language must be a nonempty string")
            if type(continuous) is not bool:
                raise ValueError("continuous must be a boolean")
            self._partial_text = ""
            self._assistant_text = ""
            self._last_error = None
            self._continuous = continuous
            self._utterances.clear()
            self._on_partial = on_partial
            self._stream_halt.clear()
            self._ws_session = None

            utterance_cb = self._commit_utterance if continuous else None
            if self.engine == "dashscope-realtime":
                if not self._dashscope_key:
                    raise RuntimeError("DashScope API Key 未配置（请在 Glide 菜单 -> 语音设置中填写）")
                ws_session = _DashScopeRealtimeSession(
                    self._dashscope_key, language=language, model=self._cfg_model or None,
                    on_partial=self._emit_partial, on_utterance=utterance_cb,
                )
                ws_session.start()
                self._ws_session = ws_session
                if hasattr(self._recorder, "on_pcm"):
                    self._recorder.on_pcm = ws_session.push_pcm
            elif self.engine == "gemini-live":
                if not self._gemini_live_key:
                    raise RuntimeError("Gemini Live API Key 未配置（请在 Glide 菜单 -> 语音设置中填写）")
                ws_session = _GeminiLiveSubtitleSession(
                    self._gemini_live_key, language=language, model=self._cfg_model or None,
                    on_partial=self._emit_partial, on_utterance=utterance_cb,
                )
                ws_session.start()
                self._ws_session = ws_session
                if hasattr(self._recorder, "on_pcm"):
                    self._recorder.on_pcm = ws_session.push_pcm

            try:
                self._recorder.start()
            except Exception:
                if self._ws_session is not None:
                    self._ws_session.cancel()
                    self._ws_session = None
                if hasattr(self._recorder, "on_pcm"):
                    self._recorder.on_pcm = self._prev_on_pcm
                raise

            self._language = language
            self._started = time.monotonic()
            self._duration_ms = 0
            self._cancelled = False
            self._state = "recording"

            if self.engine == "faster-whisper" and callable(getattr(self._recorder, "snapshot_pcm", None)):
                self._stream_thread = threading.Thread(
                    target=self._local_stream_loop, args=(language,),
                    name="glide-voice-stream", daemon=True,
                )
                self._stream_thread.start()

            if on_started is not None:
                try:
                    on_started()
                except Exception:
                    self.cancel()
                    raise

    def stop(self, *, on_transcribing=None, on_finished=None):
        with self._lock:
            if self._state != "recording":
                raise VoiceIdle("voice is not recording")
            self._state = "transcribing"
            self._stream_halt.set()
            stream_thread = self._stream_thread
            self._stream_thread = None
            ws_session = self._ws_session
            self._ws_session = None
            try:
                if on_transcribing is not None:
                    on_transcribing()
                wav = self._recorder.stop()
                with wave.open(io.BytesIO(wav), "rb") as stream:
                    self._duration_ms = round(stream.getnframes() * 1000 / stream.getframerate())
            except Exception:
                try:
                    self._recorder.cancel()
                    if ws_session is not None:
                        ws_session.cancel()
                finally:
                    if hasattr(self._recorder, "on_pcm"):
                        self._recorder.on_pcm = self._prev_on_pcm
                    self._state = "idle"
                    if on_finished is not None:
                        on_finished()
                raise
            finally:
                if hasattr(self._recorder, "on_pcm"):
                    self._recorder.on_pcm = self._prev_on_pcm

        if stream_thread is not None and stream_thread.is_alive():
            stream_thread.join(timeout=2.0)

        # A slow backend must not prevent status queries or emergency stops.
        assistant_text = ""
        try:
            if ws_session is not None:
                if isinstance(ws_session, _GeminiLiveSubtitleSession):
                    text, assistant_text = ws_session.finish()
                else:
                    text = ws_session.finish()
            else:
                text = self._transcriber(wav, self._language)
            if not isinstance(text, str):
                raise RuntimeError("speech-to-text backend must return text")
        finally:
            with self._lock:
                self._state = "idle"
                if self._cancelled:
                    raise VoiceCancelled("voice transcription was cancelled")
                if on_finished is not None:
                    on_finished()
                result = {"duration_ms": self._duration_ms, "engine": self.engine}
        payload = {"text": text, **result}
        if assistant_text:
            payload["assistant_text"] = assistant_text
        return payload

    def cancel(self):
        with self._lock:
            self._duration_ms = 0
            self._stream_halt.set()
            ws_session = self._ws_session
            self._ws_session = None
            if hasattr(self._recorder, "on_pcm"):
                self._recorder.on_pcm = self._prev_on_pcm
            if self._state == "transcribing":
                self._cancelled = True
            else:
                try:
                    self._recorder.cancel()
                finally:
                    self._state = "idle"
        if ws_session is not None:
            ws_session.cancel()

    def status(self, ack_seq=None):
        if ack_seq is not None and type(ack_seq) is not int:
            raise ValueError("ack_seq must be an integer")
        with self._lock:
            if ack_seq is not None:
                while self._utterances and self._utterances[0]["seq"] <= ack_seq:
                    self._utterances.popleft()
            recording = self._state == "recording"
            duration = round((time.monotonic() - self._started) * 1000) if recording else self._duration_ms
            return {
                "recording": recording,
                "continuous": self._continuous if recording else False,
                "level": self.level if recording else 0.0,
                "engine": self.engine,
                "streaming": self.engine in ("faster-whisper", "dashscope-realtime", "gemini-live"),
                "partial_text": self._partial_text if recording else "",
                "assistant_text": self._assistant_text if recording else "",
                "utterances": list(self._utterances) if recording else [],
                "error": self._last_error,
                "duration_ms": duration,
            }

    def _transcribe_http(self, wav, language):
        if not self._url:
            raise RuntimeError("HTTP STT URL 未配置（请在 Glide 菜单 -> 语音设置中填写）")
        boundary = uuid.uuid4().hex
        body = []
        fields = {"model": self._cfg_model or os.environ.get("GLIDE_STT_MODEL", "whisper-1")}
        if language is not None:
            fields["language"] = language
        for name, value in fields.items():
            body.append((f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n'
                         f"\r\n{value}\r\n").encode())
        body.extend([
            (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="voice.wav"\r\n'
             'Content-Type: audio/wav\r\n\r\n').encode(),
            wav,
            f"\r\n--{boundary}--\r\n".encode(),
        ])
        headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
        if key := (self._cfg_api_key or os.environ.get("GLIDE_STT_API_KEY") or os.environ.get("GLIDE_STT_KEY")):
            headers["Authorization"] = f"Bearer {key}"
        request = urllib.request.Request(self._url, data=b"".join(body), headers=headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return json.load(response)["text"]
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise RuntimeError(f"HTTP speech-to-text failed: {exc}") from exc

    def _transcribe_local(self, wav, language):
        name = self._cfg_model or os.environ.get("GLIDE_WHISPER_MODEL", "base")
        if self._model is None or self._model_name != name:
            try:
                from faster_whisper import WhisperModel
                self._model = WhisperModel(name, device="cpu", compute_type="int8")
                self._model_name = name
            except Exception as exc:
                raise RuntimeError(f"faster-whisper model {name!r} is unavailable: {exc}") from exc
        segments, _ = self._model.transcribe(io.BytesIO(wav), language=language)
        return "".join(segment.text for segment in segments).strip()
