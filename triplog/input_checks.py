"""Values from requests before they are stored or put into a query."""
import math
import re
from datetime import date


class BadValue(ValueError):
    """Answered with 400 by app.bad_value."""


def hex_color(value, default):
    """#rrggbb in lower case, *default* for anything else. Colours end up in style attributes."""
    m = re.fullmatch(r"#?([0-9a-fA-F]{6})", str(value or "").strip())
    return "#" + m.group(1).lower() if m else default


def number(value, low=None, high=None):
    """A finite number within the limits."""
    try:
        n = float(value)
    except (TypeError, ValueError):
        raise BadValue(value) from None
    if not math.isfinite(n) or (low is not None and n < low) or (high is not None and n > high):
        raise BadValue(value)
    return n


def latitude(value):
    return number(value, -90, 90)


def longitude(value):
    return number(value, -180, 180)


def radius(value, default=200):
    """Radius of a geofence in whole metres."""
    return default if value in (None, "") else int(number(value, 1, 100_000))


def day(value):
    """'YYYY-MM-DD' if the value is such a date, '' otherwise (the range filters read that as "not set")."""
    text = str(value or "").strip()
    try:
        return text if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text) and date.fromisoformat(text) else ""
    except ValueError:
        return ""


def device_tag(value, current=None):
    """Device tag to store: letters, digits, space and _ - . : @, or the tag the vehicle already has."""
    tag = str(value or "").strip()
    if not tag or tag == current or re.fullmatch(r"[\w .:@-]{1,64}", tag):
        return tag or None
    raise BadValue(tag)


def flux_str(value):
    """A value as quoted string of a Flux query."""
    text = str(value if value is not None else "")
    for plain, escaped in (("\\", "\\\\"), ('"', '\\"'), ("${", "\\${"), ("\n", "\\n"), ("\r", "\\r"), ("\t", "\\t")):
        text = text.replace(plain, escaped)
    return f'"{text}"'
