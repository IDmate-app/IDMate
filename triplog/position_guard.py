"""Hold back positions the car cannot have reached.

Some sources alternate between the live position and an old one that never
changes (for example the last parking spot). Such a point tears the track apart
and lets trips start or end in the wrong place. Same rule as position.py of the
Home Assistant integration.
"""

from __future__ import annotations

from detector import haversine_m

SLACK_M = 300.0         # GPS noise plus a speed value lagging behind
MIN_KMH = 60.0          # speed assumed at least, for the same reason
STILL_S = 300.0         # a far position that stays this long at standstill is real


class PositionGuard:
    """accept() tells whether a position fits what the car did before.

    A far-off position is taken once it moves like a car: the next different
    position is within reach of it. A frozen one never does that."""

    def __init__(self) -> None:
        self._last: tuple[float, float, float] | None = None  # lat, lon, time
        self._far: tuple[float, float, float] | None = None   # candidate
        self._far_since = 0.0

    @staticmethod
    def _near(ref: tuple, lat: float, lon: float, now: float, kmh: float) -> bool:
        reach = SLACK_M + max(kmh, MIN_KMH) / 3.6 * 1.5 * max(0.0, now - ref[2])
        return haversine_m(ref[0], ref[1], lat, lon) <= reach

    def accept(self, lat: float, lon: float, now: float, kmh: float) -> bool:
        here = (lat, lon, now)
        if self._last is None or self._near(self._last, lat, lon, now, kmh):
            # The very same point again proves nothing: keep the candidate.
            if self._last is None or (lat, lon) != self._last[:2]:
                self._far = None
            self._last = here
            return True
        far = self._far
        if far is None or not self._near(far, lat, lon, now, kmh):
            self._far, self._far_since = here, now
            return False
        moved = (lat, lon) != far[:2]
        if (moved and kmh > 0) or (kmh <= 0 and now - self._far_since >= STILL_S):
            self._last, self._far = here, None
            return True
        return False
