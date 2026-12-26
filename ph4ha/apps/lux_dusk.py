"""Dusk detection from a light sensor, for ph4ha/apps/blinds.py.

Pure logic, no AppDaemon imports, so it can be unit tested.

The detector fires once per day when lux stays below ``threshold`` for ``hold`` inside the
evening window. A reading at or above ``threshold * release_factor`` restarts the hold,
so a single bright reading between dim ones does not matter.

Measured in the study (Apollo R_PRO-1, LTR390, window in view, 2026-12):
- daylight through open blinds in December afternoons: about 5-50 lx, falls below 2 lx at 15:20-16:05
- desk lamp or ceiling light alone: about 7 lx. With a light on the reading never drops below
  the threshold, so the detector does not fire and the blinds fall back to the dusk timer.
"""

import datetime
import math
from typing import Optional

DEFAULT_HOLD = datetime.timedelta(minutes=5)


class LuxDuskDetector:
    def __init__(
        self,
        threshold: float = 2.0,
        hold: datetime.timedelta = DEFAULT_HOLD,
        release_factor: float = 1.5,
    ):
        self.threshold = threshold
        self.hold = hold
        self.release_factor = release_factor
        self.below_since: Optional[datetime.datetime] = None
        self.fired_on: Optional[datetime.date] = None

    @staticmethod
    def parse(value) -> Optional[float]:
        """HA state string to lux, None when unavailable or not a number."""
        try:
            lux = float(value)
        except (TypeError, ValueError):
            return None
        return None if math.isnan(lux) or lux < 0 else lux

    def update(
        self,
        lux: Optional[float],
        now: datetime.datetime,
        window_start: datetime.datetime,
        window_end: datetime.datetime,
    ) -> bool:
        """Feed one reading. True only on the reading that detects dusk."""
        if lux is None:
            return False
        if self.fired_on == now.date():
            return False
        if not (window_start <= now < window_end):
            self.below_since = None
            return False
        if lux < self.threshold:
            if self.below_since is None or self.below_since.date() != now.date():
                self.below_since = now
            if now - self.below_since >= self.hold:
                self.fired_on = now.date()
                self.below_since = None
                return True
            return False
        if lux >= self.threshold * self.release_factor:
            self.below_since = None
        return False

    def mark_done(self, day: datetime.date) -> None:
        """Dusk happened another way (the timer), do not fire again today."""
        self.fired_on = day
        self.below_since = None
