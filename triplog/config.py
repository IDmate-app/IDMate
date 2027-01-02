import os
import re

VERSION = "1.2.394"
# Projektseite, steht in den Fusszeilen der Ausdrucke
REPO_URL = "github.com/IDmate-app/IDMate"
# Stick firmware (IDTelemetry): the dashboard says when a newer release exists.
# The server asks GitHub every few hours; STICK_UPDATE_CHECK=0 switches it off.
STICK_FW_REPO = os.environ.get("STICK_FW_REPO", "IDmate-app/IDTelemetry")
STICK_UPDATE_CHECK = os.environ.get("STICK_UPDATE_CHECK", "1").strip().lower() not in ("0", "false", "no", "off")

# Time zone of the stored local times and of the UI. TIMEZONE, else the
# usual TZ of the container; an unknown name falls back to Europe/Berlin.
from zoneinfo import ZoneInfo as _ZoneInfo
TIMEZONE = os.environ.get("TIMEZONE") or os.environ.get("TZ") or "Europe/Berlin"
try:
    LOCAL_TZ = _ZoneInfo(TIMEZONE.lstrip(":"))
except Exception:
    TIMEZONE, LOCAL_TZ = "Europe/Berlin", _ZoneInfo("Europe/Berlin")

# InfluxDB
INFLUX_URL = os.environ.get("INFLUX_URL", "http://influxdb:8086")
INFLUX_TOKEN = os.environ.get("INFLUX_TOKEN", "")
INFLUX_ORG = os.environ.get("INFLUX_ORG", "home")
INFLUX_BUCKET = os.environ.get("INFLUX_BUCKET", "can-scan")
INFLUX_DEVICE = os.environ.get("INFLUX_DEVICE", "id7")

# ── Karte ──
# Adresse der Roundtrip-Instanz (z.B. http://192.168.1.10:8580). Ist sie
# gesetzt, beziehen ALLE Karten der App ihre Grundebene von deren eigener
# Weltkarte: Flask reicht die Vektorkacheln unter /tiles/{z}/{x}/{y}.mvt
# durch (kein CORS, kein fremder Host im Browser), gezeichnet wird im
# Browser nach den Regeln aus Roundtrip (static/mapstyle.js, maprules.js).
# Die Kartenstile (MAP_STYLES, Verwaltung/Profil) sind dann ohne Wirkung.
# Leer = wie bisher öffentliche Rasterkacheln (OSM, Carto, Esri).
ROUNDTRIP_URL = os.environ.get("ROUNDTRIP_URL", "").strip().rstrip("/")
# Own Valhalla routing service for the road-based range area on the dashboard
# (docker-compose.valhalla.yml). Empty = range circle only.
VALHALLA_URL = os.environ.get("VALHALLA_URL", "").strip().rstrip("/")
# Wind forecast on the map (wind.py): "open-meteo" to switch it on. Sends only
# fixed raster points of the region around the car, never its position.
WIND_SOURCE = os.environ.get("WIND_SOURCE", "").strip().lower()
WIND_URL = os.environ.get("WIND_URL", "https://api.open-meteo.com/v1/forecast").strip()
# Rain radar on the map, for the range and the read API (rain_radar.py): DWD first,
# RainViewer where the DWD composite has nothing. On with the weather (WIND_SOURCE)
# unless set; "" switches it off.
RAIN_SOURCE = os.environ.get("RAIN_SOURCE", "dwd,rainviewer" if WIND_SOURCE else "").strip().lower()
RAIN_DWD_URL = os.environ.get("RAIN_DWD_URL", "https://maps.dwd.de/geoserver/dwd/wms").strip()
RAIN_RV_URL = os.environ.get("RAIN_RV_URL", "https://api.rainviewer.com/public/weather-maps.json").strip()
# Rain on the past trips (trip_rain.py): how far back the one-off fill reaches (days)
RAIN_BACKFILL_DAYS = int(os.environ.get("RAIN_BACKFILL_DAYS", "365") or 365)
# Country whose grid mix (share of renewables, CO2) is fetched once a day from
# Energy-Charts for the charging report (grid_mix.py). Empty: off.
GRID_MIX_COUNTRY = os.environ.get("GRID_MIX_COUNTRY", "de").strip().lower()
# Vehicle mass incl. driver for the climb energy of the range per direction.
VEHICLE_MASS_KG = float(os.environ.get("VEHICLE_MASS_KG", "2200") or 2200)
# Long ferries on request (map button): OpenStreetMap via Overpass. Only a box
# around the car rounded to whole degrees is sent. Empty = button off.
FERRY_URL = os.environ.get("FERRY_URL", "https://overpass-api.de/api/interpreter,"
                           "https://overpass.private.coffee/api/interpreter,"
                           "https://overpass.kumi.systems/api/interpreter").strip()
