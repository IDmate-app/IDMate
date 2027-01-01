"""The chain of charging stops by dynamic programming (Mate's ChargeChain: "die beste Kette
von Stopps statt gierig den weitesten"): of all ways over the corridor's candidates the one
of the least time from driving there and back, stopping and charging by the car's curve -
on the condition that every charger and the destination is reached with the driver's least
level and the buffer for the way to it (Rules.buffer).

The levels the car leaves a charger with are steps of STEP %; the level it arrives with
counts from the step below (never more than it has). A plan that cannot keep the least
levels anywhere (no charger in reach, a start below the reserve) still gets the least
shortfall: each percent short weighs SHORT_MIN minutes, far more than any detour, so the
plan is as good as the chargers allow and the shortfall is said. Further costs, in minutes:
STOP_MIN for each stop (in and out, plugging), a network outside the chosen ones
OUTSIDE_MIN, a charger the driver rated poorly POOR_MIN or not yet UNRATED_MIN, charging
above the driver's highest level OVER_MIN (only where nothing else reaches).
"""

import math
import time
from itertools import compress, repeat
from operator import add, lt, mul, sub

from . import corridor
from . import energy
from . import planner
from .chargers import visit_rank

STEP = 1.0
STOP_MIN = 4.0
OUTSIDE_MIN = 15.0
POOR_MIN = 20.0
UNRATED_MIN = 3.0
OVER_MIN = 60.0
SHORT_MIN = 1000.0
# a shortfall below this counts as none (the steps' rounding)
SHORT_OK = 0.05
TIE_KW = 0.0005
MAX_KW = 400
TIE_END = 0.0001
# of chains equal in time the one arriving lower at its chargers ("wenn ich mit 5 % am Lader ankommen will,
# wäre nicht schlecht, wenn er das auch ungefähr erreicht"): the car charges as fast from 5 as from 25 %
TIE_LOW = 0.02
# the road may give a little back going down: candidates are looked at a little beyond what the level reaches
REACH_SLACK = 5.0
WIDE_KW = 50
WIDE_M = 5_000.0

INF = math.inf


class Link:
    """A stop of the chain: where, with what it arrives and leaves, and how long it charges."""
    __slots__ = ("cand", "arrive", "leave", "minutes", "over_limit")

    def __init__(self, cand, arrive, leave, minutes, over_limit):
        self.cand = cand
        self.arrive = arrive
        self.leave = leave
        self.minutes = minutes
        self.over_limit = over_limit


class Result:
    """The chain found: its stops, the level at the destination, the cost the chain was chosen by (minutes
    with the weights above), how much it falls short of the least levels (percent, 0 when it keeps them),
    and the trip's time."""
    __slots__ = ("links", "arrive_percent", "cost", "short_percent", "trip_minutes", "candidates", "micros", "field")

    def __init__(self, links, arrive_percent, cost, short_percent, trip_minutes, candidates=0, micros=0, field=""):
        self.links = links
        self.arrive_percent = arrive_percent
        self.cost = cost
        self.short_percent = short_percent
        self.trip_minutes = trip_minutes
        self.candidates = candidates
        self.micros = micros
        self.field = field

    @property
    def charge_minutes(self):
        return sum(lk.minutes for lk in self.links)

    def stops(self, extra_minutes=planner.STOP_EXTRA_MINUTES):
        return [planner.Stop(lk.cand.charger, lk.cand.along_m, lk.arrive, lk.leave, lk.minutes, lk.over_limit, extra_minutes)
                for lk in self.links]

    def describe(self):
        if not self.links:
            return "no stop"
        return ", ".join("%s %.0f->%.0f %% %.0f min" % (lk.cand, lk.arrive, lk.leave, lk.minutes) for lk in self.links)


def _round_half_up(x):
    return int(math.floor(x + 0.5))


