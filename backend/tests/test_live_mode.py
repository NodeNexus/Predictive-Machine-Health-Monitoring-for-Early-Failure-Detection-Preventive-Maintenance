"""Live mode with stand-in hardware: a local TCP sensor, a fake camera and a fake audio driver."""
import socket
import sys
import threading
import time
import types

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.anomaly.baseline import BaselineStats, FeatureStat
from app.core.config import settings
from app.main import app
from app.pipelines.acoustic.readers import LiveMicrophone
from app.pipelines.common.live_buffer import LiveSampleBuffer
from app.pipelines.thermal import readers as thermal_readers
from app.pipelines.thermal.readers import LiveThermalCamera
from app.pipelines.vibration.readers import LiveVibrationSensor
from app.services.live_inputs import apply_std_floor, waveform_envelope

pytest.importorskip("serial")


class TcpSensor:
    """Sends x,y,z lines at a fixed rate; `amplitude` can be changed while running."""

    def __init__(self, rate: int = 500, header: str = "# rate=500\n", garbage: bool = False) -> None:
        self.rate, self.header, self.garbage, self.amplitude = rate, header, garbage, 0.1
        self.server = socket.create_server(("127.0.0.1", 0))
        self.url = f"socket://127.0.0.1:{self.server.getsockname()[1]}"
        self.client: socket.socket | None = None
        self.stopped = False
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        rng = np.random.default_rng(1)
        while not self.stopped:
            try:
                self.client, _ = self.server.accept()
                begin, sent, next_header = time.monotonic(), 0, 0.0
                while not self.stopped:
                    if time.monotonic() >= next_header:
                        self.client.sendall(self.header.encode())
                        next_header = time.monotonic() + 0.5
                    due = int((time.monotonic() - begin) * self.rate)
                    for n in range(sent, due):
                        z = 1.0 + self.amplitude * np.sin(2 * np.pi * 25 * n / self.rate) + rng.normal(0, 0.01)
                        self.client.sendall(b"??\n" if self.garbage else f"0.0,0.0,{z:.4f}\n".encode())
                    sent = due
                    time.sleep(0.02)
            except OSError:
                continue

    def drop_client(self) -> None:
        self.client.close()

    def close(self) -> None:
        self.stopped = True
        self.server.close()
        if self.client:
            self.client.close()


@pytest.fixture
def sensor():
    s = TcpSensor()
    yield s
    s.close()


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(settings, "live_enabled", True)
    monkeypatch.setattr(settings, "live_reconnect_seconds", 0.2)
    with TestClient(app) as c:
        yield c
        c.post("/api/demo/stop")


def _machine(client: TestClient) -> str:
    return client.post("/api/machines", json={"machine_name": "live test"}).json()["machine_id"]


def _until(ws, condition, seconds: float = 25.0) -> dict:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        message = ws.receive_json()
        if condition(message):
            return message
    raise AssertionError("condition not reached; last message: " + str(message)[:600])


def test_buffer_drops_oldest_and_reports_silence():
    buffer = LiveSampleBuffer(max_samples=10)
    for start in range(0, 40, 5):
        buffer.push(np.arange(start, start + 5, dtype=float))
    assert buffer.take(4, timeout=0.1).tolist() == [30, 31, 32, 33]
    with pytest.raises(ConnectionError, match="stopped sending"):
        buffer.take(100, timeout=0.05)
    buffer.fail("cable pulled")
    with pytest.raises(ConnectionError, match="cable pulled"):
        buffer.take(100, timeout=5)


def test_std_floor_and_waveform_keep_real_values():
    stat = FeatureStat(mean=10, std=0, p5=10, p95=10, min=10, max=10)
    stats = BaselineStats(modality="thermal", feature_stats={"a": stat}, observation_count=5)
    apply_std_floor(stats, 0.03)
    assert stat.std == pytest.approx(0.3)
    signal = np.zeros(1000)
    signal[437] = 0.9
    assert max(waveform_envelope(signal)) == 0.9


def test_simulated_sensor_is_always_labelled():
    s = TcpSensor(header="# simulated\n# rate=500\n")
    reader = LiveVibrationSensor(s.url)
    try:
        reader.open()
        assert reader.is_simulated and reader.sample_rate == 500
        assert reader.source_description.endswith("SIMULATED")
    finally:
        reader.close()
        s.close()


@pytest.mark.parametrize("header,expected", [("# rate=500\n", (500, 500)), ("", (450, 550))])
def test_vibration_reader_removes_gravity_and_finds_rate(header, expected):
    s = TcpSensor(header=header)
    reader = LiveVibrationSensor(s.url)
    try:
        reader.open()
        assert expected[0] <= reader.sample_rate <= expected[1]
        reader.read_chunk(250)
        samples = reader.read_chunk(500).samples
        assert abs(samples.mean()) < 0.01  # the 1 g offset is gone
        assert np.sqrt(np.mean(samples**2)) == pytest.approx(0.1 / np.sqrt(2), rel=0.15)  # the vibration is not
        assert not reader.is_simulated
    finally:
        reader.close()
        s.close()


