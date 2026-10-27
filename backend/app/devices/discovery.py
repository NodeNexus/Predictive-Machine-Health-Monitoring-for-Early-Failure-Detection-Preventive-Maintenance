"""Device discovery: genuinely probes for hardware, never fabricates a
connected state.

Thermal cameras are probed via OpenCV (already a dependency) since USB/UVC
cameras enumerate as OpenCV VideoCapture indices on most platforms.
Microphones are listed through PortAudio. A serial port alone does not prove
that a vibration sensor is attached, so that is only confirmed by Live mode.
"""
from __future__ import annotations

from typing import Literal

import cv2
from pydantic import BaseModel

from app.core.logging import get_logger

logger = get_logger("device_discovery")


class DeviceProbeResult(BaseModel):
    device_type: Literal["thermal_camera", "vibration_sensor", "microphone"]
    connection_type: str | None
    identifier: str
    status: Literal["connected", "not_connected"]
    configuration: dict = {}
    note: str | None = None


def probe_thermal_cameras(max_index: int = 3) -> list[DeviceProbeResult]:
    results: list[DeviceProbeResult] = []
    for index in range(max_index):
        cap = cv2.VideoCapture(index)
        try:
            if cap.isOpened():
                width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
                height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
                fps = cap.get(cv2.CAP_PROP_FPS)
                results.append(
                    DeviceProbeResult(
                        device_type="thermal_camera",
                        connection_type="usb",
                        identifier=f"usb:{index}",
                        status="connected",
                        configuration={"width": width, "height": height, "fps": fps},
                    )
                )
        except cv2.error as exc:
            logger.warning(f"Error probing camera index {index}: {exc}")
        finally:
            cap.release()

    if not results:
        results.append(
            DeviceProbeResult(
                device_type="thermal_camera",
                connection_type="usb",
                identifier="usb:0",
                status="not_connected",
                note="No USB/UVC camera responded on the probed indices.",
            )
        )
    return results


def list_serial_ports() -> list[tuple[str, str]]:
    """(port, description) of every serial port; empty when the optional serial driver is not installed."""
    try:
        from serial.tools import list_ports
    except ImportError:
        return []
    return [(port.device, port.description) for port in list_ports.comports()]


def list_microphones(refresh: bool = False) -> list[tuple[int, str]]:
    """(index, name) of the audio inputs of the default host API; empty without driver or microphone.

    `refresh` makes PortAudio look again for newly plugged devices. Never use it while a stream is open."""
    try:
        import sounddevice as sd
    except (ImportError, OSError):
        return []
    try:
        if refresh:
            sd._terminate()
            sd._initialize()
        host = sd.default.hostapi
        mapper = ("microsoft sound mapper", "primary sound capture")  # aliases of a real device, listed anyway
        return [
            (index, device["name"])
            for index, device in enumerate(sd.query_devices())
            if device["max_input_channels"] > 0 and device["hostapi"] == host and not device["name"].lower().startswith(mapper)
        ]
    except sd.PortAudioError as exc:
        logger.warning(f"Error listing microphones: {exc}")
        return []


def probe_vibration_sensors() -> list[DeviceProbeResult]:
    ports = [port for port, _ in list_serial_ports()]
    return [
        DeviceProbeResult(
            device_type="vibration_sensor",
            connection_type=None,
            identifier="daq:0",
            status="not_connected",
            configuration={"serial_ports": ports},
            note=(
                "Serial ports exist, but only starting Live mode can confirm that one is a vibration sensor."
                if ports
                else "No serial port found."
            ),
        )
    ]


def probe_microphones() -> list[DeviceProbeResult]:
    microphones = list_microphones()
    if not microphones:
        return [
            DeviceProbeResult(
                device_type="microphone", connection_type=None, identifier="mic:0", status="not_connected",
                note="No microphone found, or the audio driver (requirements-live.txt) is not installed.",
            )
        ]
    return [
        DeviceProbeResult(
            device_type="microphone", connection_type="audio", identifier=f"mic:{name}", status="connected",
            configuration={"index": index, "name": name},
        )
        for index, name in microphones
    ]


def discover_all() -> list[DeviceProbeResult]:
    return [*probe_thermal_cameras(), *probe_vibration_sensors(), *probe_microphones()]