class Model:
    """Everything a solve works on, worked out once: the nodes (0 the start at track index [from_index],
    1..n the candidates, n + 1 the destination), the energy between them ([scale]: what the car really took
    against the model so far), the least levels and costs of each node, the charging times."""

    def __init__(self, track, cands, car, start, rules, from_index=0, scale=1.0, step=STEP):
        self.track = track
        self.cands = list(cands)
        self.start = start
        self.rules = rules
        self.from_index = from_index
        self.scale = scale
        self.step = step
        n = self.n = len(self.cands)
        dest = self.dest = n + 1
        levels = self.levels = _round_half_up(100.0 / step)
        self.cap_level = min(max(int(math.floor(rules.charge_up_to / step + 1e-9)), 0), levels)
        self.cap_wh = float(car.capacity_wh)
        idx = self.idx = [from_index] + [c.index for c in self.cands] + [track.size - 1]
        self.node_wh = [track.wh[i] for i in idx]
        from_m = track.metres[from_index]
        # percent of the way there and back for each candidate, half before and half after the stop
        wh_per_m = energy.trip_w(corridor.APPROACH_KMH, car) / corridor.APPROACH_KMH / 1000.0 * scale
        self.half_detour = [0.0] + [c.detour_m * wh_per_m / self.cap_wh * 100.0 / 2 for c in self.cands] + [0.0]
        self._required = [0.0] * (n + 2)
        for k in range(1, n + 2):
            least = rules.at_destination if k == dest else rules.at_charger
            self._required[k] = least + rules.buffer((track.metres[idx[k]] - from_m) / 1000.0)
        self._stop_min = [0.0] + [self._stop_cost(c) for c in self.cands] + [0.0]
        # the candidates the chain may not pass (the driver's own stops at a charger): the next one at or after each node
        nm = [0] * (n + 2)
        nxt = dest
        for k in range(dest, -1, -1):
            nm[k] = nxt
            if 1 <= k <= n and self.cands[k - 1].mandatory:
                nxt = k
        self.next_mandatory = nm
        tables = {}
        self.table = [None] * (n + 2)
        for k in range(1, n + 1):
            kw = self.cands[k - 1].charger.kw
            t = tables.get(kw)
            if t is None:
                t = tables[kw] = charge_table(kw, car, step, levels)
            self.table[k] = t

    def required(self, k):
        return self._required[k]

    def stop_minutes(self, k):
        return self._stop_min[k]

    def used(self, i, j):
        """Percent used from leaving node [i] to arriving at node [j]."""
        return (self.node_wh[j] - self.node_wh[i]) * self.scale / self.cap_wh * 100.0 + self.half_detour[i] + self.half_detour[j]

    def along(self, i, j):
        """Percent along the route alone from [i] to [j] (no detours), for cutting the search short."""
        return (self.node_wh[j] - self.node_wh[i]) * self.scale / self.cap_wh * 100.0

    def charged(self, k, level):
        """Minutes charging at node [k] from level step 0 to [level] (cumulative)."""
        return self.table[k][level]

    def charge_minutes(self, k, frm, to):
        """Minutes charging at node [k] from [frm] to [to] percent (between the steps in a line)."""
        if to <= frm:
            return 0.0
        t = self.table[k]
        levels = self.levels
        step = self.step

        def at(p):
            x = min(max(p / step, 0.0), float(levels))
            i = min(int(math.floor(x)), levels - 1)
            return t[i] + (t[i + 1] - t[i]) * (x - i)
        return at(to) - at(frm)

    def bucket(self, p):
        return min(max(int(math.floor(p / self.step + 1e-9)), 0), self.levels)

    def over(self, level):
        return OVER_MIN if level > self.cap_level else 0.0

    def short_cost(self, k, arrive):
        return SHORT_MIN * max(0.0, self._required[k] - arrive)

    def arrive_cost(self, k, arrive):
        """Arriving at charger [k] with [arrive]: the shortfall, and of equals the lower level."""
        return self.short_cost(k, arrive) + TIE_LOW * arrive

    def end_cost(self, arrive):
        """The destination's cost of arriving with [arrive]: the shortfall, and of equals the higher level."""
        return self.short_cost(self.dest, arrive) - TIE_END * arrive

    def drive_minutes(self):
        return (self.track.seconds[-1] - self.track.seconds[self.from_index]) / 60.0

    def _stop_cost(self, c):
        if c.mandatory:
            return 0.0
        rules = self.rules
        rank = visit_rank(rules.rating(c.charger))
        outside = OUTSIDE_MIN if rules.preferred and not corridor.preferred(c.charger, rules) else 0.0
        rated = POOR_MIN if rank == 0 else (UNRATED_MIN if rank == 1 else 0.0)
        # of equals the stronger charger, then the one further along
        return STOP_MIN + rules.stop_penalty_minutes + c.detour_s / 60.0 + outside + rated + TIE_KW * (MAX_KW - min(c.charger.kw, MAX_KW))


def _first_level(lo, hi, ok):
    """The first level in [lo, hi] for which [ok] holds (ok rises with the level), hi + 1 for none."""
    while lo <= hi:
        mid = (lo + hi) // 2
        if ok(mid):
            hi = mid - 1
        else:
            lo = mid + 1
    return lo


