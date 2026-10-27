"""LIVE MODE sensor loops: connect, analyse, and reconnect one real sensor each.

All blocking work (device I/O and feature extraction) runs in worker threads, so a slow or unplugged sensor never
stalls the API or the other sensors.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np

from app.anomaly.baseline import BaselineStats
from app.core.config import settings
from app.core.logging import get_logger
from app.fusion.adapters import acoustic_feature_dict, thermal_feature_dict, vibration_feature_dict
from app.models.schemas import LiveStartRequest
from app.pipelines.acoustic.analyzer import AcousticAnalyzer
from app.pipelines.acoustic.readers import LiveMicrophone
from app.pipelines.thermal.analyzer import ThermalAnalyzer
from app.pipelines.thermal.readers import LiveThermalCamera
from app.pipelines.vibration.analyzer import VibrationAnalyzer
from app.pipelines.vibration.readers import LiveVibrationSensor

if TYPE_CHECKING:
    from app.services.demo_runner import _ModalityRuntime

logger = get_logger("live_inputs")
_WAVEFORM_BUCKETS = 120


@dataclass
class LiveTuning:
    min_observations: int
    camera: LiveThermalCamera | None = None  # the open camera, for the dashboard's live picture


def apply_std_floor(stats: BaselineStats, relative: float) -> None:
    for stat in stats.feature_stats.values():
        stat.std = max(stat.std, relative * abs(stat.mean), 1e-9)


def waveform_envelope(samples: np.ndarray) -> list[float]:
    """Min/max per time bucket: a short trace that keeps every peak of the signal."""
    buckets = np.array_split(samples, min(_WAVEFORM_BUCKETS, len(samples)))
    return [round(float(v), 5) for bucket in buckets for v in (bucket.min(), bucket.max())]


async def in_thread(function: Callable, *args):
    """asyncio.to_thread that, when cancelled, first lets the running call finish: a device must never be closed
    while another thread is still reading from it. All device calls are time-bounded."""
    call = asyncio.ensure_future(asyncio.to_thread(function, *args))
    try:
        return await asyncio.shield(call)
    except asyncio.CancelledError:
        await asyncio.wait([call])
        if not call.cancelled():
            call.exception()  # mark as seen; the session is ending, so the outcome no longer matters
        raise


def _make_reader(modality: str, request: LiveStartRequest):
    if modality == "acoustic":
        return LiveMicrophone(request.microphone_device, sample_rate=settings.audio_default_sample_rate)
    if modality == "vibration":
        return LiveVibrationSensor(request.vibration_port, baud_rate=request.vibration_baud, axis=request.vibration_axis)
    return LiveThermalCamera(request.camera_index)


def _make_step(modality: str, reader) -> Callable:
    """A blocking function that reads the next piece of signal and returns ([(feature dict, features)], waveform)."""
    if modality == "thermal":
        camera_analyzer = ThermalAnalyzer(hotspot_percentile=settings.thermal_hotspot_percentile)

        def camera_step():
            evidence = camera_analyzer.process_frame(reader.read_frame(), reader.source_description)
            return [(thermal_feature_dict(evidence.features), evidence.features)], None

        return camera_step

    if modality == "vibration":
        window, overlap, to_dict = settings.vibration_window_seconds, settings.vibration_window_overlap, vibration_feature_dict
        analyzer = VibrationAnalyzer(reader.sample_rate, window_seconds=window, overlap=overlap, band_type=settings.octave_mode)
    else:
        window, overlap, to_dict = settings.audio_window_seconds, settings.audio_window_overlap, acoustic_feature_dict
        analyzer = AcousticAnalyzer(
            reader.sample_rate, window_seconds=window, overlap=overlap, n_mfcc=settings.mfcc_n_coeffs,
            fft_size=settings.fft_size, hop_length=settings.stft_hop, band_type=settings.octave_mode,
        )
    hop = max(1, int(round(reader.sample_rate * window * (1 - overlap))))

    def sample_step():
        chunk = reader.read_chunk(hop)
        evidences = analyzer.process_chunk(chunk, reader.source_description)
        return [(to_dict(e.features), e.features) for e in evidences], waveform_envelope(chunk.samples)

    return sample_step


async def run_live_input(runtime: _ModalityRuntime, request: LiveStartRequest) -> None:
    """Runs until cancelled. A lost sensor clears its readings (nothing stale is shown) and is retried."""
    modality = runtime.modality
    base = {"detail": None, "learned": 0.0, "sample_rate": None, "simulated": False, "waveform": None}
    runtime.input = {**base, "state": "connecting"}
    while True:
        reader = _make_reader(modality, request)
        try:
            await in_thread(reader.open)
            step = _make_step(modality, reader)
            runtime.source_description = reader.source_description
            if modality == "thermal":
                runtime.live.camera = reader
            logger.info(f"Live {modality} connected: {reader.source_description}")
            while True:
                results, waveform = await in_thread(step)
                for feature_dict, features in results:
                    runtime.ingest(feature_dict, features)
                learned = 1.0 if runtime.stats else runtime.estimator.observation_count / runtime.min_observations
                runtime.input = {
                    **base,
                    "state": "monitoring" if runtime.stats else "learning",
                    "learned": round(learned, 3),
                    "sample_rate": getattr(reader, "sample_rate", None),
                    "simulated": getattr(reader, "is_simulated", False),
                    "waveform": waveform,
                }
                if modality == "thermal":
                    await asyncio.sleep(1.0 / settings.thermal_processing_fps)
        except ConnectionError as exc:
            message = str(exc)
        except Exception as exc:  # noqa: BLE001 - one failing sensor must not end the session
            logger.exception(f"Live {modality} failed")
            message = f"Unexpected sensor problem: {exc}"
        finally:
            if runtime.live is not None:
                runtime.live.camera = None
            await in_thread(reader.close)
        if runtime.input.get("detail") != message:
            logger.warning(f"Live {modality} unavailable: {message}")
        runtime.latest_features = runtime.latest_rich_features = None
        runtime.input = {**base, "state": "error", "detail": message}
        await asyncio.sleep(settings.live_reconnect_seconds)
