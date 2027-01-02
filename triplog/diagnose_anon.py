"""The option "without places" of the diagnostics export: one filter for every file on its way into the ZIP.

Positions are rounded to two decimals (about 1 km). Addresses, place names, destinations, reasons and notes become
"[place 12]": the same text always gets the same number, so the figures can still be followed."""
import csv
import io
import json
import re

COORD_KEY = re.compile(r"(?:^|_)(?:lat|lon|lng|la|lo)\d?$", re.I)
TEXT_KEY = re.compile(r"(?:^|_)(?:address|addr|location|location_name|destination|destinations|visit_reason|default_reason|"
                      r"notes?|title|share_title|place|polygon_coords)$", re.I)
NAMED_TABLES = {"locations", "charge_locations"}          # "name" is a place there
PRECISE = re.compile(r"(?<![\d.:])(-?\d{1,3}\.\d{2})\d{2,}(?![\d.])")
MIN_LEN = 5                 # shorter names are only replaced where they fill a whole field
SOURCES = ("SELECT start_address FROM trips", "SELECT end_address FROM trips", "SELECT destination FROM trips",
           "SELECT visit_reason FROM trips", "SELECT note FROM trips", "SELECT address FROM charges",
           "SELECT location_name FROM charge_sessions", "SELECT note FROM charge_sessions", "SELECT name FROM locations",
           "SELECT name FROM charge_locations", "SELECT note FROM charge_locations", "SELECT title FROM journeys",
           "SELECT share_title FROM journeys", "SELECT notes FROM journeys",
           "SELECT value FROM preset_values WHERE field IN ('destination', 'visit_reason')")
KEPT = ("SELECT name FROM purpose_meta", "SELECT purpose FROM trips", "SELECT name FROM operators",
        "SELECT plate FROM vehicles", "SELECT name FROM vehicles", "SELECT device FROM vehicles")


def _texts(db, queries):
    return {str(r[0]).strip() for q in queries for r in db.execute(q) if r[0] and str(r[0]).strip()}


class Anonymizer:
    def __init__(self, db):
        self._numbers = {}
        self._kept = _texts(db, KEPT)
        for text in sorted(_texts(db, SOURCES) - self._kept, key=len, reverse=True):
            self._label(text)

    def _label(self, text):
        return f"[place {self._numbers.setdefault(text, len(self._numbers) + 1)}]"

    def inside(self, text):
        """JSON as text: places inside longer texts, which the structure does not show."""
        for place, n in list(self._numbers.items()):
            quoted = json.dumps(place, ensure_ascii=False)[1:-1]
            if len(place) >= MIN_LEN and quoted in text:
                text = text.replace(quoted, f"[place {n}]")
        return text

    def log(self, text):
        """The log lines: known places and precise numbers."""
        return PRECISE.sub(r"\1", self.inside(text))

    def _string(self, s):
        if s.strip() in self._numbers:
            return self._label(s.strip())
        return PRECISE.sub(r"\1", s)

    def value(self, v, key=""):
        """A value of a JSON document, below *key*."""
        if isinstance(v, dict):
            return {(self._label(k) if k in self._numbers else k): self.value(x, str(k)) for k, x in v.items()}
        if isinstance(v, (list, tuple)):
            if len(v) >= 2 and all(isinstance(x, float) for x in v[:2]) and abs(v[0]) <= 180 and abs(v[1]) <= 180:
                return [round(x, 2) if isinstance(x, float) else self.value(x, key) for x in v]
            return [self.value(x, key) for x in v]
        if isinstance(v, str) and v:
            if TEXT_KEY.search(key) and v.strip() not in self._kept:
                return self._label(v.strip())
            return self._string(v)
        if isinstance(v, float) and COORD_KEY.search(key):
            return round(v, 2)
        return v

    def _cell(self, v, col, named):
        if not v:
            return v
        if COORD_KEY.search(col):
            try:
                return str(round(float(v), 2))
            except ValueError:
                return v
        if (TEXT_KEY.search(col) or (named and col == "name")) and v.strip() not in self._kept:
            return self._label(v.strip())
        if v[0] in "[{":
            try:
                return json.dumps(self.value(json.loads(v)), ensure_ascii=False)
            except ValueError:
                pass
        return self._string(v) if not re.fullmatch(r"-?[\d.]+", v) else v

    def table(self, name, content):
        """A CSV file, by its column names."""
        rows = csv.reader(io.StringIO(content))
        cols = next(rows, [])
        named = name.rsplit("/", 1)[-1].removesuffix(".csv") in NAMED_TABLES
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(cols)
        for row in rows:
            w.writerow([self._cell(v, c, named) for c, v in zip(cols, row)])
        return buf.getvalue()
