"""
STEP 1: Find your devices.

Run this, then:
  - wake up your iPhone (unlock screen)
  - open the AirPods case near the Mac
  - keep them close to the laptop (~30cm)

It prints every BLE device it sees for 20 seconds.  Look for your
iPhone name in the list, copy the address/name into tracker.py.

Usage:
    python discover.py
"""

import asyncio
from collections import defaultdict
from bleak import BleakScanner


async def main():
    seen = defaultdict(dict)

    def cb(device, adv):
        r = seen[device.address]
        r["addr"] = device.address
        r["name"] = adv.local_name or device.name or r.get("name") or "(no name)"
        r["rssi"] = adv.rssi
        uuids = set(r.get("uuids", set()))
        uuids.update(adv.service_uuids or [])
        r["uuids"] = uuids

    scanner = BleakScanner(detection_callback=cb)
    print("Scanning for 20s... wake your iPhone, open AirPods case.\n")
    await scanner.start()
    await asyncio.sleep(20)
    await scanner.stop()

    rows = sorted(seen.values(), key=lambda r: r.get("rssi") or -999, reverse=True)
    print(f"\nFound {len(rows)} devices (closest first):\n")
    print(f"{'RSSI':>5}  {'NAME':<30}  ADDRESS")
    print("-" * 80)
    for r in rows:
        rssi = r.get("rssi", "?")
        name = (r.get("name") or "")[:30]
        addr = r.get("addr", "")
        print(f"{rssi:>5}  {name:<30}  {addr}")
        if r.get("uuids"):
            print(f"       service UUIDs: {', '.join(sorted(r['uuids']))[:100]}")


if __name__ == "__main__":
    asyncio.run(main())