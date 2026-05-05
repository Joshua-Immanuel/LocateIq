"""
Fingerprint store for indoor positioning.

A "fingerprint" = the vector of (filtered) RSSI values for every tracked
device, captured at a labeled location.  We store many samples per
location and classify a live vector by k-nearest-neighbours over the
saved set.

Why k-NN and not something fancier:
  - Tiny dataset (you'll have <500 samples total).
  - Mixed-but-structured noise (Kalman already smoothed each channel).
  - Adding a labeled location is free — no retraining needed.

Distance metric: weighted Euclidean over the RSSI vector.  Missing
values (a device wasn't seen during this sample) are penalized with a
configurable cost rather than silently ignored, so spots distinguished
by which devices are visible still classify correctly.
"""

from __future__ import annotations

import json
import math
import time
from collections import Counter
from pathlib import Path
from threading import Lock


MISSING_PENALTY_DBM = 15.0     # treat missing channel as "15 dBm worse"
DEFAULT_K           = 5         # neighbors voted in classification


class FingerprintStore:
    def __init__(self, path: str | Path, device_ids: list[str]):
        self.path = Path(path)
        self.device_ids = list(device_ids)
        self.samples: list[dict] = []
        self.lock = Lock()
        self._load()

    def _load(self):
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text())
                self.samples = data.get("samples", [])
            except Exception:
                self.samples = []

    def _save(self):
        self.path.write_text(json.dumps({"samples": self.samples}, indent=2))

    # ---------------- training -------------------
    def add_sample(self, label: str, vec: dict[str, float | None]):
        """Add a single labeled RSSI vector."""
        clean = {d: (float(vec[d]) if vec.get(d) is not None else None) for d in self.device_ids}
        with self.lock:
            self.samples.append({"label": label, "vec": clean, "ts": time.time()})
            self._save()

    def labels(self) -> list[str]:
        with self.lock:
            return sorted({s["label"] for s in self.samples})

    def label_counts(self) -> dict[str, int]:
        with self.lock:
            return dict(Counter(s["label"] for s in self.samples))

    def delete_label(self, label: str) -> int:
        with self.lock:
            before = len(self.samples)
            self.samples = [s for s in self.samples if s["label"] != label]
            self._save()
            return before - len(self.samples)

    def clear(self):
        with self.lock:
            self.samples = []
            self._save()

    # ---------------- inference ------------------
    @staticmethod
    def _distance(a: dict, b: dict, device_ids: list[str]) -> float:
        """Weighted Euclidean over the RSSI vector with missing penalty."""
        sq = 0.0
        for d in device_ids:
            av, bv = a.get(d), b.get(d)
            if av is None and bv is None:
                continue
            if av is None or bv is None:
                sq += MISSING_PENALTY_DBM ** 2
                continue
            sq += (av - bv) ** 2
        return math.sqrt(sq)

    def classify(self, vec: dict[str, float | None], k: int = DEFAULT_K) -> dict | None:
        """
        Return {label, confidence, neighbors} or None if not enough data.

        Confidence ∈ [0,1]: fraction of the k neighbors whose label
        matches the winning label.  Higher = the spot is well separated
        from other trained spots.
        """
        with self.lock:
            samples = list(self.samples)

        if len(samples) < max(3, k):
            return None
        if all(v is None for v in vec.values()):
            return None

        scored = sorted(
            ((self._distance(vec, s["vec"], self.device_ids), s["label"]) for s in samples),
            key=lambda x: x[0],
        )[:k]

        votes = Counter(label for _, label in scored)
        winner, vote_count = votes.most_common(1)[0]
        confidence = vote_count / k

        return {
            "label": winner,
            "confidence": round(confidence, 2),
            "neighbors": [
                {"label": lab, "distance": round(d, 2)} for d, lab in scored
            ],
            "n_samples": len(samples),
        }