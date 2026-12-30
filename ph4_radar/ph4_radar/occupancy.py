"""Room occupancy from radar frames: persistence filter, zones, fused occupancy.

Pure logic, no I/O. Fed one Frame per tick (0.25 s) by the live daemon and by replay.

- Targets outside `room` are dropped first: the radar sees through windows and walls (2026-12: a
  moving target 7 m away, outside the window, while one person was in the room).
- Targets closer than `min_distance_mm` are dropped too: things lying right in front of the sensor (cables,
  2026-12) show up as a still target for hours, while the LD2412 sees nobody. A person leaning in that close
  does not end the occupancy, the LD2412 holds it.
- A target counts only after its slot has been present for `persist_s` without a gap longer
  than `gap_s`. Single-reading reflections (seen 2026-12) never reach the count.
- people_count is the median of the filtered count over the last `count_window_s`.
- occupied turns on when a filtered target is seen. It stays on while there is a filtered target
  or the LD2412 reports presence (a person sitting still), and turns off `exit_delay_s` after both
  are gone. The LD2450 moving/still split is ignored (it flaps about once a second).
- A zone is occupied while a filtered target is inside it, plus `zone_hold_s`.
"""

import math
import statistics
from collections import deque
from dataclasses import dataclass, field
from typing import Deque, Dict, List, Optional, Tuple

from .frames import Frame, Target


@dataclass
class Zone:
    """Axis-aligned rectangle in mm, LD2450 frame (x left/right, y away from the sensor).

    Config: `{x: [a, b], y: [c, d]}`, or a list of such rectangles for an L-shaped etc. zone
    (the first one fills x_min..y_max, the rest go to `extra`).
    """

    name: str
    x_min: float
    x_max: float
    y_min: float
    y_max: float
    extra: List[Tuple[float, float, float, float]] = field(default_factory=list)

    def rects(self) -> List[Tuple[float, float, float, float]]:
        return [(self.x_min, self.x_max, self.y_min, self.y_max)] + list(self.extra)

    def contains_xy(self, x: float, y: float) -> bool:
        return any(x0 <= x <= x1 and y0 <= y <= y1 for x0, x1, y0, y1 in self.rects())

    def contains(self, t: Target) -> bool:
        return self.contains_xy(t.x, t.y)

    @staticmethod
    def _rect(d: dict) -> Tuple[float, float, float, float]:
        x0, x1 = sorted((float(d["x"][0]), float(d["x"][1])))
        y0, y1 = sorted((float(d["y"][0]), float(d["y"][1])))
        return x0, x1, y0, y1

    @classmethod
    def from_dict(cls, name: str, d) -> "Zone":
        rects = [cls._rect(r) for r in (d if isinstance(d, list) else [d])]
        if not rects:
            raise ValueError(f"zone {name}: no rectangles")
        return cls(name, *rects[0], extra=rects[1:])


@dataclass
class OccupancyConfig:
    persist_s: float = 1.0
    gap_s: float = 0.6
    count_window_s: float = 3.0
    exit_delay_s: float = 60.0
    zone_hold_s: float = 5.0
    min_distance_mm: float = 0.0  # 0 = off
    zones: List[Zone] = field(default_factory=list)
    room: Optional[Zone] = None  # None = everything the radar sees

    @classmethod
    def from_dict(cls, d: Optional[dict]) -> "OccupancyConfig":
        d = d or {}
        zones = [Zone.from_dict(n, z) for n, z in (d.get("zones") or {}).items()]
        room = Zone.from_dict("room", d["room"]) if d.get("room") else None
        keys = ("persist_s", "gap_s", "count_window_s", "exit_delay_s", "zone_hold_s", "min_distance_mm")
        return cls(zones=zones, room=room, **{k: float(d[k]) for k in keys if k in d})


@dataclass
class State:
    occupied: bool
    people_count: int
    zones: Dict[str, bool]
    nearest_mm: Optional[float]

    def to_dict(self) -> dict:
        d = {"occupied": self.occupied, "people_count": self.people_count, "nearest_mm": self.nearest_mm}
        d.update({f"zone_{k}": v for k, v in self.zones.items()})
        return d

    def key(self) -> Tuple:
        """What counts as a change worth publishing (nearest_mm changes all the time)."""
        return (self.occupied, self.people_count, tuple(sorted(self.zones.items())))


class TargetFilter:
    """Per-slot persistence: a slot is confirmed after persist_s of presence with gaps <= gap_s."""

    def __init__(self, persist_s: float, gap_s: float):
        self.persist_s, self.gap_s = persist_s, gap_s
        self.since: Dict[int, float] = {}  # slot -> first seen in the current run
        self.last: Dict[int, float] = {}  # slot -> last seen

    def feed(self, f: Frame) -> List[Target]:
        seen = {t.slot for t in f.targets}
        for slot in list(self.last):
            if slot not in seen and f.ts - self.last[slot] > self.gap_s:
                del self.last[slot]
                self.since.pop(slot, None)
        for t in f.targets:
            if t.slot not in self.since:
                self.since[t.slot] = f.ts
            self.last[t.slot] = f.ts
        return [t for t in f.targets if f.ts - self.since[t.slot] >= self.persist_s]


class OccupancyEngine:
    def __init__(self, cfg: OccupancyConfig):
        self.cfg = cfg
        self.filter = TargetFilter(cfg.persist_s, cfg.gap_s)
        self.counts: Deque[Tuple[float, int]] = deque()
        self.occupied = False
        self.last_presence: Optional[float] = None  # last time a filtered target or LD2412 presence was seen
        self.zone_last: Dict[str, float] = {}
        self.targets: List[Target] = []  # filtered targets of the last frame
        self.ld2412_presence = False
        self.outside = 0  # raw targets outside the room in the last frame

    def step(self, f: Frame) -> State:
        if self.cfg.room is not None:
            inside = [t for t in f.targets if self.cfg.room.contains(t)]
            self.outside = len(f.targets) - len(inside)
            f = Frame(f.ts, inside, f.counts, f.ld2412)
        if self.cfg.min_distance_mm > 0:
            far = [t for t in f.targets if math.hypot(t.x, t.y) >= self.cfg.min_distance_mm]
            f = Frame(f.ts, far, f.counts, f.ld2412)
        targets = self.filter.feed(f)
        self.targets = targets
        now = f.ts

        self.counts.append((now, len(targets)))
        while self.counts and now - self.counts[0][0] > self.cfg.count_window_s:
            self.counts.popleft()
        people = int(statistics.median_low(c for _, c in self.counts)) if self.counts else 0

        self.ld2412_presence = bool(f.ld2412.get("ld2412_presence"))
        if targets:
            self.occupied = True
            self.last_presence = now
        elif self.occupied and self.ld2412_presence:
            self.last_presence = now
        if self.occupied and self.last_presence is not None and now - self.last_presence >= self.cfg.exit_delay_s:
            self.occupied = False
        if not self.occupied:
            people = 0
        elif targets:
            people = max(people, 1)  # the median lags at the start, a confirmed target is at least one person

        zones = {}
        for z in self.cfg.zones:
            if any(z.contains(t) for t in targets):
                self.zone_last[z.name] = now
            last = self.zone_last.get(z.name)
            zones[z.name] = last is not None and now - last <= self.cfg.zone_hold_s

        nearest = min((t.distance for t in targets), default=None)
        return State(self.occupied, people, zones, nearest)
