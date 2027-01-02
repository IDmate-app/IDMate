"""Vehicle values straight from TeslaMate's MQTT topics (teslamate/cars/<n>/…).

TeslaMate publishes one topic per value and only what has changed, all of it
retained. Feed keeps the current values and decides when a row is stored, like
the stick: while driving on every change, a few points after stopping, then
only when the state of charge changes. Other changes are shown, not stored. Link holds the connection to the broker.
Topics: https://docs.teslamate.org/docs/integrations/mqtt"""

import json
import logging
import math
import threading
import time
from collections import deque

from position_guard import PositionGuard

log = logging.getLogger("triplog.teslamate")

SETTLE_S = 0.5         # a summary arrives as a burst of topics: wait for its end …
MAX_WAIT_S = 1.5       # … but no longer: while driving there may be several a second, without a pause
MIN_GAP_S = 2          # at most one row in this time while driving
LIVE_GAP_S = 2         # the same for the dashboard, which also shows changes that are not stored
HEARTBEAT_S = 60       # standing in traffic: nothing changes, still a point
SILENT_S = 600         # without any message: the drive is over, no heartbeat
STILL_POINTS, STILL_GAP_S = 3, 10
QUEUE_ROWS = 5000

NUMBERS = {"battery_level": "s", "speed": "v", "power": "p", "heading": "hd", "odometer": "od",
           "outside_temp": "et", "inside_temp": "ct"}
RANGES = ("est_battery_range_km", "rated_battery_range_km", "ideal_battery_range_km")   # first one known


def _number(text):
    try:
        x = float(text)
    except ValueError:
        return None                             # "", "nil"
    return x if math.isfinite(x) else None


class Feed:
    """Current values of one car and what of them is to be stored."""

    def __init__(self):
        self.raw, self._guard = {}, PositionGuard()
        self._pos = None                        # from "location"; preferred over the two single topics
        self._changed = self._message = 0.0     # arrival of the last change / message
        self._sent = self._shown = 0.0
        self._waiting = None                    # arrival of the first change not looked at yet
        self._soc = None                        # state of charge last stored
        self._moving, self._still = False, 0

    def message(self, name, text, retained, now):
        """retained = the broker's stored value, sent on connecting: known, but nothing new."""
        if name == "location":
            try:
                d = json.loads(text)
                self._pos = (float(d["latitude"]), float(d["longitude"]))
            except (ValueError, KeyError, TypeError):
                return
        elif name not in NUMBERS and name not in RANGES and name not in ("latitude", "longitude", "state", "shift_state"):
            if name == "display_name":
                self.raw[name] = text           # only shown in the settings
            return
        self.raw[name] = text
        if not retained:
            self._changed = self._message = now
            if self._waiting is None:
                self._waiting = now

    def _values(self, now):
        out = {short: x for name, short in NUMBERS.items() if (x := _number(self.raw.get(name, ""))) is not None}
        out["v"] = max(0.0, out.get("v", 0.0)) if self.raw.get("state", "driving") == "driving" else 0.0
        out["pk"] = 1 if out["v"] == 0 and self.raw.get("shift_state") not in ("D", "R", "N") else 0
        for name in RANGES:
            if (x := _number(self.raw.get(name, ""))) is not None:
                out["r"] = x
                break
        pos = self._pos or (_number(self.raw.get("latitude", "")), _number(self.raw.get("longitude", "")))
        if None not in pos and self._guard.accept(*pos, now, out["v"]):
            out["la"], out["lo"] = pos
        return out

    def summary(self):
        """What has arrived, to recognise the car in the settings."""
        def num(name):
            return _number(self.raw.get(name, ""))
        return {"name": self.raw.get("display_name", ""), "soc": num("battery_level"), "km": num("odometer"),
                "position": self._pos is not None or None not in (num("latitude"), num("longitude"))}

    def _settled(self, now):
        return now - self._changed >= SETTLE_S or (self._waiting is not None and now - self._waiting >= MAX_WAIT_S)

    def live(self, now):
        """Changed values that tick() did not return, for the dashboard, or None. Call after tick()."""
        if self._changed <= self._shown or now - self._shown < LIVE_GAP_S or not self._settled(now):
            return None
        self._shown, self._waiting = now, None
        return self._values(now)

    def tick(self, now):
        """The row to store now, or None. Call about once a second."""
        if not self._message or not self._settled(now):
            return None
        speed = _number(self.raw.get("speed", "")) or 0
        driving = self.raw.get("state", "driving") == "driving" and (speed > 0 or self.raw.get("shift_state") in ("D", "R", "N"))
        if driving and now - self._message > SILENT_S:
            driving = False                     # TeslaMate or the car went quiet: no invented points
            self._moving, self._still = False, 0
        new = self._changed > self._sent
        if driving:
            self._still = STILL_POINTS
            due = (new and now - self._sent >= MIN_GAP_S) or now - self._sent >= HEARTBEAT_S
        elif self._still > 0:
            due = self._moving or now - self._sent >= STILL_GAP_S
            if due:
                self._still -= 1
        else:
            due = new and _number(self.raw.get("battery_level", "")) != self._soc
        if not due:
            return None
        self._moving, self._sent, self._shown, self._waiting = driving, now, now, None
        row = self._values(now)
        self._soc = row.get("s")
        return row