def solve(track, cands, car, start, rules, from_index=0, scale=1.0, step=STEP):
    """The best chain over [cands] (sorted along the route) from [start] % at track index [from_index].
    Runs in O(candidates in reach x candidates x levels). The same recursion as the source; the levels
    of one pair of nodes are worked out side by side."""
    t0 = time.perf_counter_ns()
    m = Model(track, cands, car, start, rules, from_index, scale, step)
    n, dest, L = m.n, m.dest, m.levels
    # arrive[j][b]: least cost to arrive at candidate j with level step b; where from (node, level step left with)
    arrive = [None] + [[INF] * (L + 1) for _ in range(n)]
    from_node = [None] + [[-1] * (L + 1) for _ in range(n)]
    from_level = [None] + [[-1] * (L + 1) for _ in range(n)]
    # depart_arg[i][l]: the arrival step it charged from to leave candidate i with level step l
    depart_arg = [None] * (n + 1)
    best_end = INF
    end_node = -1
    end_level = -1
    node_wh, half, cap_wh, sc = m.node_wh, m.half_detour, m.cap_wh, scale
    req = m._required
    stop_min = m._stop_min
    nm = m.next_mandatory
    cap = m.cap_level
    lstep = [lv * step for lv in range(L + 1)]
    top = L * step + REACH_SLACK
    req_d = req[dest]

    # from the start: one level, the one the car has
    last = min(nm[0], n)
    for j in range(1, last + 1):
        if (node_wh[j] - node_wh[0]) * sc / cap_wh * 100.0 > start + REACH_SLACK:
            break
        a = start - ((node_wh[j] - node_wh[0]) * sc / cap_wh * 100.0 + half[0] + half[j])
        if a < 0:
            continue
        b = m.bucket(a)
        c = 0.0 + stop_min[j] + (SHORT_MIN * max(0.0, req[j] - a) + TIE_LOW * a)
        if c < arrive[j][b]:
            arrive[j][b] = c
            from_node[j][b] = 0
            from_level[j][b] = -1
    if nm[0] == dest:
        a = start - m.used(0, dest)
        c = 0.0 + (SHORT_MIN * max(0.0, req_d - a) - TIE_END * a)
        if c < best_end:
            best_end, end_node, end_level = c, 0, -1

    for i in range(1, n + 1):
        # leaving with l: the cheapest arrival at or below l charged up to l
        arr_i = arrive[i]
        tab = m.table[i]
        dep = [INF] * (L + 1)
        darg = [-1] * (L + 1)
        best = INF
        arg = -1
        lf = -1
        for lv in range(L + 1):
            v = arr_i[lv] - tab[lv]
            if v < best:
                best = v
                arg = lv
            if arg < 0:
                continue
            if lf < 0:
                lf = lv
            dep[lv] = best + tab[lv] + (OVER_MIN if lv > cap else 0.0)
            darg[lv] = arg
        depart_arg[i] = darg
        if lf < 0:
            continue
        wi = node_wh[i]
        hi = half[i]
        # on to the candidates in reach, not past the next of the driver's own stops; for a level the
        # candidates are looked at in order until the first beyond reach, so a candidate is looked at from
        # the levels that reach it and all before it
        last = min(nm[i], n)
        pm = -INF
        for j in range(i + 1, last + 1):
            al = (node_wh[j] - wi) * sc / cap_wh * 100.0
            if al > pm:
                pm = al
            if pm > top:
                break
            u = (node_wh[j] - wi) * sc / cap_wh * 100.0 + hi + half[j]
            l0 = _first_level(lf, L, lambda lv: not (pm > lstep[lv] + REACH_SLACK) and not (lstep[lv] - u < 0))
            if l0 > L:
                continue
            arr_j = arrive[j]
            sj = stop_min[j]
            rq = req[j]
            b0 = m.bucket(lstep[l0] - u)
            bl = m.bucket(lstep[L] - u)
            cnt = L + 1 - l0
            if bl - b0 != L - l0:
                # the levels do not map one to one onto the arrival steps (a way down that gives back more
                # than it takes): one at a time
                for lv in range(l0, L + 1):
                    a = lstep[lv] - u
                    b = m.bucket(a)
                    c = dep[lv] + sj + (SHORT_MIN * max(0.0, rq - a) + TIE_LOW * a)
                    if c < arr_j[b]:
                        arr_j[b] = c
                        from_node[j][b] = i
                        from_level[j][b] = lv
                continue
            # below the least level the shortfall counts, above it only the tie
            lr = _first_level(l0, L, lambda lv: not (lstep[lv] - u < rq))
            av = list(map(sub, lstep[l0:], repeat(u, cnt)))
            k = lr - l0
            low = [(d + sj) + (SHORT_MIN * (rq - a) + TIE_LOW * a) for d, a in zip(dep[l0:lr], av[:k])]
            cost = low + list(map(add, map(add, dep[lr:], repeat(sj, L + 1 - lr)), map(mul, repeat(TIE_LOW, cnt - k), av[k:])))
            seg = arr_j[b0:b0 + cnt]
            better = list(compress(range(cnt), map(lt, cost, seg)))
            if better:
                fn = from_node[j]
                fl = from_level[j]
                for t in better:
                    b = b0 + t
                    arr_j[b] = cost[t]
                    fn[b] = i
                    fl[b] = l0 + t
        if nm[i] == dest:
            ud = m.used(i, dest)
            for lv in range(lf, L + 1):
                a = lstep[lv] - ud
                c = dep[lv] + (SHORT_MIN * max(0.0, req_d - a) - TIE_END * a)
                if c < best_end:
                    best_end, end_node, end_level = c, i, lv

    # back from the destination: each stop with the step it left with
    chain = []
    node, level = end_node, end_level
    while node > 0:
        chain.append((node, level))
        b = depart_arg[node][level]
        node, level = from_node[node][b], from_level[node][b]
    chain.reverse()
    return exact(m, chain, best_end, time.perf_counter_ns() - t0)


