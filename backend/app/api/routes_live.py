import asyncio

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.core.config import settings
from app.database.models import Machine
from app.devices.discovery import list_microphones, list_serial_ports, probe_thermal_cameras
from app.models.schemas import DemoStatusOut, LiveStartRequest
from app.services.demo_runner import demo_runner

router = APIRouter(prefix="/api/live", tags=["live"])


def _require_enabled() -> None:
    if not settings.live_enabled:
        raise HTTPException(status_code=403, detail="Live mode is switched off on this server (set IDEALAB_LIVE_ENABLED=1).")


@router.get("/inputs")
def live_inputs() -> dict:
    """Sensors that can be selected now. Cameras are not probed while a session runs, because probing opens them."""
    if not settings.live_enabled:
        return {"enabled": False, "microphones": [], "cameras": [], "serial_ports": []}
    idle = not demo_runner.is_running
    cameras = [c for c in probe_thermal_cameras() if c.status == "connected"] if idle else []
    return {
        "enabled": True,
        "microphones": [{"index": i, "name": name} for i, name in list_microphones(refresh=idle)],
        "cameras": [
            {
                "index": int(c.identifier.split(":")[1]),
                "name": f"Camera {c.identifier.split(':')[1]} ({c.configuration['width']}x{c.configuration['height']})",
            }
            for c in cameras
        ],
        "serial_ports": [{"port": port, "name": name} for port, name in list_serial_ports()],
    }


@router.post("/start", response_model=DemoStatusOut, dependencies=[Depends(_require_enabled)])
async def start_live(payload: LiveStartRequest, db: Session = Depends(get_db)) -> DemoStatusOut:
    if payload.microphone_device is None and payload.camera_index is None and payload.vibration_port is None:
        raise HTTPException(status_code=400, detail="Select at least one sensor.")
    if db.get(Machine, payload.machine_id) is None:
        raise HTTPException(status_code=404, detail="Machine not found")
    if demo_runner.is_running:
        raise HTTPException(status_code=409, detail="A session is already running")
    return await demo_runner.start_live(payload)


@router.post("/relearn", response_model=DemoStatusOut, dependencies=[Depends(_require_enabled)])
async def relearn_normal() -> DemoStatusOut:
    if demo_runner.status().mode != "live":
        raise HTTPException(status_code=409, detail="No live session is running")
    demo_runner.relearn_live()
    return demo_runner.status()


@router.get("/camera", dependencies=[Depends(_require_enabled)])
async def live_camera() -> StreamingResponse:
    """The live camera picture as an MJPEG stream, for an <img> element. Ends with the session."""
    session_id = demo_runner.status().session_id
    if demo_runner.status().mode != "live":
        raise HTTPException(status_code=404, detail="No live camera")

    async def frames():
        last = -1
        while demo_runner.status().session_id == session_id:
            latest = await asyncio.to_thread(demo_runner.live_camera_jpeg)
            if latest is not None and latest[0] != last:
                last = latest[0]
                yield b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + latest[1] + b"\r\n"
            await asyncio.sleep(0.07)

    return StreamingResponse(frames(), media_type="multipart/x-mixed-replace; boundary=frame")
