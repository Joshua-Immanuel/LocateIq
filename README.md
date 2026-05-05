# LocateIQ

**LocateIQ** — a tiny indoor positioning rig that
runs on your laptop. Tells you which room you're in based on Bluetooth
signal strength from a few devices around your home.

No GPS. No cloud. No special hardware. Just a Mac, your phone, and
whatever else you have lying around with Bluetooth on.

![dashboard at desk](img/desk.png)

--- 

## What it does

You walk into your kitchen → the dashboard says **KITCHEN**.
You walk to your bedroom → it says **MAIN BEDROOM**.

That's it. That's the whole pitch.

| dashboard says | reality |
|----|----|
| ![kitchen](img/kitchen.png) | I'm in the kitchen |
| ![bedroom](img/bedroom.png) | I'm in the bedroom |
| ![desk](img/desk.png) | I'm at my desk |

It does this by listening to BLE advertisements, smoothing the noisy
signal with a Kalman filter, and matching the live signal pattern
against locations you've trained.

---

## How it actually works

There are four layers. Each one solves a problem the previous one
created.

### 1. Listen — `bleak` scanner

Phones and earbuds broadcast Bluetooth Low Energy advertisements
several times a second. The Mac listens for them. Each advert comes
with an RSSI value (signal strength in dBm). Closer device = stronger
signal.

### 2. Smooth — Kalman filter

Raw RSSI is wildly noisy. The same phone sitting still on a table
will swing ±10 dBm sample-to-sample because of multipath, your body,
furniture, who knows. So every device gets its own 1D Kalman filter
that estimates the "true" signal underneath the noise.

The filter is dead simple — random walk on the state, Gaussian noise
on the measurement, two tunable knobs (`process_variance` and
`measurement_variance`). When you watch the dashboard you can see
this working: the dim grey line in the sparkline is raw RSSI bouncing
around, the bright green line is the Kalman estimate riding through
the middle of it.

### 3. Estimate distance — log-distance path loss

Convert filtered dBm to metres using the standard model:

```
distance = 10 ^ ((TxPower - RSSI) / (10 * n))
```

Where `TxPower` is the RSSI you'd measure at exactly 1 metre (a
calibration constant per device) and `n` is the path-loss exponent
(2.0 in open air, 2.5–3.5 indoors with walls).

This gives you a rough metre estimate per device, which feeds the
"Same Room / Next Room / Far Room" zones on the device cards.

### 4. Position — k-NN fingerprinting

Distance from one scanner only puts you on a sphere. To get an actual
room, the system uses **fingerprinting**:

- You stand at a spot, hit "capture", stand still for 12 seconds.
- It records ~40 samples of `[iphone_rssi, ipad_rssi, buds_rssi]`
  with the label "kitchen" (or whatever).
- Repeat for every spot you care about.
- Live: the current RSSI vector gets matched against the saved set
  by **weighted k-nearest-neighbours** (Euclidean distance, k=7).
- The label that wins the most votes among the 7 closest training
  samples is your location. Confidence = vote share.

That's the whole trick. Every spot in your home has a unique
"signature" in RSSI-space because of how walls and distance attenuate
the signal differently for each tracked device. Once you've labeled
those signatures, recognising them is just a lookup.

---

## How many devices do I need?

**One works. Two is much better. Three or more is great.**

Each device adds a dimension to the fingerprint vector. With 1
device, two spots that happen to be the same distance from your Mac
will look identical. With 3, that gets very rare. There's no hard
cutoff — just diminishing returns past 4 or 5.

What I had in this build:

- iPhone (in pocket — moves with me)
- iPad (sitting on a shelf — stationary anchor)
- Galaxy Buds Live (case open on desk — stationary anchor)

The two stationary devices effectively become extra reference points,
which is what makes single-scanner positioning workable.

---

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

First time on macOS: when you run anything, you'll get a Bluetooth
permission popup for Terminal. Allow it. (If you miss it: System
Settings → Privacy & Security → Bluetooth.)

## Run

**Step 1.** Pick which devices to track:

```bash
python setup.py
```

Wakes up your phones, opens earbuds, scans for 20 seconds, lists
everything it found, and asks you to pick numbers. Writes
`devices.json`. Re-run any time to change the list.

**Step 2.** Start the dashboard:

```bash
python server.py
```

Open `http://localhost:8000`. The Mac is now listening; you'll see
device cards filling in with live RSSI within a few seconds.

**Step 3.** Train your spots.

For each room you care about:

1. Stand at the spot (with your iPhone in your pocket if it's the
   "you" device).
2. Type a name in the input ("kitchen", "desk", whatever).
3. Hit **CAPTURE**.
4. Stand still for ~12 seconds. Pace in a small circle if you want
   richer training data.

You need at least 3 different spots before classification kicks in.
4–6 is comfortable.

**Step 4.** Walk around. The big text at the top should tell you
where you are.

Optional: open the same URL on your phone over Wi-Fi
(`http://<your-mac-ip>:8000`) — find your IP with
`ipconfig getifaddr en0`. Now you can watch yourself being tracked
live.

---

## Files

```
setup.py        ← interactive device picker, writes devices.json
server.py       ← FastAPI server + WebSocket, runs the show
tracker.py      ← terminal-only version (no web UI), good for debugging
discover.py     ← raw BLE scanner that lists everything in range
kalman.py       ← the 1D Kalman filter
fingerprint.py  ← k-NN classifier with persistence
index.html      ← the dashboard
devices.json    ← which devices to track (generated by setup.py)
fingerprints.json ← trained location data (built up as you capture)
```

## Tuning

Open `server.py`, top of the file:

- `PATH_LOSS_N` — bump higher (3.0+) if "Same Room" extends across
  walls; lower if everything reads as "Far Room".
- `ZONES` — change the metre thresholds for the device cards.
- `LOCATION_MIN_CONFIDENCE` — at what k-NN agreement % to consider
  the result certain. Below this, the dashboard shows the guess in
  amber with a `?`.
- `CAPTURE_DURATION_S` / `CAPTURE_SAMPLE_EVERY` — longer = more
  samples per spot = stronger fingerprints.

## Quirks worth knowing

- **iOS rotates Bluetooth MAC addresses for privacy.** The system
  binds an ID to whatever MAC first matched a name, then sticks with
  it for the session. Restart and it'll re-bind.
- **Earbud cases stop advertising when closed.** Galaxy Buds, AirPods,
  whatever — they only broadcast in pairing mode. Leave the lid open
  if you're using them as anchors.
- **macOS sometimes returns RSSI = 127** when CoreBluetooth couldn't
  read it. The Kalman filter rejects these (otherwise they poison the
  estimate to nonsense like -25 dBm).
- **Two devices with the same advertised name** (two iPhones both
  called "iPhone") will be ambiguous. Rename one in iOS:
  Settings → General → About → Name.

---

## What this isn't

- It's not GPS-accurate. Resolution is ~1.5–2m. You'll get "kitchen"
  vs "bedroom", not "left side of the couch".
- It's not real-time-tactical. The Kalman filter and capture
  hysteresis add ~2-3 seconds of latency to room transitions.
- It's not magic. If you re-arrange furniture, move the anchors, or
  the Mac itself, you'll need to re-train.

## What it is
A weekend's worth of code that turns three random Bluetooth devices
in your home into a working indoor positioning system, using maths
that mostly fits on a napkin. Pretty fun.