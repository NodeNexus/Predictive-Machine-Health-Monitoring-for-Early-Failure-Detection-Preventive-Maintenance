"""Audio sample sources.

AudioFileReader (demo) and LiveMicrophone (live) both implement
AudioInput. WAV files are streamed via the stdlib `wave` module in
fixed-size blocks rather than loaded whole, matching the streaming design
used by the other modalities.
"""
from __future__ import annotations

import wave
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from app.pipelines.common.interfaces import AudioInput, SampleChunk
from app.pipelines.common.live_buffer import LiveSampleBuffer

_DTYPE_BY_SAMPWIDTH = {1: np.uint8, 2: np.int16, 4: np.int32}


class AudioFileReader(AudioInput):
    """Streams samples from a WAV file (DEMO MODE).

    Multi-channel files are downmixed to mono by averaging channels, since
    the analyzer pipeline operates on a single 1-D signal.
    """

    def __init__(self, path: Path | str) -> None:
        self._path = Path(path)
        self._wav: wave.Wave_read | None = None
        self._sample_rate: float = 0.0
        self._channels = 1
        self._sampwidth = 2

    def progress(self) -> tuple[float, float] | None:
        """(position_seconds, total_seconds) of the clip, or None before it is open."""
        if self._wav is None or not self._sample_rate:
            return None
        return self._wav.tell() / self._sample_rate, self._wav.getnframes() / self._sample_rate

    def open(self) -> None:
        if not self._path.is_file():
            raise FileNotFoundError(f"Audio file not found: {self._path}")
        self._wav = wave.open(str(self._path), "rb")
        self._sample_rate = float(self._wav.getframerate())
        self._channels = self._wav.getnchannels()
        self._sampwidth = self._wav.getsampwidth()
        if self._sampwidth not in _DTYPE_BY_SAMPWIDTH:
            raise ValueError(f"Unsupported WAV sample width: {self._sampwidth} bytes ({self._path})")

    def read_chunk(self, max_samples: int) -> SampleChunk | None:
        if self._wav is None:
            raise RuntimeError("AudioFileReader.open() must be called first")

        raw = self._wav.readframes(max_samples)
        if not raw:
            return None

        dtype = _DTYPE_BY_SAMPWIDTH[self._sampwidth]
        data = np.frombuffer(raw, dtype=dtype).astype(np.float64)
        if self._channels > 1:
            data = data.reshape(-1, self._channels).mean(axis=1)

        # Normalize to [-1, 1] using the dtype's full range, so features
        # are comparable across different bit depths.
        max_val = float(np.iinfo(dtype).max) if dtype != np.uint8 else 127.5
        offset = 128.0 if dtype == np.uint8 else 0.0
        normalized = (data - offset) / max_val

        return SampleChunk(
            samples=normalized,
            sample_rate=self._sample_rate,
            timestamp=datetime.now(timezone.utc),
            metadata={"source_file": str(self._path), "original_channels": self._channels},
        )

    def close(self) -> None:
        if self._wav is not None:
            self._wav.close()
            self._wav = None

    @property
    def sample_rate(self) -> float:
        return self._sample_rate

    @property
    def is_live(self) -> bool:
        return False

    @property
    def source_description(self) -> str:
        return f"demo:{self._path}"


class LiveMicrophone(AudioInput):
    """Live microphone input through PortAudio (`sounddevice`, optional: requirements-live.txt).

    `open()` raises ConnectionError when the driver or the microphone is missing - a connected state is never
    fabricated. Audio is only held in a short memory buffer for feature extraction; it is never written to disk.
    """

    def __init__(self, device_id: int | str | None = None, sample_rate: float = 16000.0) -> None:
        self._device_id = device_id
        self._sample_rate = sample_rate
        self._buffer: LiveSampleBuffer | None = None
        self._stream = None
        self._name = str(device_id) if device_id is not None else "default"

    def open(self) -> None:
        try:
            import sounddevice as sd
        except (ImportError, OSError) as exc:
            raise ConnectionError("Microphone driver not installed (pip install -r requirements-live.txt)") from exc

        buffer = LiveSampleBuffer(max_samples=int(self._sample_rate * 3))

        def on_audio(indata, _frames, _time, _status) -> None:
            buffer.push(indata[:, 0].astype(np.float64))

        try:
            self._name = str(sd.query_devices(self._device_id, "input")["name"])
            stream = sd.InputStream(
                device=self._device_id, samplerate=self._sample_rate, channels=1, dtype="float32", callback=on_audio
            )
            stream.start()
        except (sd.PortAudioError, ValueError) as exc:
            raise ConnectionError(f"Microphone could not be opened: {exc}") from exc
        self._buffer, self._stream = buffer, stream

    def read_chunk(self, max_samples: int) -> SampleChunk | None:
        if self._buffer is None:
            raise RuntimeError("LiveMicrophone.open() must be called first")
        samples = self._buffer.take(max_samples, timeout=max_samples / self._sample_rate + 2.0)
        return SampleChunk(samples=samples, sample_rate=self._sample_rate, timestamp=datetime.now(timezone.utc))

    def close(self) -> None:
        if self._stream is not None:
            self._stream.abort()
            self._stream.close()
            self._stream = None
        self._buffer = None

    @property
    def sample_rate(self) -> float:
        return self._sample_rate

    @property
    def is_live(self) -> bool:
        return True

    @property
    def source_description(self) -> str:
        return f"live:microphone({self._name})"
