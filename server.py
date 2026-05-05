"""
TPS server — loads device list from devices.json.

Run:
    python setup.py     # one-time, picks which BLE devices to track
    python server.py    # starts the dashboard

Then open http://localhost:8000  (or http://<your-mac-ip>:8000 from your phone).
"""

import asyncio
import json
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path

from bleak import BleakScanner
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel
import uvicorn

from kalman import KalmanRSSI
from fingerprint import FingerprintStore


# =====================================================================
# Tunables (everything that's NOT device-specific lives here)
# =====================================================================
DEVICES_FILE         = Path(__file__).parent / "devices.json"
FINGERPRINT_FILE     = Path(__file__).parent / "fingerprints.json"

PATH_LOSS_N          = 2.5
ZONES                = [("Same Room", 2.0), ("Next Room", 5.0), ("Far Room", 10.0)]
ROOM_STICKINESS      = 3
STALE_TIMEOUT_S      = 30

CAPTURE_DURATION_S   = 12.0
CAPTURE_SAMPLE_EVERY = 0.3
LOCATION_MIN_CONFIDENCE = 0.5

HOST = "0.0.0.0"   # 0.0.0.0 = also accessible from phone on same Wi-Fi
PORT = 8000


# =====================================================================
# Load devices.json
# =====================================================================
def load_devices():
    if not DEVICES_FILE.exists():
        sys.exit(
            f"\n  No {DEVICES_FILE.name} found.\n"
            f"  Run `python setup.py` first to pick which BLE devices to track.\n"
        )
    raw = json.loads(DEVICES_FILE.read_text())
    devices = raw.get("devices", [])
    if not devices:
        sys.exit("devices.json has no devices.")
    # backfill defaults
    for d in devices:
        d.setdefault("tx_power", -59)
        if not d.get("id") or not d.get("label"):
            sys.exit(f"every device needs an id and label: {d}")
        # at least one matcher
        if not (d.get("match_name") or d.get("match_address")):
            sys.exit(f"device {d['id']!r}: need match_name or match_address")
    return devices


DEVICES = load_devices()


# =====================================================================
def is_valid_rssi(rssi):
    return rssi is not None and rssi != 127 and -120 < rssi < 0


def rssi_to_distance(rssi, tx_power):
    if rssi >= 0:
        return 0.1
    return max(0.1, 10 ** ((tx_power - rssi) / (10 * PATH_LOSS_N)))


def classify_zone(d):
    for name, max_d in ZONES:
        if d <= max_d:
            return name
    return "out of range"


def device_matches(device, adv, spec):
    if spec.get("match_address"):
        if device.address and device.address.lower() == spec["match_address"].lower():
            return True
    if spec.get("match_name"):
        name = adv.local_name or device.name or ""
        if spec["match_name"].lower() in name.lower():
            return True
    return False


