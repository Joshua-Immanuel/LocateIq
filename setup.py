"""
Setup wizard — pick which BLE devices to track.

    python setup.py

Scans for 20 seconds, lists every device it found, lets you pick
which ones to track (any number from 1 upward), and writes a
devices.json file the server reads at startup.

You can re-run this any time to change the list.
"""

import asyncio
import json
import sys
from collections import defaultdict
from pathlib import Path

from bleak import BleakScanner

OUTPUT = Path(__file__).parent / "devices.json"
SCAN_SECONDS = 20


async def scan():
    seen = defaultdict(dict)

    def cb(device, adv):
        r = seen[device.address]
        r["addr"] = device.address
        r["name"] = adv.local_name or device.name or r.get("name") or ""
        r["rssi"] = adv.rssi
        # keep best (closest) RSSI we've seen
        if r.get("best_rssi") is None or (adv.rssi is not None and adv.rssi != 127 and adv.rssi > r["best_rssi"]):
            r["best_rssi"] = adv.rssi if adv.rssi != 127 else r.get("best_rssi")

    scanner = BleakScanner(detection_callback=cb)
    print(f"Scanning for {SCAN_SECONDS}s — wake your phones, open earbuds case, etc.\n")
    await scanner.start()
    await asyncio.sleep(SCAN_SECONDS)
    await scanner.stop()
    return list(seen.values())


def named_devices(rows):
    """Filter to devices that broadcast a name. Anonymous BLE adverts
    aren't useful for fingerprinting since we can't identify them."""
    out = []
    for r in rows:
        name = (r.get("name") or "").strip()
        if not name:
            continue
        out.append(r)
    out.sort(key=lambda r: (r.get("best_rssi") or -999), reverse=True)
    return out


def prompt_selection(rows):
    print(f"Found {len(rows)} named devices:\n")
    print(f"{'#':>3}  {'RSSI':>5}  {'NAME':<32}  ADDRESS")
    print("-" * 80)
    for i, r in enumerate(rows, 1):
        rssi = r.get("best_rssi", "?")
        name = (r.get("name") or "")[:32]
        addr = (r.get("addr") or "")[:40]
        print(f"{i:>3}  {rssi:>5}  {name:<32}  {addr}")

    print()
    print("Pick the devices you want to track.")
    print("Enter numbers separated by spaces or commas (e.g. 1 3 4),")
    print("or press Enter to cancel.\n")

    raw = input("> ").strip()
    if not raw:
        print("cancelled.")
        sys.exit(0)

    indices = []
    for tok in raw.replace(",", " ").split():
        try:
            n = int(tok)
            if 1 <= n <= len(rows):
                indices.append(n - 1)
        except ValueError:
            pass

    if not indices:
        print("nothing valid selected.")
        sys.exit(1)

    return [rows[i] for i in indices]


def slugify(s, fallback):
    out = "".join(c.lower() if c.isalnum() else "_" for c in (s or "")).strip("_")
    return out[:24] or fallback


def build_config(picked):
    devices = []
    seen_ids = set()
    for r in picked:
        name = (r.get("name") or "").strip()
        base = slugify(name, fallback=f"dev{len(devices)+1}")
        # ensure id uniqueness
        slug = base; n = 2
        while slug in seen_ids:
            slug = f"{base}_{n}"; n += 1
        seen_ids.add(slug)

        devices.append({
            "id": slug,
            "label": name,
            # match by the FULL name so two devices with similar names
            # don't both match each other:
            "match_name": name,
            "tx_power": -59,
        })
    return {"devices": devices}


async def main():
    rows = await scan()
    rows = named_devices(rows)
    if not rows:
        print("No named BLE devices found. Wake your devices and re-run.")
        sys.exit(1)

    picked = prompt_selection(rows)
    config = build_config(picked)

    OUTPUT.write_text(json.dumps(config, indent=2))
    print(f"\nWrote {OUTPUT.name} with {len(config['devices'])} device(s):")
    for d in config["devices"]:
        print(f"   · {d['label']}  (id: {d['id']})")
    print(f"\nNow run:  python server.py")
    if len(config["devices"]) < 2:
        print("\nNote: with only 1 device, fingerprinting works but spots that")
        print("are equidistant from your Mac may be confused. 2+ devices is much better.")


if __name__ == "__main__":
    asyncio.run(main())