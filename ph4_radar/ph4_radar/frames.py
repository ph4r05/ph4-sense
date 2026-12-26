"""Turn per-entity ESPHome state updates into radar frames.

ESPHome pushes one update per entity (target-1 x, then target-1 y, ...), not whole frames.
FrameAssembler keeps the latest value of every radar entity and, when sampled on a fixed
tick, returns a Frame with the targets that are currently valid. Pure Python, no I/O, so it
is shared by the live collector and by offline replay of recordings.
"""

import math
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional

TARGET_RE = re.compile(r"^ld2450_target[-_](\d)_(x|y|speed|distance|resolution|angle)$")
LD2412_KEYS = (
    "ld2412_presence",
    "ld2412_moving_target",
    "ld2412_still_target",
    "ld2412_moving_distance",
    "ld2412_still_distance",
    "ld2412_move_energy",
    "ld2412_still_energy",
)
COUNT_KEYS = (
    "ld2450_presence_target_count",
    "ld2450_moving_target_count",
    "ld2450_still_target_count",
)


def clean(value) -> Optional[float]:
    """Numeric value or None for NA / NaN / missing / non-numeric."""
    if value is None or isinstance(value, str):
        return None
    if isinstance(value, bool):
        return float(value)
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(v) or math.isinf(v) else v


@dataclass
class Target:
    slot: int  # LD2450 slot 1..3 (slots can swap between people; tracker comes later)
    x: float  # mm, sensor frame: x left/right, y away from the sensor
    y: float
    distance: float
    speed: Optional[float] = None  # mm/s, negative = approaching
    angle: Optional[float] = None
    resolution: Optional[float] = None


@dataclass
class Frame:
    ts: float
    targets: List[Target] = field(default_factory=list)
    counts: Dict[str, Optional[float]] = field(default_factory=dict)
    ld2412: Dict[str, Optional[float]] = field(default_factory=dict)

    @property
    def nearest(self) -> Optional[float]:
        return min((t.distance for t in self.targets), default=None)

    def to_dict(self) -> dict:
        return {
            "ts": round(self.ts, 3),
            "targets": [{k: v for k, v in vars(t).items() if v is not None} for t in self.targets],
            "counts": self.counts,
            "ld2412": self.ld2412,
        }


class FrameAssembler:
    """Latest-value table of radar entities, sampled into Frames.

    A target slot is valid when x, y and distance are numeric, distance > 0 and its x/y/distance
    were updated within `stale_s` seconds (ESPHome stops pushing when a slot goes empty).
    """

    def __init__(self, stale_s: float = 2.0):
        self.stale_s = stale_s
        self.values: Dict[str, Optional[float]] = {}
        self.updated: Dict[str, float] = {}
        self.updates = 0

    def update(self, object_id: str, value, ts: float) -> bool:
        """Feed one state update. Returns True if it is a radar entity we track."""
        if not (TARGET_RE.match(object_id) or object_id in LD2412_KEYS or object_id in COUNT_KEYS):
            return False
        self.values[object_id] = clean(value)
        self.updated[object_id] = ts
        self.updates += 1
        return True

    def _fresh(self, key: str, now: float) -> bool:
        return key in self.updated and now - self.updated[key] <= self.stale_s

    def frame(self, now: float) -> Frame:
        targets = []
        for slot in (1, 2, 3):
            k = {a: f"ld2450_target-{slot}_{a}" for a in ("x", "y", "distance", "speed", "angle", "resolution")}
            x, y, d = (self.values.get(k[a]) for a in ("x", "y", "distance"))
            if x is None or y is None or d is None or d <= 0:
                continue
            if not all(self._fresh(k[a], now) for a in ("x", "y", "distance")):
                continue
            targets.append(
                Target(
                    slot,
                    x,
                    y,
                    d,
                    self.values.get(k["speed"]),
                    self.values.get(k["angle"]),
                    self.values.get(k["resolution"]),
                )
            )
        return Frame(
            ts=now,
            targets=targets,
            counts={k: self.values.get(k) for k in COUNT_KEYS},
            ld2412={k: self.values.get(k) for k in LD2412_KEYS},
        )


class SlotJumpCounter:
    """Counts suspicious slot jumps: a slot moving > jump_mm between consecutive frames
    (< max_gap_s apart). Frequent jumps mean slots swap between people -> tracker needed."""

    def __init__(self, jump_mm: float = 800.0, max_gap_s: float = 1.0):
        self.jump_mm, self.max_gap_s = jump_mm, max_gap_s
        self.prev: Optional[Frame] = None
        self.jumps = 0
        self.pairs = 0

    def feed(self, f: Frame) -> int:
        new = 0
        if self.prev is not None and f.ts - self.prev.ts <= self.max_gap_s:
            before = {t.slot: t for t in self.prev.targets}
            for t in f.targets:
                p = before.get(t.slot)
                if p is None:
                    continue
                self.pairs += 1
                if math.hypot(t.x - p.x, t.y - p.y) > self.jump_mm:
                    new += 1
        self.jumps += new
        self.prev = f
        return new