# =====================================================================
class Tracker:
    def __init__(self, devices):
        self.devices = devices
        self.filters = {d["id"]: KalmanRSSI() for d in devices}
        self.state = {
            d["id"]: {
                "id": d["id"], "label": d["label"], "tx_power": d["tx_power"],
                "raw": None, "filt": None, "dist": None,
                "room": "—", "candidate_room": None, "candidate_count": 0,
                "last_seen": None, "samples": 0, "rejected": 0, "online": False,
            }
            for d in devices
        }
        self.bound_addr = {}
        self.lock = asyncio.Lock()

    async def on_adv(self, device, adv):
        for spec in self.devices:
            if self.bound_addr.get(spec["id"]) == device.address or device_matches(device, adv, spec):
                self.bound_addr.setdefault(spec["id"], device.address)
                async with self.lock:
                    return self._update(spec["id"], adv.rssi)
        return None

    def _update(self, dev_id, rssi):
        s = self.state[dev_id]
        if not is_valid_rssi(rssi):
            s["rejected"] += 1
            return None

        filt = self.filters[dev_id].update(float(rssi))
        dist = rssi_to_distance(filt, s["tx_power"])
        new_room = classify_zone(dist)

        if new_room == s["room"]:
            s["candidate_room"] = None
            s["candidate_count"] = 0
        else:
            if new_room == s["candidate_room"]:
                s["candidate_count"] += 1
            else:
                s["candidate_room"] = new_room
                s["candidate_count"] = 1
            if s["candidate_count"] >= ROOM_STICKINESS or s["room"] == "—":
                s["room"] = new_room
                s["candidate_room"] = None
                s["candidate_count"] = 0

        s.update(raw=float(rssi), filt=filt, dist=dist,
                 last_seen=time.time(), online=True, samples=s["samples"] + 1)
        return self._public(s)

    def _public(self, s):
        return {
            "id": s["id"], "label": s["label"],
            "raw": round(s["raw"], 1) if s["raw"] is not None else None,
            "filt": round(s["filt"], 1) if s["filt"] is not None else None,
            "dist": round(s["dist"], 2) if s["dist"] is not None else None,
            "room": s["room"], "last_seen": s["last_seen"],
            "online": s["online"], "samples": s["samples"], "rejected": s["rejected"],
        }

    async def snapshot(self):
        async with self.lock:
            return [self._public(s) for s in self.state.values()]

    async def current_vector(self):
        now = time.time()
        async with self.lock:
            return {
                d["id"]: (
                    self.state[d["id"]]["filt"]
                    if (self.state[d["id"]]["filt"] is not None
                        and self.state[d["id"]]["last_seen"] is not None
                        and now - self.state[d["id"]]["last_seen"] < STALE_TIMEOUT_S)
                    else None
                )
                for d in self.devices
            }

    async def mark_stale(self):
        now = time.time()
        changed = []
        async with self.lock:
            for s in self.state.values():
                if s["online"] and (s["last_seen"] is None or now - s["last_seen"] > STALE_TIMEOUT_S):
                    s["online"] = False
                    changed.append(self._public(s))
        return changed


# =====================================================================
class CaptureSession:
    def __init__(self):
        self.active = False
        self.label = None
        self.start_ts = None
        self.duration = CAPTURE_DURATION_S
        self.samples_collected = 0

    def status(self):
        if not self.active:
            return {"active": False}
        elapsed = time.time() - self.start_ts
        return {
            "active": True, "label": self.label,
            "elapsed": round(elapsed, 1), "duration": self.duration,
            "samples_collected": self.samples_collected,
            "progress": min(1.0, elapsed / self.duration),
        }


# =====================================================================
class Hub:
    def __init__(self):
        self.clients = set()
        self.lock = asyncio.Lock()

    async def add(self, ws):
        await ws.accept()
        async with self.lock:
            self.clients.add(ws)

    async def remove(self, ws):
        async with self.lock:
            self.clients.discard(ws)

    async def broadcast(self, msg):
        text = json.dumps(msg)
        async with self.lock:
            dead = []
            for ws in self.clients:
                try:
                    await ws.send_text(text)
                except Exception:
                    dead.append(ws)
            for ws in dead:
                self.clients.discard(ws)


# =====================================================================
tracker = Tracker(DEVICES)
hub = Hub()
fingerprints = FingerprintStore(str(FINGERPRINT_FILE), [d["id"] for d in DEVICES])
capture = CaptureSession()
_scanner_task = None
_classify_task = None
_stop_event = None


async def location_loop():
    while not _stop_event.is_set():
        await asyncio.sleep(1.0)
        vec = await tracker.current_vector()
        result = fingerprints.classify(vec)
        await hub.broadcast({
            "type": "location",
            "data": {
                "vector": {k: (round(v, 1) if v is not None else None) for k, v in vec.items()},
                "result": result,
                "min_confidence": LOCATION_MIN_CONFIDENCE,
                "labels_known": fingerprints.labels(),
                "label_counts": fingerprints.label_counts(),
            },
        })