def exact(m, chain, cost=None, nanos=0):
    """The chain's levels and times worked out without steps: the arrival as it is, charged up to the step
    chosen (or not at all where it arrives above it). Also the cost of [chain] by the same rules as solve."""
    if cost is None:
        cost = chain_cost(m, chain)
    level = m.start
    prev = 0
    short = 0.0
    minutes = 0.0
    links = []
    for k, lv in chain:
        a = level - m.used(prev, k)
        short = max(short, m.required(k) - a)
        leave = planner.long_enough(max(a, lv * m.step), m.rules, lambda x, k=k, a=a: m.charge_minutes(k, a, x))
        mins = m.charge_minutes(k, a, leave)
        minutes += mins + min(m.stop_minutes(k), STOP_MIN) + m.cands[k - 1].detour_s / 60.0
        level = leave
        prev = k
        links.append(Link(m.cands[k - 1], a, leave, mins, leave > m.rules.charge_up_to + 0.5))
    end = level - m.used(prev, m.dest)
    short = max(short, m.required(m.dest) - end)
    return Result(links, end, cost, max(0.0, short), m.drive_minutes() + minutes, m.n, nanos // 1000, field(m))


def field(m):
    """The candidates for the log: each with the level it is reached with straight from the start, the
    level it needs (least + buffer) and the minutes its stop weighs, so it can be seen why a charger was
    or was not taken."""
    return "; ".join("%s: %.0f %% straight, needs %.1f %%, stop %.0f min" % (
        m.cands[k - 1], m.start - m.used(0, k), m.required(k), m.stop_minutes(k)) for k in range(1, m.n + 1))


def chain_cost(m, chain):
    """The cost of [chain] (node, level step left with) as solve counts it; infinite where it cannot be driven."""
    cost = 0.0
    leave = m.start
    prev = 0
    for k, lv in chain:
        if k <= prev or m.next_mandatory[prev] < k:
            return INF
        a = leave - m.used(prev, k)
        if a < 0:
            return INF
        b = m.bucket(a)
        if lv < b:
            return INF
        cost += m.stop_minutes(k) + m.arrive_cost(k, a) + m.charged(k, lv) - m.charged(k, b) + m.over(lv)
        leave = lv * m.step
        prev = k
    if m.next_mandatory[prev] != m.dest:
        return INF
    return cost + m.end_cost(leave - m.used(prev, m.dest))


def plan(track, car, start, near, rules, from_index=0, scale=1.0, mandatory=(), exact_ways=None, keep=()):
    """The chain for a route as the planner needs it: only the chosen networks where they reach, else all
    of them; where the strong chargers near the route do not reach, weaker or farther ones too ("a stop
    below the reserve is better than none"). [mandatory]: the driver's own stops at chargers.
    [exact_ways]: the ways the map server gave (matrix), by charger, in place of the estimate."""
    ways = exact_ways or {}

    def with_(r):
        cs = []
        for c in corridor.candidates(track, near, r, from_index, mandatory, keep):
            e = ways.get(c.charger)
            cs.append(c.with_detour(e.detour_m, e.detour_s) if e is not None else c)
        return solve(track, cs, car, start, r, from_index, scale)
    best = with_(rules)
    if best.short_percent > SHORT_OK and rules.strict:
        best = _better(best, with_(rules.copy(only=False)))
    if best.short_percent > SHORT_OK:
        best = _better(best, with_(rules.copy(only=False, min_kw=min(rules.min_kw, WIDE_KW),
                                              search_m=max(rules.search_m, WIDE_M))))
    return best


def _better(a, b):
    return b if b.short_percent < a.short_percent - SHORT_OK else a


def charge_table(kw, car, step, levels):
    """Minutes from empty up to each level step at a charger of [kw], by the car's curve."""
    t = [0.0] * (levels + 1)
    step_wh = car.capacity_wh * step / 100.0
    for k in range(levels):
        w = max(min(kw * 1000.0, energy.dc_curve_w((k + 0.5) * step_wh, car)), 1_000.0)
        t[k + 1] = t[k] + step_wh / w * 60.0
    return t
