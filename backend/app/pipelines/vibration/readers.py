"""Vibration sample sources.

IMSVibrationDatasetReader (demo) and LiveVibrationSensor (live) both
implement VibrationInput. Files are loaded one at a time (not the whole
test set at once) to keep memory bounded, matching the streaming design
used everywhere else.
"""
from __future__ import annotations

import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from scipy.signal import lfilter

from app.core.logging import get_logger
from app.pipelines.common.live_buffer import LiveSampleBuffer
from app.pipelines.common.interfaces import SampleChunk, VibrationInput

logger = get_logger("vibration.readers")


class IMSVibrationDatasetReader(VibrationInput):
    """Streams one channel of the IMS run-to-failure dataset.

    Each file on disk is a 20,480-point, tab-separated 1-second snapshot
    (see docs/history/DATASETS.md). `channel` selects which column (0-indexed) to
    stream - e.g. channel 0 = bearing 1 in the 4-channel test sets.

    `start_file`/`end_file` optionally bound playback to a sorted-file-index
    range (both inclusive, 0-indexed) - e.g. to hold a demo within a known
    stable segment, or to focus on a known-degraded segment, of an
    otherwise very long run-to-failure sequence. Default behavior (both
    None) is unchanged: stream every file in the directory, exactly as
    before this option existed.
    """

    def __init__(
        self,
        test_dir: Path | str,
        channel: int,
        sample_rate: float = 20000.0,
        start_file: int | None = None,
        end_file: int | None = None,
    ) -> None:
        self._test_dir = Path(test_dir)
        self._channel = channel
        self._sample_rate = sample_rate
        self._start_file = start_file
        self._end_file = end_file
        self._files: list[Path] = []
        self._file_index = 0
        self._buffer = np.empty(0, dtype=np.float64)

    def open(self) -> None:
        if not self._test_dir.is_dir():
            raise FileNotFoundError(f"IMS test directory not found: {self._test_dir}")
        all_files = sorted(p for p in self._test_dir.iterdir() if p.is_file())
        if not all_files:
            raise FileNotFoundError(f"No data files found in {self._test_dir}")

        start = self._start_file or 0
        end = self._end_file if self._end_file is not None else len(all_files) - 1
        if start < 0 or end >= len(all_files) or start > end:
            raise ValueError(
                f"Invalid file range [{start}, {end}] for {self._test_dir} "
                f"({len(all_files)} files available, indices 0..{len(all_files) - 1})"
            )

        self._files = all_files[start : end + 1]
        self._file_index = 0
        self._buffer = np.empty(0, dtype=np.float64)

    def _load_next_file(self) -> bool:
        if self._file_index >= len(self._files):
            return False
        path = self._files[self._file_index]
        self._file_index += 1
        data = np.loadtxt(path, dtype=np.float64)
        if data.ndim == 1:
            data = data.reshape(-1, 1)
        if self._channel >= data.shape[1]:
            raise ValueError(
                f"Channel {self._channel} requested but {path.name} only has {data.shape[1]} channel(s)"
            )
        self._buffer = np.concatenate([self._buffer, data[:, self._channel]])
        return True

    def read_chunk(self, max_samples: int) -> SampleChunk | None:
        while len(self._buffer) < max_samples:
            if not self._load_next_file():
                break
        if len(self._buffer) == 0:
            return None

        n = min(max_samples, len(self._buffer))
        samples = self._buffer[:n].copy()
        self._buffer = self._buffer[n:]

        return SampleChunk(
            samples=samples,
            sample_rate=self._sample_rate,
            timestamp=datetime.now(timezone.utc),
            metadata={
                "test_dir": str(self._test_dir),
                "channel": self._channel,
                "files_consumed": self._file_index,
                "total_files": len(self._files),
            },
        )

    def close(self) -> None:
        self._buffer = np.empty(0, dtype=np.float64)

    @property
    def sample_rate(self) -> float:
        return self._sample_rate

    @property
    def is_live(self) -> bool:
        return False

    @property
    def source_description(self) -> str:
        range_suffix = ""
        if self._start_file is not None or self._end_file is not None:
            range_suffix = f"[{self._start_file or 0}:{self._end_file if self._end_file is not None else '-1'}]"
        return f"demo:{self._test_dir}#channel{self._channel}{range_suffix}"


class NoReadableSamples(ConnectionError):
    """The port is open, but what arrives is not usable vibration data."""