# Ferries extracted once from the same .osm.pbf Valhalla was built from
# (osmium, see docs): used instead of the Overpass servers when present.
FERRY_FILE = os.environ.get("FERRY_FILE", os.path.join(
    os.path.dirname(os.environ.get("DB_PATH", "/data/triplog.db")) or ".", "ferries.geojson")).strip()

# ── InfluxDB field types (measurement "v") — ONE truth for all writers ──
# Field types are FIXED once a field has been written: a deviating type
# returns 422 field-type-conflict and the ENTIRE batch/day is discarded
# (real incidents: commits 9ebbbad, 73afef1, d951af9 = data loss).
# This table must be used identically by the MQTT bridge, replay (app.py)
# and the backfill import (import_job.py) — nobody casts Influx fields
# by hand anymore. Derived from the binary decoder (_BIN_FIELDS in app.py):
# fields WITHOUT a divisor are integers (with divisor: la, lo, s, p, r, ca, kw,
# od = FLOAT).
#
# CAUTION 'v' (speed): the correct type is INSTALLATION-DEPENDENT. Some
# buckets have established 'v' as float (incident 73afef1 = exactly this
# installation), others as integer (incident d951af9). A hardcoded value
# therefore ping-pongs endlessly between both worlds and breaks the other each time.
# Solution: overridable via ENV. Default = float for 'v' (bucket of this
# installation, confirmed by 73afef1 + another 422 on 2025-12-31). An
# installation whose bucket holds 'v' as integer sets:
#   INFLUX_INT_FIELDS=hd,u,i,c,dc,bt,et,pk,ls,bd,lp,ct,v
# Format: comma-separated field names. Empty string = ALL fields float.
# ct (cabin temperature, firmware 1.5.0) is a whole number like bt/et.
_INFLUX_INT_FIELDS_DEFAULT = "hd,u,i,c,dc,bt,et,pk,ls,bd,lp,ct"


def _parse_int_fields():
    raw = os.environ.get("INFLUX_INT_FIELDS")
    if raw is None:
        raw = _INFLUX_INT_FIELDS_DEFAULT
    return frozenset(f.strip() for f in raw.split(",") if f.strip())


INFLUX_INT_FIELDS = _parse_int_fields()


# Types the bucket itself reported in a field-type conflict ("already exists
# as type …"). They win over INFLUX_INT_FIELDS: the bucket is the truth, and a
# conflicting field would otherwise drop the WHOLE point (all fields).
INFLUX_TYPE_LEARNED = {}

_CONFLICT_RE = None


def influx_field_value(key, val):
    """Cast a numeric Influx field to the type fixed by this installation's
    schema. Use for EVERY write to measurement "v" so all writers agree."""
    learned = INFLUX_TYPE_LEARNED.get(key)
    if learned == "integer" or (learned is None and key in INFLUX_INT_FIELDS):
        return int(round(val))
    return float(val)


