"""A route with its charging stops from few requests to the map server (Mate's ChargeRouting:
"Ein Server-Aufruf für die Route mit Stopps, danach lokal nachrechnen; nur bei Verfehlen
korrigieren und einmal neu"). The chain is found on the route without stops; one request
plans the route over its chargers, which is then worked out again. A further request only
where it falls short (the way over the chargers takes more than the plain route said) or
where a stop is no longer needed on it; at most max_calls requests, the matrix for chargers
off the route counted among them. A route the server refuses (400, no answer in time) is
tried over other chargers (the refused ones left out) - and where none goes, the plan's
stops are shown on the route without them: never a long trip without stops.

[route] plans one over chargers (in order, the driver's own stops are the caller's),
[track_of] makes its track; a route is whatever [route] gives (a dict, a test's track).
"""

from . import chain as charge_chain
from . import corridor
from .chargers import charger_name
from .planner import Plan

MAX_CALLS = 3
DETOUR_SLACK_S = 10 * 60.0
DETOUR_SHARE = 0.05
TINY_MIN = 5.0


def _why(e):
    return str(e) or type(e).__name__


def allowed_extra_s(base_s, expected_s):
    """How much longer than the plain route a way over the chargers may take: the chain's own detours half
    again, or a share of the drive, and a little slack - a charging stop is a few minutes off the motorway,
    never a way over other roads."""
    return max(expected_s * 1.5, base_s * DETOUR_SHARE) + DETOUR_SLACK_S


class Outcome:
    """What came out: the route to drive ([over_stops]: planned over the stops, else the plain one), the plan
    on it, how much it falls short (percent), the requests made, the chain's search (candidates, time) and
    what happened, for the notes."""

    def __init__(self, route, plan, over_stops, calls, candidates, micros, notes, first, short_percent=0.0, track=None):
        self.route = route
        self.plan = plan
        self.over_stops = over_stops
        self.calls = calls
        self.candidates = candidates
        self.micros = micros
        self.notes = notes
        self.first = first
        self.short_percent = short_percent
        self.track = track