class LiveVibrationSensor(VibrationInput):
    """Live accelerometer over a serial port or `socket://host:port` (`pyserial`, optional: requirements-live.txt).

    Line protocol, as sent by deploy/sensor/vibration_sensor/vibration_sensor.ino:
      - one sample per line: `z`, or `x,y,z` (comma, semicolon, space or tab separated numbers)
      - optional header lines: `# rate=1000` (samples per second) and `# simulated` (shown on the dashboard), repeated
        at least once a second because serial drivers discard what arrives while the port is being opened
    Without a rate header the rate is measured from the arriving samples. The slowly varying part of the signal
    (gravity, sensor offset) is removed, so the features describe vibration only.
    """

    def __init__(self, device_id: str, baud_rate: int = 115200, axis: int = 2, sample_rate: float | None = None) -> None:
        self._device_id = device_id
        self._baud_rate = baud_rate
        self._axis = axis
        self._sample_rate = sample_rate or 0.0
        self._simulated = False
        self._port = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._buffer: LiveSampleBuffer | None = None
        self._filter_state: np.ndarray | None = None

    def open(self) -> None:
        try:
            import serial
        except ImportError as exc:
            raise ConnectionError("Serial driver not installed (pip install -r requirements-live.txt)") from exc
        try:
            self._port = serial.serial_for_url(self._device_id, baudrate=self._baud_rate, timeout=0.2)
        except (serial.SerialException, OSError, ValueError) as exc:
            logger.debug(f"Vibration port failed: {exc}")
            raise ConnectionError(f"Vibration sensor not reachable on {self._device_id} (unplugged, or in use by another program)") from exc
        try:
            leftover, pending = self._detect_stream()
        except NoReadableSamples:
            self.close()
            raise
        except (serial.SerialException, OSError) as exc:
            self.close()
            raise ConnectionError("Vibration sensor disconnected") from exc
        self._buffer = LiveSampleBuffer(max_samples=max(int(self._sample_rate * 3), 1))
        if pending:
            self._buffer.push(np.array(pending))
        self._stop.clear()
        self._thread = threading.Thread(target=self._capture, args=(leftover,), daemon=True, name="vibration-capture")
        self._thread.start()

    def _parse(self, line: bytes) -> float | None:
        text = line.decode("ascii", errors="ignore").strip()
        if text.startswith("#"):
            header = text[1:].strip().lower()
            if header == "simulated":
                self._simulated = True
            elif header.startswith("rate="):
                try:
                    rate = float(header[5:])
                except ValueError:
                    return None
                if 50 <= rate <= 50000:
                    self._sample_rate = rate
            return None
        try:
            values = [float(v) for v in text.replace(";", " ").replace(",", " ").split()]
        except ValueError:
            return None  # partial or garbled line
        if not values:
            return None
        value = values[min(self._axis, len(values) - 1)]
        return value if np.isfinite(value) else None

    def _detect_stream(self) -> tuple[bytes, list[float]]:
        """Read ~1.5 s after the first sample to confirm that a sensor is really talking and at which rate."""
        rest, samples = b"", []
        first: float | None = None
        last = 0.0
        measured_from = 0
        deadline = time.monotonic() + 5.0  # many boards reboot when the port is opened
        while time.monotonic() < deadline:
            data = self._port.read(max(1, self._port.in_waiting or 1))
            now = time.monotonic()
            *lines, rest = (rest + data).split(b"\n")
            samples += [v for v in map(self._parse, lines) if v is not None]
            if first is None and samples:
                first, measured_from, deadline = now, len(samples), now + 1.5
            if samples:
                last = now
        if first is None or len(samples) < 20:
            raise NoReadableSamples(f"{self._device_id} is open but sends no readable samples (check baud rate and format)")
        if not self._sample_rate:
            self._sample_rate = float(round((len(samples) - measured_from) / max(last - first, 1e-3)))
        if self._sample_rate < 50:
            raise NoReadableSamples(f"Only {self._sample_rate:.0f} samples/s received; at least 50 are needed")
        return rest, samples

    def _capture(self, rest: bytes) -> None:
        buffer, port = self._buffer, self._port
        try:
            while not self._stop.is_set():
                data = port.read(max(1, port.in_waiting or 1))
                if not data:
                    continue
                *lines, rest = (rest + data).split(b"\n")
                values = [v for v in map(self._parse, lines) if v is not None]
                if values:
                    buffer.push(np.array(values))
        except Exception as exc:  # noqa: BLE001 - pyserial raises several types when a cable is pulled
            if not self._stop.is_set():
                logger.warning(f"Vibration sensor lost: {exc}")
                buffer.fail("Vibration sensor disconnected")

    def read_chunk(self, max_samples: int) -> SampleChunk | None:
        if self._buffer is None:
            raise RuntimeError("LiveVibrationSensor.open() must be called first")
        raw = self._buffer.take(max_samples, timeout=max_samples / self._sample_rate + 2.0)
        # One-pole high-pass at 2 Hz, with its state carried over between chunks.
        pole = float(np.exp(-2 * np.pi * 2.0 / self._sample_rate))
        if self._filter_state is None:
            self._filter_state = np.array([-raw[0]])
        samples, self._filter_state = lfilter([1.0, -1.0], [1.0, -pole], raw, zi=self._filter_state)
        return SampleChunk(samples=samples, sample_rate=self._sample_rate, timestamp=datetime.now(timezone.utc))

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
            self._thread = None
        if self._port is not None:
            self._port.close()
            self._port = None
        self._buffer = None
        self._filter_state = None

    @property
    def sample_rate(self) -> float:
        return self._sample_rate

    @property
    def is_live(self) -> bool:
        return True

    @property
    def is_simulated(self) -> bool:
        return self._simulated

    @property
    def source_description(self) -> str:
        return f"live:vibration({self._device_id})" + (" SIMULATED" if self._simulated else "")
