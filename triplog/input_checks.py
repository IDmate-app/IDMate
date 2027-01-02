"""Values from requests before they are stored or put into a query."""
import math
import re
from datetime import date, datetime


class BadValue(ValueError):
    """Answered with 400 by app.bad_value."""


class CsvEncodingError(BadValue):
    """The input is neither UTF-8 nor Windows-1252."""


def hex_color(value, default):
    """#rrggbb in lower case, *default* for anything else. Colours end up in style attributes."""
    m = re.fullmatch(r"#?([0-9a-fA-F]{6})", str(value or "").strip())
    return "#" + m.group(1).lower() if m else default


def number(value, low=None, high=None):
    """A finite number within the limits."""
    if isinstance(value, bool):
        raise BadValue(value)
    try:
        n = float(value)
    except (TypeError, ValueError, OverflowError):
        raise BadValue(value) from None
    if not math.isfinite(n) or (low is not None and n < low) or (high is not None and n > high):
        raise BadValue(value)
    return n


def optional_number(value):
    return None if value in ("", None) else number(value)


def sensor_number(value):
    """A number of a Home Assistant sensor. While the device sleeps, the state is a word instead of a number."""
    if isinstance(value, str) and value.strip().lower() in ("", "unavailable", "unknown", "none", "null"):
        return None
    return number(value) if value is not None else None


def integer(value, low=-(2**63), high=2**63 - 1):
    """Integer suitable for an SQLite binding, without rounding fractions."""
    try:
        n = int(value)
    except (TypeError, ValueError, OverflowError):
        raise BadValue(value) from None
    if isinstance(value, bool) or isinstance(value, float) and value != n or not low <= n <= high:
        raise BadValue(value)
    return n


def optional_id(value):
    """A missing selection or zero stands for an unassigned reference."""
    if value in ("", None):
        return None
    return integer(value) or None


def flag(value):
    return int(value) if isinstance(value, bool) else integer(value, 0, 1)


def id_list(values):
    if not isinstance(values, list):
        raise BadValue("ids")
    return [integer(v) for v in values]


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


def picked_day(value):
    """An explicit picker value must be valid before replacing the previous range."""
    if value in (None, ""):
        return ""
    text = day(value)
    # The visits page queries an extra day before and two days after.
    if not text or not "0001-01-02" <= text <= "9999-12-29":
        raise BadValue("date")
    return text


def checked_timestamp(value):
    """Validate a local or offset ISO value, keeping the caller's precision and time zone."""
    if not isinstance(value, str):
        raise BadValue("timestamp")
    value = value.strip()
    # Queries compare the calendar date by its first ten characters.
    if not day(value[:10]) or (len(value) > 10 and value[10] not in ("T", " ")):
        raise BadValue("timestamp")
    try:
        datetime.fromisoformat(value)
    except (ValueError, OverflowError):
        raise BadValue("timestamp") from None
    return value


def csv_text(raw):
    """Excel files can use Windows Western European encoding. Prefer UTF-8."""
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            return raw.decode("cp1252")
        except UnicodeDecodeError:
            raise CsvEncodingError() from None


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