class Link:
    """One connection for the vehicle in the settings; start() again after a change."""

    def __init__(self, store, show=None):
        self._store = store                     # store(device, values, ts, live) → None or error
        self._show = show                       # show(device, values): dashboard only
        self._lock = threading.Lock()
        self._client = self._stop = self._feed = None
        self.cfg, self.state, self.last_message, self.last_stored = None, "off", None, None

    def start(self, cfg):
        """cfg {device, host, port, user, password, car, tls} or None = off."""
        with self._lock:
            if self._stop:
                self._stop.set()
            if self._client:
                self._client.disconnect()
                self._client.loop_stop()
            self._client = self._stop = self._feed = None
            self.cfg, self.state, self.last_message, self.last_stored = cfg, "off", None, None
            if not cfg:
                return
            import paho.mqtt.client as mqtt
            self.state = "connecting"
            feed, stop, prefix = Feed(), threading.Event(), f"teslamate/cars/{cfg['car']}/"
            lock = threading.Lock()

            def on_connect(client, userdata, flags, reason, props=None):
                if reason.is_failure:
                    self.state = "auth" if reason.value in (134, 135) else "unreachable"
                    log.warning("TeslaMate broker refused the connection: %s", reason)
                    return
                self.state = "waiting"
                client.subscribe(prefix + "+")

            def on_message(client, userdata, msg):
                now = time.time()
                with lock:
                    feed.message(msg.topic[len(prefix):], msg.payload.decode("utf-8", "replace"), msg.retain, now)
                self.state = "ok"
                if not msg.retain:
                    self.last_message = now

            def on_disconnect(client, userdata, flags, reason, props=None):
                if self.state != "auth" and not stop.is_set():
                    self.state = "lost"

            def on_connect_fail(client, userdata):
                self.state = "unreachable"

            client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"idmate-teslamate-{cfg['car']}-{id(feed):x}")
            if cfg.get("user"):
                client.username_pw_set(cfg["user"], cfg.get("password") or None)
            if cfg.get("tls"):
                client.tls_set()                    # the certificate is checked against the known authorities
            client.on_connect, client.on_message = on_connect, on_message
            client.on_disconnect, client.on_connect_fail = on_disconnect, on_connect_fail
            client.reconnect_delay_set(min_delay=2, max_delay=120)
            client.connect_async(cfg["host"], cfg["port"], 60)
            client.loop_start()
            self._client, self._stop, self._feed = client, stop, feed
            threading.Thread(target=self._run, args=(feed, lock, stop, cfg["device"]), name="teslamate", daemon=True).start()

    def _run(self, feed, lock, stop, device):
        queue, failed = deque(maxlen=QUEUE_ROWS), False
        while not stop.wait(1):
            try:
                now = time.time()
                with lock:
                    row = feed.tick(now)
                    seen = feed.live(now) if row is None else None
                if seen and self._show:
                    self._show(device, seen)
                if row:
                    queue.append((row, now))
                if failed and int(now) % 15:     # InfluxDB away: not every second
                    continue
                while queue and not stop.is_set():
                    values, ts = queue[0]
                    err = self._store(device, values, ts, len(queue) == 1)
                    if err:
                        if not failed:
                            log.warning("TeslaMate: not stored, kept for later: %s", err)
                        failed = True
                        break
                    queue.popleft()
                    failed, self.last_stored = False, ts
            except Exception:
                log.exception("TeslaMate feed")

    def received(self):
        """Feed.summary() of the connected car, or None before the first value."""
        feed = self._feed
        return feed.summary() if feed and feed.raw else None

    def feeds(self, device):
        """True while this vehicle comes from here: other sources are left out.
        Silent again for a while, they count again (TeslaMate may be down)."""
        return bool(self.cfg and self.last_message) and self.cfg["device"] == device \
            and time.time() - self.last_message < SILENT_S


link = None


def feeds(device):
    return link is not None and link.feeds(device)