async def capture_loop(label):
    capture.active = True
    capture.label = label
    capture.start_ts = time.time()
    capture.samples_collected = 0
    end_at = capture.start_ts + capture.duration
    try:
        while time.time() < end_at and not _stop_event.is_set():
            vec = await tracker.current_vector()
            if any(v is not None for v in vec.values()):
                fingerprints.add_sample(label, vec)
                capture.samples_collected += 1
            await hub.broadcast({"type": "capture", "data": capture.status()})
            await asyncio.sleep(CAPTURE_SAMPLE_EVERY)
    finally:
        capture.active = False
        await hub.broadcast({
            "type": "capture",
            "data": {
                "active": False, "completed": True,
                "label": label, "samples_collected": capture.samples_collected,
                "labels_known": fingerprints.labels(),
                "label_counts": fingerprints.label_counts(),
            },
        })


# =====================================================================
@asynccontextmanager
async def lifespan(app: FastAPI):
    global _scanner_task, _classify_task, _stop_event
    _stop_event = asyncio.Event()

    async def detection_cb(device, adv):
        update = await tracker.on_adv(device, adv)
        if update:
            await hub.broadcast({"type": "update", "data": update})

    async def runner():
        scanner = BleakScanner(detection_callback=detection_cb)
        await scanner.start()
        try:
            while not _stop_event.is_set():
                await asyncio.sleep(2)
                stale = await tracker.mark_stale()
                for s in stale:
                    await hub.broadcast({"type": "update", "data": s})
        finally:
            await scanner.stop()

    _scanner_task = asyncio.create_task(runner())
    _classify_task = asyncio.create_task(location_loop())
    print(f"\n  TPS dashboard ready at  http://{HOST}:{PORT}")
    print(f"  tracking {len(DEVICES)} device(s): {', '.join(d['label'] for d in DEVICES)}\n")
    try:
        yield
    finally:
        _stop_event.set()
        for t in (_scanner_task, _classify_task):
            if t:
                t.cancel()
                try:
                    await t
                except (asyncio.CancelledError, Exception):
                    pass


app = FastAPI(lifespan=lifespan)


class CaptureRequest(BaseModel):
    label: str


@app.get("/api/devices")
async def api_devices():
    return JSONResponse(await tracker.snapshot())


@app.get("/api/zones")
async def api_zones():
    return JSONResponse([{"name": n, "max_distance_m": d} for n, d in ZONES])


@app.get("/api/fingerprints")
async def api_fingerprints():
    return JSONResponse({
        "labels": fingerprints.labels(),
        "label_counts": fingerprints.label_counts(),
        "total": len(fingerprints.samples),
    })


@app.post("/api/fingerprints/capture")
async def api_capture(req: CaptureRequest):
    if capture.active:
        raise HTTPException(409, "capture already in progress")
    label = req.label.strip()
    if not label:
        raise HTTPException(400, "label required")
    asyncio.create_task(capture_loop(label))
    return {"ok": True, "label": label, "duration": CAPTURE_DURATION_S}


@app.delete("/api/fingerprints/{label}")
async def api_delete_label(label: str):
    removed = fingerprints.delete_label(label)
    return {"removed": removed, "labels": fingerprints.labels()}


@app.delete("/api/fingerprints")
async def api_clear():
    fingerprints.clear()
    return {"ok": True}


@app.websocket("/ws")
async def ws(ws: WebSocket):
    await hub.add(ws)
    try:
        snap = await tracker.snapshot()
        await ws.send_text(json.dumps({"type": "snapshot", "data": snap}))
        await ws.send_text(json.dumps({
            "type": "fingerprints_meta",
            "data": {
                "labels": fingerprints.labels(),
                "label_counts": fingerprints.label_counts(),
            },
        }))
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        await hub.remove(ws)


@app.get("/", response_class=HTMLResponse)
async def index():
    return HTMLResponse(Path(__file__).parent.joinpath("index.html").read_text())


if __name__ == "__main__":
    uvicorn.run(app, host=HOST, port=PORT, log_level="warning")