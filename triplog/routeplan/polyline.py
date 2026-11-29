"""Polylines with 6 decimals, as Valhalla writes and reads them."""

import math


def _round_half_up(x):
    # Math.round: half towards positive infinity
    return int(math.floor(x + 0.5))


def encode6(points):
    """(lat, lon) places as a polyline of 6 decimals."""
    out = []
    lat0 = lon0 = 0

    def put(v):
        x = ~(v << 1) if v < 0 else v << 1
        while x >= 0x20:
            out.append(chr((0x20 | (x & 0x1F)) + 63))
            x >>= 5
        out.append(chr(x + 63))
    for p in points:
        lat = _round_half_up(p[0] * 1e6)
        lon = _round_half_up(p[1] * 1e6)
        put(lat - lat0)
        put(lon - lon0)
        lat0, lon0 = lat, lon
    return "".join(out)


def decode6(s):
    """A polyline of 6 decimals as (lat, lon) places."""
    out = []
    i = 0
    lat = lon = 0
    n = len(s)
    while i < n:
        vals = []
        for _ in range(2):
            result = 0
            shift = 0
            while True:
                if i >= n:
                    raise ValueError("polyline ends inside a value")
                b = ord(s[i]) - 63
                i += 1
                result |= (b & 0x1F) << shift
                shift += 5
                if b < 0x20:
                    break
            vals.append(~(result >> 1) if result & 1 else result >> 1)
        lat += vals[0]
        lon += vals[1]
        out.append((lat / 1e6, lon / 1e6))
    return out