def learn_influx_type_conflict(err_text):
    """Read 'input field "x" on measurement "v" is type float, already exists
    as type integer' (InfluxDB 2.x) from a write error. Remembers the bucket's
    type for every such field; returns [(field, bucket_type)] newly learned."""
    global _CONFLICT_RE
    import re
    if _CONFLICT_RE is None:
        _CONFLICT_RE = re.compile(r'input field \\?"([^"\\]+)\\?" on measurement \\?"v\\?" is type (\w+), '
                                  r'already exists as type (\w+)')
    out = []
    for field, _new, existing in _CONFLICT_RE.findall(err_text or ""):
        kind = "integer" if existing.lower().startswith(("int", "uint")) else "float"
        if INFLUX_TYPE_LEARNED.get(field) != kind:
            INFLUX_TYPE_LEARNED[field] = kind
            out.append((field, kind))
    return out


# Auth
SECRET_KEY = os.environ.get("SECRET_KEY", "")
# Is a reverse proxy in front? Then its X-Forwarded-* headers name the visitor.
TRUST_PROXY = os.environ.get("TRUST_PROXY", "0").strip().lower() in ("1", "true", "yes", "on")

# SQLite
DB_PATH = os.environ.get("DB_PATH", "/data/triplog.db")

# Geocoding
GEOCODE_URL = os.environ.get("GEOCODE_URL", "https://nominatim.openstreetmap.org/reverse")
GEOCODE_USER_AGENT = "IDMate/1.0"
GEOCODE_RATE_LIMIT = 2.0  # Seconds between requests (Nominatim: min 1/s)
# Route planner (L-017): the place search. An own Photon (as the map server's /suche/api) when set,
# else Nominatim's search beside GEOCODE_URL.
PHOTON_URL = os.environ.get("PHOTON_URL", "").strip().rstrip("/")
# Backfill mode: slower interval used while bulk-imports/large catch-ups run,
# extended automatically by import jobs and the "fill gaps" button.
GEOCODE_BACKFILL_INTERVAL = float(os.environ.get("GEOCODE_BACKFILL_INTERVAL", "5.0"))
GEOCODE_BACKFILL_COOLDOWN_HOURS = float(os.environ.get("GEOCODE_BACKFILL_COOLDOWN_HOURS", "12"))

# Trip detection
TRIP_MIN_DISTANCE_KM = 0.5       # Minimum distance to count as a trip
TRIP_STOP_MINUTES = 5            # v==0 for >= X min = trip end
SCAN_INTERVAL_MINUTES = 10       # How often to scan for new trips
DATA_GAP_MINUTES = 5             # Data gap >= X min = trip end
SOC_JUMP_MIN = 5                 # SoC increase >= X% = a charge (trip end, external charge, charge cycles, between charges)
SOC_JUMP_STILL_KMH = 1.0         # avg speed below this since last SoC = "stood still" (not strict v==0)
GPS_MAX_KMH = 500                # GPS jumps > X km/h are filtered as invalid
MERGE_GAP_MIN = 10               # max minutes between split trips to count as one journey
# A trip's distance is counted from the previous trip's odo_end (the first odo
# sample of a trip often arrives a little late). A jump larger than this
# between the previous trip's end and this trip's first odometer is a
# telemetry outage, not a late sample: those km stay out of the trip and show
# up as a gap (admin → gaps) to be filled in by hand.
TRIP_ODO_GAP_KM = 5.0

# MQTT
MQTT_BROKER = os.environ.get("MQTT_BROKER", "mosquitto")
MQTT_PORT = int(os.environ.get("MQTT_BROKER_PORT", "1883"))
MQTT_USER = os.environ.get("MQTT_USER", "")
MQTT_PASS = os.environ.get("MQTT_PASS", "")
if not MQTT_USER and os.environ.get("MQTT_USERS"):      # the users of the broker: IDmate signs in as the first one
    MQTT_USER, _, MQTT_PASS = os.environ["MQTT_USERS"].split(",")[0].partition(":")
