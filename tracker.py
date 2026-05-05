"""
TPS terminal tracker — same logic as server.py, no web UI.

Run:
    python tracker.py

Reads devices.json. Run setup.py first if you don't have one yet.
"""

import asyncio
import json
import sys
import time
from pathlib import Path

from bleak import BleakScanner
from kalman import KalmanRSSI


DEVICES_FILE = Path(__file__).parent / "devices.json"
PATH_LOSS_N = 2.5
ZONES = [("Same Room", 2.0), ("Next Room", 5.0), ("Far Room", 10.0)]
ROOM_STICKINESS = 3
STALE_TIMEOUT_S = 30


def load_devices():
    if not DEVICES_FILE.exists():
        sys.exit(f"\n  No {DEVICES_FILE.name} found. Run `python setup.py` first.\n")
    raw = json.loads(DEVICES_FILE.read_text())
    devs = raw.get("devices", [])
    if not devs:
        sys.exit("devices.json has no devices.")
    for d in devs:
        d.setdefault("tx_power", -59)
    return devs


DEVICES = load_devices()


def is_valid_rssi(r):
    return r is not None and r != 127 and -120 < r < 0


def rssi_to_distance(r, tx):
    if r >= 0: return 0.1
    return max(0.1, 10 ** ((tx - r) / (10 * PATH_LOSS_N)))


def classify(d):
    for n, m in ZONES:
        if d <= m: return n
    return "out of range"


def matches(device, adv, spec):
    if spec.get("match_address") and device.address.lower() == spec["match_address"].lower():
        return True
    name = adv.local_name or device.name or ""
    if spec.get("match_name") and spec["match_name"].lower() in name.lower():
        return True
    return False


class Tracker:
    def __init__(self):
        self.filters = {d["id"]: KalmanRSSI() for d in DEVICES}
        self.state = {
            d["id"]: {
                "label": d["label"], "tx_power": d["tx_power"],
                "raw": None, "filt": None, "dist": None,
                "room": "—", "candidate_room": None, "candidate_count": 0,
                "last_seen": None, "samples": 0, "rejected": 0,
            }
            for d in DEVICES
        }
        self.bound_addr = {}

    def on_adv(self, device, adv):
        for spec in DEVICES:
            if self.bound_addr.get(spec["id"]) == device.address or matches(device, adv, spec):
                self.bound_addr.setdefault(spec["id"], device.address)
                self._update(spec["id"], adv.rssi)
                return

    def _update(self, dev_id, rssi):
        s = self.state[dev_id]
        if not is_valid_rssi(rssi):
            s["rejected"] += 1
            return
        filt = self.filters[dev_id].update(float(rssi))
        dist = rssi_to_distance(filt, s["tx_power"])
        new_room = classify(dist)
        if new_room == s["room"]:
            s["candidate_room"] = None; s["candidate_count"] = 0
        else:
            if new_room == s["candidate_room"]:
                s["candidate_count"] += 1
            else:
                s["candidate_room"] = new_room; s["candidate_count"] = 1
            if s["candidate_count"] >= ROOM_STICKINESS or s["room"] == "—":
                s["room"] = new_room
                s["candidate_room"] = None; s["candidate_count"] = 0
        s["raw"] = float(rssi); s["filt"] = filt; s["dist"] = dist
        s["last_seen"] = time.time(); s["samples"] += 1

    def render(self):
        print("\033[2J\033[H", end="")
        print("TPS — terminal tracker  (Ctrl+C to quit)\n")
        print(f"{'DEVICE':<22}  {'RAW':>5}  {'FILT':>7}  {'DIST':>6}  {'ROOM':<14}  {'AGE':>5}  {'OK':>4}  {'BAD':>4}")
        print("-" * 86)
        now = time.time()
        for d in DEVICES:
            s = self.state[d["id"]]
            stale = (s["last_seen"] is None) or (now - s["last_seen"] > STALE_TIMEOUT_S)
            age = "—" if s["last_seen"] is None else f"{int(now - s['last_seen'])}s"
            raw = "—" if s["raw"] is None else f"{s['raw']:.0f}"
            filt = "—" if s["filt"] is None else f"{s['filt']:.1f}"
            dist = "—" if s["dist"] is None else f"{s['dist']:.2f}"
            room = "—" if stale else s["room"]
            print(f"{s['label']:<22}  {raw:>5}  {filt:>7}  {dist:>6}  {room:<14}  {age:>5}  {s['samples']:>4}  {s['rejected']:>4}")


async def main():
    t = Tracker()
    scanner = BleakScanner(detection_callback=lambda d, a: t.on_adv(d, a))
    await scanner.start()
    print(f"Scanning for {len(DEVICES)} device(s)...")
    try:
        while True:
            await asyncio.sleep(1.0)
            t.render()
    except KeyboardInterrupt:
        pass
    finally:
        await scanner.stop()


if __name__ == "__main__":
    asyncio.run(main())