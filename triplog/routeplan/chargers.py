"""The fast chargers (50 kW and up) of Germany and Denmark (data/schnelllader.tsv, from
OpenStreetMap, ODbL) in a grid of 0.1 degree cells for looking up what lies near a
route, and the charging networks a driver can prefer (Mate's ChargerIndex and
ChargeNetworks).

Places are (lat, lon) tuples throughout the package.
"""

import math
import os
import re
import threading

M_PER_DEG = 111_320.0
CELL = 0.1
DATA_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "schnelllader.tsv")


def distance_m(a, b):
    """Metres between two (lat, lon) places, flat: plenty along a route."""
    x = (a[1] - b[1]) * math.cos(math.radians((a[0] + b[0]) / 2))
    y = a[0] - b[0]
    return math.sqrt(x * x + y * y) * M_PER_DEG


class Network:
    """A network by a pattern over the operator's name ("EnBW mobility+ AG und Co.KG", "EnBW")."""
    __slots__ = ("id", "name", "pattern")

    def __init__(self, id, name, rx):
        self.id = id
        self.name = name
        self.pattern = re.compile(rx, re.IGNORECASE)

    def runs(self, operator):
        return self.pattern.search(operator) is not None


# ordered by how many fast chargers of Germany and Denmark they run
NETWORKS = (
    Network("enbw", "EnBW", "enbw"), Network("shell", "Shell Recharge", "shell"), Network("ewe", "EWE Go", "ewe go"),
    Network("aral", "Aral pulse", r"\baral\b|bp europa"), Network("allego", "Allego", "allego"),
    Network("pfalzwerke", "Pfalzwerke", "pfalzwerke"),
    Network("vattenfall", "Vattenfall InCharge", "vattenfall|incharge"), Network("aldi", "ALDI", "aldi"),
    Network("tesla", "Tesla", "tesla"), Network("ionity", "IONITY", "ionity"), Network("eon", "E.ON Drive", r"e\.on"),
    Network("circlek", "Circle K", "circle k"), Network("mer", "Mer", r"^mer\b"),
    Network("total", "TotalEnergies", "total"), Network("clever", "Clever", "clever"),
    Network("comfortcharge", "Comfortcharge", "comfortcharge"), Network("teag", "TEAG Mobil", "teag"),
    Network("citywatt", "Citywatt", "citywatt"), Network("norlys", "Norlys", "norlys"), Network("ok", "OK", r"^ok\b"),
    Network("fastned", "Fastned", "fastned"), Network("jolt", "Jolt", "jolt"), Network("electra", "Electra", "electra"),
    Network("jet", "JET", r"^jet\b"), Network("enercity", "enercity", "enercity"),
    Network("lidl", "Lidl / Kaufland", "lidl|kaufland|schwarz"),
    # the further big ones in Denmark (L-037)
    Network("q8", "Q8", r"^q8\b"), Network("ewii", "EWII", "ewii"), Network("unox", "Uno-X", r"uno-?x\b"),
    Network("eviny", "Eviny", "eviny"), Network("spirii", "Spirii", "spirii"), Network("monta", "Monta", r"^monta\b"),
)


def network_of(operator):
    """The network that runs a charger of [operator], None for the many small ones."""
    if not operator or not operator.strip():
        return None
    return next((n.id for n in NETWORKS if n.runs(operator)), None)


def network_name(network_id):
    """The name to show for a network id, e.g. "TotalEnergies" for "total"."""
    if network_id is None:
        return None
    return next((n.name for n in NETWORKS if n.id == network_id), None)


def visit_rank(rating):
    """The driver's rating of a charger (0 none, 1-5) as a rank: 2 good, 1 unrated or middling, 0 poor."""
    if rating >= 4:
        return 2
    if 1 <= rating <= 2:
        return 0
    return 1


class Charger:
    """A fast charger: where, its highest power, how many points, who runs it. Compared by identity,
    as in the source (two entries of one site are two chargers)."""
    __slots__ = ("at", "kw", "points", "operator", "network")

    def __init__(self, at, kw, points, operator):
        self.at = (float(at[0]), float(at[1]))
        self.kw = int(kw)
        self.points = int(points)
        self.operator = operator
        self.network = network_of(operator)

    def __repr__(self):
        return "Charger(%.5f,%.5f %d kW %s)" % (self.at[0], self.at[1], self.kw, self.network or self.operator)


def charger_name(c, unnamed=""):
    """The network's name ("TotalEnergies", not its id "total"), else the operator's, and the power."""
    name = network_name(c.network) or c.operator
    return "%s · %d kW" % (name if name.strip() else unnamed, c.kw)


def display_name(c):
    """The network's name, else the operator's."""
    return network_name(c.network) or c.operator


_SPACES = re.compile(r"\s+")


def _cell(deg):
    return int(math.floor(deg / CELL))


class ChargerIndex:
    """The chargers in a grid of 0.1 degree cells."""

    def __init__(self, chargers):
        self.cells = {}
        for c in chargers:
            self.cells.setdefault((_cell(c.at[0]), _cell(c.at[1])), []).append(c)

    def near(self, p, radius_m, min_kw):
        """Chargers of at least [min_kw] within [radius_m] of [p]."""
        d_lat = radius_m / M_PER_DEG
        d_lon = radius_m / (M_PER_DEG * math.cos(math.radians(p[0])))
        out = []
        cells = self.cells
        for la in range(_cell(p[0] - d_lat), _cell(p[0] + d_lat) + 1):
            for lo in range(_cell(p[1] - d_lon), _cell(p[1] + d_lon) + 1):
                for c in cells.get((la, lo), ()):
                    if c.kw >= min_kw and distance_m(c.at, p) <= radius_m:
                        out.append(c)
        return out

    def all(self, min_kw, keep=lambda c: True):
        """Every charger of at least [min_kw] that [keep] takes, wherever it lies."""
        return [c for cell in self.cells.values() for c in cell if c.kw >= min_kw and keep(c)]

    def __len__(self):
        return sum(len(v) for v in self.cells.values())

    @staticmethod
    def read(path=DATA_FILE):
        """The list as shipped: lat, lon, kW, points, operator, tab-separated; '#' lines are its header."""
        chargers = []
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.rstrip("\r\n")
                if not line.strip() or line.startswith("#"):
                    continue
                fl = line.split("\t")
                if len(fl) < 4:
                    continue
                try:
                    # runs of spaces in the register ("Söhne  GmbH") made one
                    op = _SPACES.sub(" ", fl[4].strip()) if len(fl) > 4 else ""
                    chargers.append(Charger((float(fl[0]), float(fl[1])), int(fl[2]), int(fl[3]), op))
                except ValueError:
                    continue
        return ChargerIndex(chargers)


_loaded = None
_lock = threading.Lock()


def default_index():
    """The shipped list, read once on first use."""
    global _loaded
    if _loaded is None:
        with _lock:
            if _loaded is None:
                _loaded = ChargerIndex.read()
    return _loaded
