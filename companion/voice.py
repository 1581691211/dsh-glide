"""Win32 microphone capture and optional speech-to-text backends."""

import ctypes
import io
import json
import math
import os
import struct
import threading
import time
import urllib.request
import uuid
import wave
from collections import deque
from ctypes import wintypes


SAMPLE_RATE = 16000
SAMPLE_WIDTH = 2
CHANNELS = 1
BUFFER_SIZE = SAMPLE_RATE * SAMPLE_WIDTH // 10  # 100 ms of PCM
WHDR_DONE = 0x00000001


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

    def __init__(self, *, dry_run=False, on_level=None):
        self.dry_run = dry_run
        self.on_level = on_level
        self._level_lock = threading.Lock()
        self._level = 0.0
        self._started = None
        self._handle = wintypes.HANDLE()
        self._prepared = []
        self._queued = deque()
        self._chunks = []
        self._halt = threading.Event()
        self._worker = None
        self._error = None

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
                self._chunks.append(pcm)
                if requeue:
                    self._set_level(pcm_rms(pcm))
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
                return pcm_to_wav(b"".join(self._chunks))
        finally:
            self._started = None
            self._chunks.clear()
            self._set_level(0.0)

    def stop(self):
        if self._started is None:
            raise VoiceIdle("microphone is not recording")
        return self._finish(keep_audio=True)

    def cancel(self):
        self._finish(keep_audio=False)


class VoiceEngine:
    """One recording/transcription at a time, with an injectable WAV recorder.

    Recorders implement start(), stop() -> WAV bytes, cancel(), and level.
    cancel() on a recorder must also be safe when there is no active recording.
    Transcribers accept (wav_bytes, language) and return a text string.
    """

    def __init__(self, *, dry_run=False, recorder=None, transcriber=None):
        self._recorder = recorder if recorder is not None else WaveInRecorder(dry_run=dry_run)
        self._lock = threading.RLock()
        self._state = "idle"
        self._started = None
        self._duration_ms = 0
        self._language = None
        self._cancelled = False
        self._model = None
        self._url = os.environ.get("GLIDE_STT_URL")
        if transcriber is not None:
            self.engine, self._transcriber = "injected", transcriber
        elif dry_run:
            self.engine, self._transcriber = "dry-run", lambda wav, language: "[dry-run voice transcript]"
        elif self._url:
            self.engine, self._transcriber = "http", self._transcribe_http
        else:
            self.engine, self._transcriber = "faster-whisper", self._transcribe_local

    @property
    def level(self):
        # The recorder's level is already thread-safe, and the GUI never has
        # to wait for device shutdown or transcription to render a frame.
        return self._recorder.level

    def start(self, language=None, *, on_started=None):
        with self._lock:
            if self._state != "idle":
                raise VoiceBusy("voice recording or transcription is already in progress")
            if language is not None and (not isinstance(language, str) or not language.strip()):
                raise ValueError("language must be a nonempty string")
            self._recorder.start()
            self._language = language
            self._started = time.monotonic()
            self._duration_ms = 0
            self._cancelled = False
            self._state = "recording"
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
            try:
                if on_transcribing is not None:
                    on_transcribing()
                wav = self._recorder.stop()
                with wave.open(io.BytesIO(wav), "rb") as stream:
                    self._duration_ms = round(stream.getnframes() * 1000 / stream.getframerate())
            except Exception:
                try:
                    self._recorder.cancel()
                finally:
                    self._state = "idle"
                    if on_finished is not None:
                        on_finished()
                raise

        # A slow backend must not prevent status queries or emergency stops.
        try:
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
        return {"text": text, **result}

    def cancel(self):
        with self._lock:
            self._duration_ms = 0
            if self._state == "transcribing":
                self._cancelled = True
            else:
                try:
                    self._recorder.cancel()
                finally:
                    self._state = "idle"

    def status(self):
        with self._lock:
            recording = self._state == "recording"
            duration = round((time.monotonic() - self._started) * 1000) if recording else self._duration_ms
            return {"recording": recording, "level": self.level if recording else 0.0,
                    "engine": self.engine, "duration_ms": duration}

    def _transcribe_http(self, wav, language):
        boundary = uuid.uuid4().hex
        body = []
        fields = {"model": os.environ.get("GLIDE_STT_MODEL", "whisper-1")}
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
        if key := (os.environ.get("GLIDE_STT_API_KEY") or os.environ.get("GLIDE_STT_KEY")):
            headers["Authorization"] = f"Bearer {key}"
        request = urllib.request.Request(self._url, data=b"".join(body), headers=headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return json.load(response)["text"]
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise RuntimeError(f"HTTP speech-to-text failed: {exc}") from exc

    def _transcribe_local(self, wav, language):
        if self._model is None:
            name = os.environ.get("GLIDE_WHISPER_MODEL", "base")
            try:
                from faster_whisper import WhisperModel
                self._model = WhisperModel(name, device="cpu", compute_type="int8")
            except Exception as exc:
                raise RuntimeError(f"faster-whisper model {name!r} is unavailable: {exc}") from exc
        segments, _ = self._model.transcribe(io.BytesIO(wav), language=language)
        return "".join(segment.text for segment in segments).strip()