def test_vibration_reader_rejects_a_port_without_readable_samples():
    s = TcpSensor(garbage=True)
    reader = LiveVibrationSensor(s.url)
    try:
        with pytest.raises(ConnectionError, match="no readable samples"):
            reader.open()
    finally:
        s.close()


def test_microphone_reader_with_fake_driver(monkeypatch):
    class Stream:
        def __init__(self, callback, **_):
            self.callback = callback

        def start(self):
            self.callback(np.full((800, 1), 0.25, dtype=np.float32), 800, None, None)

        def abort(self): ...

        def close(self): ...

    fake = types.SimpleNamespace(
        PortAudioError=RuntimeError, InputStream=Stream, query_devices=lambda *_: {"name": "Test Mic"}
    )
    monkeypatch.setitem(sys.modules, "sounddevice", fake)
    mic = LiveMicrophone(1)
    mic.open()
    assert mic.read_chunk(800).samples.tolist() == [0.25] * 800
    assert mic.source_description == "live:microphone(Test Mic)"
    mic.close()


class FakeCapture:
    alive = True

    def __init__(self, index):
        self.count = 0

    def isOpened(self):
        return True

    def read(self):
        time.sleep(0.01)
        self.count += 1
        return (True, np.full((60, 80, 3), self.count % 250, np.uint8)) if FakeCapture.alive else (False, None)

    def release(self): ...


def test_camera_returns_newest_frame_and_reports_loss(monkeypatch):
    monkeypatch.setattr(FakeCapture, "alive", True)
    monkeypatch.setattr(thermal_readers.cv2, "VideoCapture", FakeCapture)
    camera = LiveThermalCamera(0)
    camera.open()
    first = camera.read_frame().image[0, 0, 0]
    time.sleep(0.3)
    assert camera.read_frame().image[0, 0, 0] - first >= 5  # skipped ahead instead of queueing
    assert camera.latest_jpeg()[1].startswith(b"\xff\xd8")
    FakeCapture.alive = False
    with pytest.raises(ConnectionError):
        for _ in range(5):
            camera.read_frame()
    camera.close()


def test_live_mode_is_off_by_default(monkeypatch):
    assert type(settings).model_fields["live_enabled"].default is False
    monkeypatch.setattr(settings, "live_enabled", False)
    with TestClient(app) as c:
        assert c.get("/api/live/inputs").json() == {"enabled": False, "microphones": [], "cameras": [], "serial_ports": []}
        assert c.post("/api/live/start", json={"machine_id": "x", "microphone_device": 0}).status_code == 403
        assert c.get("/api/live/camera").status_code == 403


def test_start_validation(client):
    machine = _machine(client)
    assert client.post("/api/live/start", json={"machine_id": machine}).status_code == 400
    assert client.post("/api/live/start", json={"machine_id": "nope", "camera_index": 0}).status_code == 404
    assert client.post("/api/live/start", json={"machine_id": machine, "vibration_port": "C:/secret.txt"}).status_code == 422
    assert client.post("/api/live/relearn").status_code == 409


def test_full_session_learns_alarms_recovers_and_reconnects(client, sensor):
    body = {"machine_id": _machine(client), "vibration_port": sensor.url, "calibration_seconds": 10}
    with client.websocket_connect("/ws/telemetry") as ws:
        assert client.post("/api/live/start", json=body).json()["mode"] == "live"
        assert client.post("/api/live/start", json=body).status_code == 409
        learned = _until(ws, lambda m: m["inputs"]["vibration"]["state"] == "monitoring")
        assert learned["mode"] == "live" and learned["ml_fusion"] is None
        assert "ml_prediction" not in learned["vibration"]
        assert _until(ws, lambda m: m["health"] and m["health"]["status"] != "unknown")["health"]["status"] == "normal"

        sensor.amplitude = 0.5
        alarm = _until(ws, lambda m: any(e["type"] == "event_started" for e in m["events"]))
        assert any(e["feature"] == "rms" and e["deviation"] > 5 for e in alarm["health"]["evidence"])
        sensor.amplitude = 0.1
        _until(ws, lambda m: any(e["type"] == "event_cleared" for e in m["events"]))

        sensor.drop_client()
        lost = _until(ws, lambda m: m["inputs"]["vibration"]["state"] == "error")
        assert lost["vibration"] is None and lost["inputs"]["vibration"]["detail"]
        _until(ws, lambda m: m["inputs"]["vibration"]["state"] == "monitoring")  # baseline survives the reconnect

        assert client.post("/api/live/relearn").status_code == 200
        _until(ws, lambda m: m["inputs"]["vibration"]["state"] == "learning")
        stopped = client.post("/api/demo/stop").json()
        assert stopped["running"] is False and stopped["mode"] == "demo"