MQTT_TOPIC = os.environ.get("MQTT_TOPIC", "idmate/#")
MQTT_DATA_TOPIC = os.environ.get("MQTT_DATA_TOPIC", "tele/+/data")
MQTT_TLS = os.environ.get("MQTT_TLS", "0").lower() in ("1", "true", "yes")
MQTT_AES_KEY = "".join(os.environ.get("MQTT_AES_KEY", "").split())   # a pasted key may contain spaces
# Where more senders (Mate) reach the broker over TLS (mosquitto/README.md); shown in their QR code.
MQTT_TLS_HOST = os.environ.get("MQTT_TLS_HOST", "").strip()
MQTT_TLS_PORT = int(os.environ.get("MQTT_TLS_PORT", "").strip() or 3006)
# The own CA of the broker's certificate, written by mqtt_cert.py; missing with a public certificate.
MQTT_CA_FILE = os.environ.get("MQTT_CA_FILE", "/data/mqtt-ca.crt")
# Dashboard km − CAN odometer (km). Used on the charge print (reconciled
# against the card provider) and sent to the stick for ABRP, unless the BMS
# dialog learned another value.
_odo_off = float(os.environ.get("ODO_OFFSET_KM", "5"))
ODO_OFFSET_KM = int(_odo_off) if _odo_off.is_integer() else _odo_off

# Debug pages (/debug, scan-debug, influx-delete) — opt-in for safety;
# enable via ENABLE_DEBUG=1 in .env when needed.
ENABLE_DEBUG = os.environ.get("ENABLE_DEBUG", "0").lower() in ("1", "true", "yes")

# Language (DE or EN, can be overridden in settings)
LANGUAGE = os.environ.get("LANGUAGE", "DE").upper()

# Charge tracker
CHARGE_WEBHOOK_TOKEN = os.environ.get("CHARGE_WEBHOOK_TOKEN", "")

# TeslaMate import (optional, opt-in via ENV)
# Format: postgresql://user:pass@host:5432/dbname
# When unset, the import tab + API routes are hidden.
TESLAMATE_PG_URL = os.environ.get("TESLAMATE_PG_URL", "")


# ── Startup validation ────────────────────────────────────────────
# Don't fail-fast on missing values (local dev would break) but log
# loud warnings to stderr so prod-misconfigs surface in the boot log.
def _warn(msg: str) -> None:
    import sys
    sys.stderr.write(f"[config] WARN: {msg}\n")

if not SECRET_KEY:
    _warn("SECRET_KEY empty — a random one will be generated and stored in the DB. "
          "Set SECRET_KEY=<hex> in env for stable sessions across restarts.")
if not INFLUX_TOKEN:
    _warn("INFLUX_TOKEN empty — telemetry queries and writes will fail silently.")
elif INFLUX_TOKEN.startswith("change-me"):
    _warn("INFLUX_TOKEN is still the placeholder of the template — anyone who reaches the InfluxDB port "
          "can read and delete everything. How to change it: docs/installation.md.")
if MQTT_TOPIC and not MQTT_AES_KEY:
    _warn("MQTT_TOPIC subscribed but MQTT_AES_KEY empty — incoming AES-CBC payloads "
          "cannot be decrypted.")
elif MQTT_AES_KEY and not MQTT_AES_KEY.strip("0"):
    MQTT_AES_KEY = ""
    _warn("MQTT_AES_KEY is the public example key (all zeros) — anyone who reaches the broker can read and "
          "send telemetry. Generate one (openssl rand -hex 32) and enter it in .env and in every stick.")
elif MQTT_AES_KEY and not re.fullmatch(r"[a-fA-F0-9]{64}", MQTT_AES_KEY):
    MQTT_AES_KEY = ""
    _warn("MQTT_AES_KEY must be 32 bytes encoded as hex. Telemetry disabled.")
if CHARGE_WEBHOOK_TOKEN == "":
    _warn("CHARGE_WEBHOOK_TOKEN empty — /api/charge/reading webhook will refuse "
          "all requests (returns 503).")
