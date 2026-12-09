"""IoT: boards send readings and pick up commands; pages read the readings and send commands.

The board always calls the server, never the other way round: a board sits on a home or school
WiFi (192.168.x.x) that a cloud server cannot reach, but the board can always reach the server.

  Board  POST /api/iot/device/{id}/telemetry      {"data": {"temp": 27.5, ...}}   readings
  Board  GET  /api/iot/device/{id}/command/next                                   one waiting command
  Page   GET  /api/iot/device/{id}/telemetry                                      latest readings
  Page   POST /api/iot/device/{id}/led             {"state": 1 | 0 | "auto"}      queue an LED command

  (Older, still served: POST /iot/telemetry with device_id in the body; GET /iot/device/{id}/latest;
   POST /iot/device/{id}/command.)

ponytail: readings and commands live in memory, so a restart forgets them; boards resend within
seconds, so for live data that is fine.
"""
import time
from typing import Any, Dict

from fastapi import APIRouter, Body
from fastapi.responses import JSONResponse

from app.models.schemas import Command, Telemetry

router = APIRouter()

IOT_LATEST: Dict[str, Dict[str, Any]] = {}
IOT_PENDING_CMD: Dict[str, Dict[str, Any]] = {}
IOT_SEEN: Dict[str, int] = {}   # device_id -> last time the board called in (readings or command check)

MAX_FIELDS = 32          # readings per message; a board sends a handful
STALE_AFTER_S = 15       # no reading for this long: the page says the board is offline


def _store(device_id: str, data: Dict[str, Any], ts: int | None) -> Dict[str, Any]:
    now = int(time.time())
    IOT_SEEN[device_id] = now
    data = dict(list((data or {}).items())[:MAX_FIELDS])
    IOT_LATEST[device_id] = {"device_id": device_id, "ts": ts or now, "data": data, "server_ts": now}
    return {"ok": True, "device_id": device_id, "server_ts": now}


# ── Boards ───────────────────────────────────────────────────────────────

@router.post("/iot/telemetry")
def iot_telemetry(payload: Telemetry):
    return _store(payload.device_id, payload.data, payload.ts)


@router.post("/iot/device/{device_id}/telemetry")
def iot_device_telemetry(device_id: str, body: Dict[str, Any] = Body(default={})):
    """What the Firmware Studio sketch sends: {"device_id": ..., "data": {...}}. A flat body
    ({"temp": 27.5}) is taken as the readings themselves."""
    data = body.get("data") if isinstance(body.get("data"), dict) else {
        k: v for k, v in body.items() if k not in ("device_id", "ts")}
    ts = body.get("ts") if isinstance(body.get("ts"), int) else None
    return _store(device_id, data, ts)


@router.get("/iot/device/{device_id}/command/next")
def iot_get_next_command(device_id: str):
    IOT_SEEN[device_id] = int(time.time())
    cmd = IOT_PENDING_CMD.pop(device_id, None)
    return {"ok": True, "cmd": cmd}


# ── Pages ────────────────────────────────────────────────────────────────

@router.get("/iot/device/{device_id}/telemetry")
def iot_device_latest_telemetry(device_id: str):
    """The latest readings, and whether they are fresh. 404 until the board has sent any."""
    latest = IOT_LATEST.get(device_id)
    if not latest:
        return JSONResponse({"ok": False, "online": False, "device_id": device_id,
                             "error": f"No readings from {device_id} yet. Is the board powered, on WiFi, "
                                      "and flashed with telemetry firmware using this Device ID?"},
                            status_code=404)
    age = int(time.time()) - latest["server_ts"]
    return {"ok": True, "online": age <= STALE_AFTER_S, "age_s": age, **latest}


@router.get("/iot/device/{device_id}/latest")
def iot_latest(device_id: str):
    return {"ok": True, "latest": IOT_LATEST.get(device_id)}


@router.post("/iot/device/{device_id}/led")
def iot_led(device_id: str, body: Dict[str, Any] = Body(default={})):
    """Queues an LED command; the board picks it up on its next check (every few seconds).
    Only the newest command waits: pressing ON then OFF quickly ends with OFF.
    state: 1 (on), 0 (off), or "auto" (hand the LED back to the program's own code)."""
    raw = body.get("state", 0)
    if isinstance(raw, str) and raw.strip().lower() == "auto":
        state: Any = "auto"
    else:
        try:
            state = 1 if int(raw) else 0
        except (TypeError, ValueError):
            return JSONResponse({"ok": False, "error": 'state must be 0, 1 or "auto"'}, status_code=400)
    now = int(time.time())
    cmd = {"cmd_id": f"led-{now}", "ts": now, "action": "led", "state": state}
    IOT_PENDING_CMD[device_id] = cmd
    online = now - IOT_SEEN.get(device_id, 0) <= STALE_AFTER_S
    return {"ok": True, "queued": cmd, "board_online": online,
            "message": ("Sent. The board switches the LED within a few seconds." if online else
                        "Queued, but the board has not checked in recently, so it may be offline.")}


@router.post("/iot/device/{device_id}/command")
def iot_set_command(device_id: str, payload: Command):
    now = int(time.time())
    cmd = {
        "cmd_id": payload.cmd_id or f"cmd-{now}",
        "ts": payload.ts or now,
        "action": payload.action,
        "Stembotix": payload.Stembotix,
    }
    IOT_PENDING_CMD[device_id] = cmd
    return {"ok": True, "queued": cmd}