class ChargeRouting:
    def __init__(self, route, track_of, matrix=None, max_calls=MAX_CALLS):
        self.route = route
        self._track_of = track_of
        self.matrix = matrix
        self.max_calls = max_calls
        self._tracks = {}

    def track_of(self, r):
        # the same route gives the same track: worked out once
        got = self._tracks.get(id(r))
        if got is None or got[0] is not r:
            got = (r, self._track_of(r))
            self._tracks[id(r)] = got
        return got[1]

    def plan(self, base, car, start, near, rules, own=(), route_it=True):
        notes = []
        own = list(own)
        st = {"calls": 0, "micros": 0}
        base_track = self.track_of(base)
        refused = set()
        exact = {}

        def lookup(p, r, kw):
            return [c for c in near(p, r, kw) if c not in refused]

        def chain(track):
            res = charge_chain.plan(track, car, start, lookup, rules, mandatory=own, exact_ways=exact)
            st["micros"] += res.micros
            return res
        res = chain(base_track)
        first = res

        def out(r, result, over):
            return Outcome(r, Plan(result.stops(rules.stop_extra_minutes), result.arrive_percent), over, st["calls"],
                           first.candidates, st["micros"], notes, first, result.short_percent, self.track_of(r))

        def others(r):
            return [lk.cand.charger for lk in r.links if lk.cand.charger not in own]
        if not others(res) or not route_it:
            return out(base, res, False)

        # the real way to chargers well off the route, one request for all of the chain's (and asked only once)
        far = [lk.cand for lk in res.links if not lk.cand.exact and not lk.cand.mandatory and lk.cand.off_m > corridor.EXACT_FROM_M]
        if self.matrix is not None and far and st["calls"] < self.max_calls - 1:
            st["calls"] += 1
            try:
                got = self.matrix(far, base_track)
            except Exception as e:
                notes.append("matrix failed: %s" % _why(e))
            else:
                for g in got:
                    if g.exact:
                        exact[g.charger] = g
                notes.append("matrix: " + ", ".join("%s %.1f km %.0f min" % (g.charger.network or "other", g.detour_m / 1000, g.detour_s / 60)
                                                    for g in got))
                res = chain(base_track)

        # the route over the chain's chargers; refused, the chain again without them
        planned = others(res)
        over = None
        base_s = base_track.seconds[-1] if base_track.seconds else 0.0
        # the chain on the plain route, for when no way over chargers is fit to take
        on_plain = res
        least_extra = None
        while st["calls"] < self.max_calls:
            st["calls"] += 1
            try:
                over = self.route(planned)
            except Exception as e:
                notes.append("route over %s refused: %s" % (", ".join(charger_name(c) for c in planned), _why(e)))
                refused.update(planned)
                res = chain(base_track)
                planned = others(res)
                over = None
                if not planned:
                    break
                continue
            # a way over the chargers far longer than the plain route and the chain's detours together is no
            # way to take ("soll ich jetzt fast 7 Stunden fahren, weil er die komplette Strecke über Leipzig
            # über Land fährt, statt auf der Autobahn"): those chargers out, the chain again with others near the route
            t = self.track_of(over)
            extra = (t.seconds[-1] if t.seconds else 0.0) - base_s
            allowed = allowed_extra_s(base_s, sum(lk.cand.detour_s for lk in res.links if not lk.cand.mandatory))
            least_extra = extra if least_extra is None else min(least_extra, extra)
            if extra <= allowed:
                break
            notes.append("route over %s %.0f min longer than without stops (allowed %.0f) - planned again with others" % (
                ", ".join(charger_name(c) for c in planned), extra / 60, allowed / 60))
            refused.update(planned)
            over = None
            res = chain(base_track)
            planned = others(res)
            if not planned:
                break
        # every try went a long way round ("Ich kann nicht einfach 2 Stunden Umweg fahren … mit 300 km Reichweite
        # auf der A9 bin ich wesentlich schneller"): none of them is taken, the plain route stays, its stops shown on it
        if over is None and least_extra is not None:
            notes.append("every route over chargers went a long way round (the least %.0f min longer) - the plain route kept, "
                         "the stops shown on it" % (least_extra / 60))
            return out(base, on_plain, False)
        if over is None:
            notes.append("no route over the chargers - the plan's stops shown on the route without them")
            return out(base, res, False)

        # worked out again on the route over the stops; once more where it falls short or a stop is not needed on it
        r = over
        timed = self._on_route(self.track_of(r), planned, car, start, rules, own)
        if st["calls"] < self.max_calls:
            short = timed.short_percent > charge_chain.SHORT_OK
            loose = None if short else self._needless(self.track_of(r), planned, timed, car, start, rules, own)
            nxt = None
            if short:
                # the chain again on the route as it really runs (the stops on it, others near it)
                again = chain(self.track_of(r))
                notes.append("falls short by %.1f %% on the route over the stops, planned again: " % timed.short_percent + again.describe())
                o = others(again)
                nxt = o if o != planned else None
            elif loose is not None:
                notes.append("stop at %s not needed on the route over the stops, left out" % charger_name(loose))
                nxt = list(planned)
                nxt.remove(loose)
            if nxt:
                st["calls"] += 1
                try:
                    r2 = self.route(nxt)
                except Exception as e:
                    notes.append("second route refused: %s" % _why(e))
                else:
                    t2 = self._on_route(self.track_of(r2), nxt, car, start, rules, own)
                    # the new one only where it is not worse
                    if t2.short_percent <= timed.short_percent + charge_chain.SHORT_OK:
                        r, timed, planned = r2, t2, nxt
        if timed.short_percent > charge_chain.SHORT_OK:
            notes.append("falls short by %.1f %%" % timed.short_percent)
        return out(r, timed, True)

    @staticmethod
    def _on_route(track, chargers, car, start, rules, own):
        """The plan on a route planned over [chargers] (and the driver's [own]): each of them a stop, the levels chosen anew."""
        every = list(chargers) + list(own)
        cands = corridor.candidates(track, lambda p, r, kw: [], rules, mandatory=every)
        return charge_chain.solve(track, cands, car, start, rules)

    def _needless(self, track, chargers, timed, car, start, rules, own):
        """A stop of [timed] charging only a little that the route can do without (16.11.2026: 13 -> 14 % before the end)."""
        for lk in timed.links:
            if lk.minutes < TINY_MIN and lk.cand.charger in chargers:
                rest = list(chargers)
                rest.remove(lk.cand.charger)
                if self._on_route(track, rest, car, start, rules, own).short_percent <= charge_chain.SHORT_OK:
                    return lk.cand.charger
        return None


def log_line(kind, km, start, plan, out, rules, weather):
    """The line of a plan for the notes: route, km and start, candidates, the chain with arrival and departure
    at each stop, the end against the least level, the weather, the requests, the time of the planning."""
    stops = "no stop" if not plan.stops else ", ".join(
        "%s %d kW at %.0f km %.0f->%.0f %% %.0f min%s" % (s.charger.network or "other", s.charger.kw, s.at_m / 1000,
                                                       s.arrive_percent, s.leave_percent, s.charge_minutes,
                                                       " over the limit" if s.over_limit else "")
        for s in plan.stops)
    return ("charging plan %s: %.0f km from %.0f %%, %d candidates, %s; %.0f %% at the end (least %.0f %%; at a charger %.0f %%, "
            "chargers from %d kW); %s; %d request(s)%s; %.1f ms planning" % (
                kind, km, start, out.candidates, stops, plan.arrive_percent, rules.at_destination, rules.at_charger,
                rules.min_kw, weather, out.calls, " (route over the stops)" if out.over_stops else "", out.micros / 1000.0))
