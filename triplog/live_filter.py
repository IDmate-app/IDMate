"""Which stick telegrams count as the current state of a vehicle.

Everything a stick sends is stored with its own time, also what it kept during a radio gap. Live on the dashboard, in the
Home Assistant export and on guest links is only what is from now: not older than the newest telegram of the same device,
not from long ago and not from ahead. Values that are stored only come back from the database with their real time."""
import logging
import time

import config

log = logging.getLogger("triplog.live")

MAX_AGE_S = 15 * 60
MAX_AHEAD_S = 10 * 60           # clocks of sticks are not exact
KNOWN_FOR_S = 30


class LiveFilter:
    def __init__(self, get_db):
        self._get_db = get_db
        self._newest = {}                   # device -> time of its newest telegram, never ahead of the server clock
        self._known, self._read_at = set(), None

    def known(self, device):
        """A vehicle has this device (without any vehicle: the configured default). Others get no live state and no
        timer, their values are stored so that a vehicle can be added later."""
        now = time.monotonic()
        if self._read_at is None or now - self._read_at > KNOWN_FOR_S:
            try:
                db = self._get_db()
                try:
                    rows = db.execute("SELECT DISTINCT device FROM vehicles WHERE device IS NOT NULL AND device != ''").fetchall()
                finally:
                    db.close()
                self._known, self._read_at = {r["device"] for r in rows} or {config.INFLUX_DEVICE}, now
            except Exception:               # never lose live data to a busy database
                log.warning("live: vehicles not readable", exc_info=True)
                return True
        return device in self._known

    def current(self, device, ts):
        """Is a telegram with this time the newest state? Remembers it if so."""
        now = time.time()
        if not isinstance(ts, (int, float)) or not now - MAX_AGE_S <= ts <= now + MAX_AHEAD_S:
            return False
        ts = min(ts, now)
        if ts < self._newest.get(device, 0):
            return False
        self._newest[device] = ts
        return True
