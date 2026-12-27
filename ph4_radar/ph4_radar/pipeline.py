"""State updates -> frames -> occupancy state + digests. Shared by `run` (live) and `replay`."""

from dataclasses import dataclass
from typing import Optional

from .digest import Digest
from .frames import FrameAssembler
from .occupancy import OccupancyConfig, OccupancyEngine, State


@dataclass
class TickResult:
    state: State
    changed: bool  # occupied / people_count / a zone flag changed since the last tick
    digest: Optional[dict]  # set once per digest window


class Pipeline:
    def __init__(self, cfg: OccupancyConfig, digest_s: float = 60.0, stale_s: float = 2.0):
        self.cfg = cfg
        self.digest_s = digest_s
        self.asm = FrameAssembler(stale_s=stale_s)
        self.engine = OccupancyEngine(cfg)
        self.digest: Optional[Digest] = None
        self.prev_key = None
        self.prev_ts: Optional[float] = None
        self.last_update: Optional[float] = None  # last update of any entity (to spot a dead sensor)

    def update(self, object_id: str, value, ts: float) -> None:
        # Any entity counts, not only the radar ones: ESPHome sends a value when it changes, so the radar is
        # silent in an empty room. The periodic sensors (uptime, light, ...) show that the device is alive.
        self.last_update = ts
        self.asm.update(object_id, value, ts)

    def tick(self, now: float) -> TickResult:
        f = self.asm.frame(now)
        st = self.engine.step(f)
        dt = 0.0 if self.prev_ts is None else min(now - self.prev_ts, 2.0)
        self.prev_ts = now
        if self.digest is None:
            self.digest = Digest(now, [z.name for z in self.cfg.zones])
        self.digest.add(f, st, self.engine.targets, self.engine.ld2412_presence, dt, self.engine.outside)
        out = None
        if now - self.digest.start >= self.digest_s:
            out = self.digest.to_dict(now)
            self.digest = Digest(now, [z.name for z in self.cfg.zones])
        changed = st.key() != self.prev_key
        self.prev_key = st.key()
        return TickResult(st, changed, out)

    def silent_for(self, now: float) -> Optional[float]:
        return None if self.last_update is None else now - self.last_update
