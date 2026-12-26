"""Fixed-window digests (default 60 s) of radar frames and occupancy states. Pure logic."""

import math
from typing import Dict, List, Optional

from .frames import Frame, Target
from .occupancy import State

MOVING_MM_S = 100.0  # |speed| above this counts as moving (the LD2450 reports in steps of 80 mm/s)


class Digest:
    def __init__(self, start: float, zone_names: List[str]):
        self.start = start
        self.last_ts: Optional[float] = None
        self.frames = 0
        self.count_sum = 0
        self.count_max = 0
        self.occupied_s = 0.0
        self.moving_s = 0.0
        self.nearest_min: Optional[float] = None
        self.nearest_sum = 0.0
        self.nearest_n = 0
        self.speed_sum = 0.0
        self.speed_n = 0
        self.speed_max = 0.0
        self.path_mm = 0.0
        self.agree = 0
        self.outside_s = 0.0
        self.zone_s: Dict[str, float] = {z: 0.0 for z in zone_names}
        self.prev_pos: Dict[int, Target] = {}

    def add(
        self, f: Frame, st: State, targets: List[Target], ld2412_presence: bool, dt: float, outside: int = 0
    ) -> None:
        self.frames += 1
        if outside:
            self.outside_s += dt
        self.last_ts = f.ts
        self.count_sum += st.people_count
        self.count_max = max(self.count_max, st.people_count)
        if st.occupied:
            self.occupied_s += dt
        if (len(targets) > 0) == ld2412_presence:
            self.agree += 1
        for name, on in st.zones.items():
            if on:
                self.zone_s[name] = self.zone_s.get(name, 0.0) + dt
        if st.nearest_mm is not None:
            self.nearest_min = st.nearest_mm if self.nearest_min is None else min(self.nearest_min, st.nearest_mm)
            self.nearest_sum += st.nearest_mm
            self.nearest_n += 1
        moving = False
        for t in targets:
            if t.speed is not None:
                s = abs(t.speed)
                self.speed_sum += s
                self.speed_n += 1
                self.speed_max = max(self.speed_max, s)
                moving = moving or s >= MOVING_MM_S
            p = self.prev_pos.get(t.slot)
            if p is not None:
                step = math.hypot(t.x - p.x, t.y - p.y)
                if step < 800:  # larger is a slot jump, not walking
                    self.path_mm += step
        self.prev_pos = {t.slot: t for t in targets}
        if moving:
            self.moving_s += dt

    def to_dict(self, end: float) -> dict:
        n = max(self.frames, 1)
        d = {
            "window_s": round(end - self.start, 1),
            "frames": self.frames,
            "count_max": self.count_max,
            "count_mean": round(self.count_sum / n, 2),
            "occupied_s": round(self.occupied_s, 1),
            "moving_s": round(self.moving_s, 1),
            "nearest_mm_min": None if self.nearest_min is None else round(self.nearest_min),
            "nearest_mm_mean": round(self.nearest_sum / self.nearest_n) if self.nearest_n else None,
            "speed_mean": round(self.speed_sum / self.speed_n) if self.speed_n else 0,
            "speed_max": round(self.speed_max),
            "path_m": round(self.path_mm / 1000.0, 2),
            "ld2412_agree": round(self.agree / n, 3),
            "outside_s": round(self.outside_s, 1),
        }
        d.update({f"zone_{k}_dwell_s": round(v, 1) for k, v in self.zone_s.items()})
        return d
