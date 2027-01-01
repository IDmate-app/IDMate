# Read API for display devices

[← README](../README.md)

`/api/v1` serves vehicle data to display clients – for example an app for Android Auto on a tablet in
the car. It only reads: what the dashboard already shows (latest state) plus the trip and charge lists.

**Off by default.** Until an admin switches it on, every `/api/v1` route answers `404`.

## Switching it on

*Admin → Interfaces → Read API for display devices*

1. Tick **Enable read API**.
2. Enter the address at which the device reaches the server (it goes into the QR code). Expose the API to
   the internet over HTTPS only; inside a VPN or the home network the LAN address is fine.
3. For each vehicle that should be readable: **Create QR code** and scan it with the app.

The QR code is shown once. IDmate keeps only the SHA-256 of the token, so a lost code cannot be displayed
again – create a new one; the previous access of that vehicle stops working at once. **Delete access**
revokes it. Each vehicle has its own access; a token never reads another vehicle.

QR content (JSON):

```json
{"v":1,"t":"idmate-read","url":"https://idmate.example/api/v1","token":"…","vehicle":"id7","name":"ID.7"}
```

## Requests

`Authorization: Bearer <token>` on every request except `/health`. JSON, times in ISO 8601 UTC.

| Endpoint | Returns |
|---|---|
| `GET /api/v1/health` | `{"ok": true, "api": 1}` – no token; `404` while the API is off |
| `GET /api/v1/capabilities` | telegram `caps`: the fields the server has for this vehicle, with their interval in seconds |
| `GET /api/v1/config` | vehicle (`id`, `name`, `model`), what IDmate delivers (`modules`), poll interval drive / parked |
| `GET /api/v1/status` | telegram `status`: latest state |
| `GET /api/v1/trips?limit=n` | telegram `trip`: the last *n* trips (default 10, at most 100) |
| `GET /api/v1/logbook?year=Y&month=M` | telegram `logbook`: one month of the logbook as `/trips/logbook` shows it (default: this month), see below |
| `GET /api/v1/logbook/options` | telegram `logbook_options`: purposes (private and main ones marked, with their colour), partners and occasions to pick from, and how often each was used lately (see below) |
| `POST /api/v1/trips/<id>` | change purpose, partner, occasion, note of a trip – only where the admin allowed it, see below |
| `GET /api/v1/trips/<id>/route` | telegram `route`: the way one trip went, for a map in the app, see below |
| `GET /api/v1/charging?limit=n` | telegram `charge`: the last *n* charges |
| `GET /api/v1/energy-model` | telegram `energy_model`: the vehicle's own consumption by speed |
| `GET /api/v1/rain` | telegram `rain`: rain around the vehicle's range, now and two hours ahead (see below) |
| `GET /api/v1/route-plan` | telegram `route_plan`: the trip planned on the route tab and sent to the car, empty `data` when none waits (see below) |
| `POST /api/v1/route-plan/<id>/taken` | the car took the plan over (or turned it down): it is no longer offered |
| `POST /api/v1/places` | the app's own places (Mate: home, its lists) for the route tab; each call replaces the last, an empty list clears them (see below) |
| `GET /api/v1/model-data` | telegram `model_data`: everything the vehicle's learned models rest on, for analysis (see below) |

| `GET /api/v1/display` | opens a **display session** and redirects to the dashboard, which then shows only its map (see below) |

`401` wrong or missing token · `404` API off · `429` too many wrong tokens from this address (same
cool-down as the login).

## The dashboard map on a display device

`GET /api/v1/display` with the token of a vehicle sets a session cookie and redirects to `/`. In that
session the dashboard renders as its map alone – the original map with the range circles, the road-based
range area, wind, the car – filling the window. A browser view on the device (the IDmate app draws one onto
the Android Auto surface) therefore shows exactly what the dashboard shows.

A display session is not an account:

- it may only `GET` the dashboard and what its map reads (state, live stream, trail, range area, range
  check, wind, ferries, place pins, map tiles) – everything else, and every request that writes, is `403`;
- it sees only the vehicle of its token;
- it ends when that access is deleted or the read API is switched off.

## Telegrams

One envelope for every source a client may have (stick, OBD dongle, backend, car, tablet):

```json
{"v": 1, "src": "backend", "ts": "2026-11-12T14:03:21Z", "seq": 4711, "type": "status",
 "data": {"soc": 71.5, "range": 312, "power": -12.4, "speed": 87, "lat": 50.1, "lon": 12.3,
          "odometer": 23456.7, "charging": false, "dc": false, "t_ext": 9, "t_batt": 21}}
```

- `ts` – time of the newest value (for lists: time of the answer); `seq` – counts up per vehicle, restarts
  with the server.
- **A field the server has no value for is left out** – never `null`, never `0`. `capabilities` lists
  exactly the fields `status` will contain.

| Field | Unit | Stick field |
|---|---|---|
| `soc` | % | `s` |
| `range` | km | – (IDmate's own figure: energy left ÷ consumption of the last 1000 km, as on the dashboard) |
| `power` | kW | `p` |
| `speed` | km/h | `v` |
| `lat`, `lon` | WGS84 | `la`, `lo` |
| `odometer` | km | `od` |
| `charging`, `dc` | bool | `c`, `dc` (true only while the newest telegram carries the bit) |
| `t_ext`, `t_batt` | °C | `et`, `bt` |

Trip items: `id`, `start`, `end`, `from`, `to`, `distance` (km), `soc_start`, `soc_end`, `energy` (kWh),
`consumption` (kWh/100 km). Charge items: `id`, `start`, `end`, `at`, `dc`, `soc_start`, `soc_end`,
`energy` (kWh), `energy_battery` (kWh), `power_avg` (kW), `home` (true for a wallbox charge), `lat`, `lon`
(where the car stood), `operator`, `cost` (the receipt's total). `/trips` serves no logbook details; they come
with `/logbook`.

The charges are those of the charge overview (wallbox meter, receipts, imports, detected external
charges), newest first; the first item is the last charge. `energy` is the grid side – what the meter
or the receipt says, the figure the overview lists –, `energy_battery` what reached the battery
(grid × charging efficiency). `dc` is false for a wallbox charge and, for an external one, follows
its average power (above 22 kW); it is left out when no power is known.

## Energy model

`GET /api/v1/energy-model` gives the consumption model IDmate learned for this vehicle – the one the range
on the dashboard and the range area on the map are computed with. It is fitted on the trips of the last
year (one trip = one point: average speed, kWh/100 km, outside temperature). Fields the server does not
know are left out; while the car has fewer than 20 usable trips there is no `consumption`.

| Field | Unit | Meaning |
|---|---|---|
| `consumption` | list of `{"v": km/h, "kwh100": kWh/100 km}` | consumption of the warm car by speed, 30 to 160 km/h in steps of 10, at `t_ext`: heating included, and the drag in the air's density at that temperature (cold air is denser: at 0 °C 7 % more drag than at 20 °C) |
| `t_ext` | °C | outside temperature `consumption` holds for: the car's sensor on the road; standing, the forecast at the car's place |
| `capacity` | kWh | usable battery capacity as IDmate learned it from the charges |
| `start` | kWh | energy of one start after standing long (measured on short trips) |
| `recent` | `{"hours", "distance" km, "consumption" kWh/100 km, "speed" km/h}` | what the trips ended in the last 6 hours add up to; speed over the time driven |
| `average` | same, with `"days"` | the same over the last 28 days |
| `basis` | `{"trips", "distance" km, "speed_max" km/h}` | what the model rests on; `speed_max` is the fastest trip average measured, above it the curve is extrapolated |
| `rain` | list of `{"level", "kwh100", "trips"}` | extra consumption in rain per grade of the rain raster (below), learned from the vehicle's own trips in rain against its dry trips; a grade appears once at least 8 trips (150 km) were driven in it. Add `kwh100` to `consumption` where `/rain` shows that grade on the way |
| `charging` | `{"curve": [[level_pct, kw], …], "share": [[batt_c, share, charges], …]}` | fast charging as learned from the vehicle's own DC charges (1.2.370): `curve` – power into a warm battery by level, only levels seen on at least 3 charges; `share` – the part of that curve the battery took at a battery temperature (the middle of a 2 K band), measured on charges whose charger proved strong (warm, they reached the curve) and gave at least 10 % more current later in the same charge than at that temperature – a charger at its own limit proves nothing (1.2.372); below 0.95 only from 2 such charges on. Missing where nothing is measured yet: keep your own figures there |

`v` is the average speed actually driven over a stretch, not the figure on the cruise control: the model
learns from trip averages, and a motorway trip at 130 averages about 110. `recent` and `average` come from
finished trips, so a trip in progress is not in them yet. A charging curve (`charge_curve`) is not served:
IDmate does not evaluate the charging power by state of charge so far.

```json
{"v": 1, "src": "backend", "ts": "2026-11-14T09:12:40Z", "seq": 7, "type": "energy_model",
 "data": {"capacity": 81.4, "t_ext": 5.0, "start": 0.3,
          "consumption": [{"v": 30, "kwh100": 20.0}, {"v": 100, "kwh100": 24.3}, {"v": 130, "kwh100": 27.6}],
          "recent": {"hours": 6, "distance": 120.0, "consumption": 21.7, "speed": 80},
          "average": {"days": 28, "distance": 1250.0, "consumption": 19.8, "speed": 55},
          "basis": {"trips": 240, "distance": 15200, "speed_max": 115}}}
```

## Rain

`GET /api/v1/rain` gives the rain layer of the dashboard map as data: the same area as the wind arrows
(the vehicle's range plus 50 km), the same raster the map draws and the range uses. Two radar sources
are folded into it – the Deutscher Wetterdienst (German composite, every 5 minutes, with a two-hour
nowcast) and, where that has no data, RainViewer (worldwide, the last two hours, no nowcast). Which source
a cell came from makes no difference.

| Field | Meaning |
|---|---|
| `cell_km` | size of a raster cell in km (5). Rows every `cell_km` in latitude, columns every `cell_km` along each row – fixed on the globe |
| `radius` | km around the vehicle the raster covers |
| `levels` | meaning of the grades: `1` light (0.1–1 mm/h), `2` moderate (1–5 mm/h), `3` heavy (over 5 mm/h) |
| `complete` | `false` while only now is there and the forecast is still being fetched (a few seconds) – ask again |
| `frames` | one per time step (15 min), oldest first |
| `frames[].t` | time of the radar picture, UTC |
| `frames[].kind` | `now` (the newest measured picture, always the first frame) or `forecast` |
| `frames[].src` | sources in this frame: `dwd`, `rainviewer` |
| `frames[].cells` | cells with rain only, as `[lat, lon, level]` (cell centre); dry cells are left out |

`frames` is empty while the rain layer is off on the server, the vehicle has no range area yet, or the
first raster is still being worked out (a few seconds – ask again). Forecast frames only cover the area
of the German composite.

**How to use it in an app**

1. Get the token as for every `/api/v1` route (QR code from *Admin → Interfaces*), send it as
   `Authorization: Bearer <token>`.
2. Ask `GET /api/v1/rain`. The raster changes at most every 15 minutes: ask every 5 minutes at most
   (the server keeps the result; asking more often costs nothing but gains nothing). The first answer
   usually comes at once with now only (`complete: false`): show it and ask again after
   5 seconds for the forecast. While `frames` is empty, ask again after 30 seconds.
3. Draw each cell as a rectangle around its centre: `cell_km / 111.2` degrees high and
   `cell_km / (111.2 · cos(lat))` degrees wide. Colours used on the IDmate map: grade 1 `#9ecae1`,
   2 `#4292c6`, 3 `#08519c`, about 45 % opaque.
4. Show the frame with `kind = "now"` by default; the forecast frames for a time slider or an
   animation. Name the sources listed in `src` (see below).
5. For a range along a route: take the grade of the cell and frame at the place and time the car gets
   there and add the `rain` extra of `GET /api/v1/energy-model` for that grade. Without a learned
   extra, rain does not change the range.

```sh
curl -H "Authorization: Bearer $TOKEN" https://idmate.example/api/v1/rain
```

The server asks the radar services itself; an app never talks to them. Terms the server keeps: the
Deutscher Wetterdienst's open data (GeoNutzV, source named), RainViewer's free API (personal,
non-commercial, attribution, cached tiles). A client that shows the data has to name the sources
the same way: "Deutscher Wetterdienst" and "RainViewer".

```json
{"v": 1, "src": "backend", "ts": "2026-11-17T23:41:00Z", "seq": 12, "type": "rain",
 "data": {"cell_km": 5.0, "radius": 350, "complete": true,
          "levels": {"1": "light, 0.1–1 mm/h", "2": "moderate, 1–5 mm/h", "3": "heavy, over 5 mm/h"},
          "frames": [{"t": "2026-11-17T23:40:00Z", "kind": "now", "src": ["dwd", "rainviewer"],
                      "cells": [[53.5162, 9.9848, 1], [53.5612, 10.0606, 2]]}]}}
```

Radar data: Deutscher Wetterdienst (dwd.de, GeoNutzV), RainViewer (rainviewer.com).

## Route plan

The route tab (`/route`) plans a trip with its charging stops on the server: the route over IDmate's own Valhalla
(`VALHALLA_URL`), the vehicle's consumption model, heights, weather, speed limits and the speed worth driving per
stretch. Up to three routes are offered (best of time and distance, fastest, shortest, or an alternative – only where
they are different roads), each with its own stops. "Send to Mate" keeps the chosen one for the car;
`GET /api/v1/route-plan` hands it to the display app for one day (for a later start: until a day after it), until it is
marked taken:

```json
{"id": 42, "sent": "2026-11-29T10:00:00Z", "from": {"lat": 52.0, "lon": 13.0}, "to": {"lat": 54.0, "lon": 13.0, "name": "Ziel"},
 "via": [{"lat": 53.1, "lon": 13.1, "name": "Halt"}], "kind": "best", "soc": 80,
 "rules": {"at_charger": 10, "at_destination": 15, "charge_up_to": 80, "min_kw": 100, "min_minutes": 0,
           "preferred": ["ionity", "enbw"], "only": true},
 "avoid": ["tolls"], "style": "optimal", "kmh": 130, "depart": "2026-11-30T06:00:00Z",
 "stops": [{"name": "…", "operator": "…", "network": "ionity", "kw": 350, "points": 6, "lat": 52.9, "lon": 13.0,
            "at_m": 100000, "arrive_pct": 12, "leave_pct": 60, "charge_min": 18, "leg_kmh": 140}],
 "arrive_pct": 30, "trip_min": 95, "speed": [140, 130], "line": [[52.0, 13.0], "…", [54.0, 13.0]]}
```

| Field | |
|---|---|
| `kind` | which route was chosen: `best` (distance weighed in), `fast`, `short`, `alt` (one of the map server's alternatives). A client that does not know one takes `fast`; `line` says where the route runs |
| `via` | the driver's own stops in the order driven, `name` may be missing |
| `rules.preferred`, `rules.only` | favourite networks; `only`: others just where those do not reach |
| `avoid` | any of `motorways`, `tolls`, `ferries`, `borders`; missing when nothing is avoided |
| `style`, `kmh` | `efficient` (few, longer stops), `optimal` (quickest arrival), `fast` (short stops); `kmh` only with a speed of the driver's own |
| `depart` | only for a later start |

`speed` is the advised speed per stretch (to each stop, then to the destination); `line` the route, thinned to a few
hundred points, for putting the stops in order. Place search for the tab: an own Photon when `PHOTON_URL` is set, else
Nominatim beside `GEOCODE_URL`. Charger list: OpenStreetMap (ODbL), `triplog/routeplan/data/schnelllader.tsv`.

### The app's places (L-018)

`POST /api/v1/places` with the places the app keeps, so the route tab offers them beside IDmate's own: as chips by
list (home first), as dots on the map, and first in the search while typing.

```json
{"categories": [{"id": "w", "name": "Arbeit"}],
 "places": [{"name": "Büro", "address": "Hafen 3, Hamburg", "lat": 53.54, "lon": 9.98, "category": "w",
             "home": false, "pinned": true, "uses": 4}]}
```

At most 50 lists and 500 places; names are cut at 100 characters, addresses at 200; places without a name or with a
point off the globe are left out. `uses` is how often the place was visited lately (sorts the chips). Answer:
`{"ok": true, "places": <kept>}`, `400` without a `places` list. On the tab, a point pressed long on the map (right-click
on a PC) becomes the destination and is planned at once; its name comes from the reverse geocoder (`/api/route/reverse`).

## Model data for analysis

`GET /api/v1/model-data` (and, for a logged-in user, the download `GET /api/model-data[?vehicle=id]`, linked on
Admin → Interfaces → consumption model) gives one JSON structure with everything the learned models rest on, made to
be recomputed: an analyst – a program or a person – shall be able to follow each step and to find where a model is
wrong and why. No positions, addresses, names, plate or tokens. Times are UTC to the minute, every key carries its
unit, tables are `{"columns": [...], "rows": [[...]]}`.

| part | holds |
|---|---|
| `about` | conventions, the model's formula and how it is fitted, what is **not** learned (wind, height, charging power), a list of checks with the fields each needs |
| `summary` | the model in one glance and how many rows each part has |
| `constants` | every constant of the fit |
| `consumption.model` | the fitted coefficients |
| `consumption.forms` | each form fitted on its own, with the coefficients and the error per fold of the cross validation |
| `consumption.fit_quality` | bias, mean absolute and root mean square residual, also by speed, temperature and trip length |
| `consumption.trips` | one row per trip of the last year: inputs, features, used or why not, robust weight, the model's figure, the residual, the fold |
| `consumption.start_energy`, `.rain`, `.recent` | the samples behind the start energy, the rain residuals per grade before the cut, the trips behind the figure of the last hours |
| `consumption.served_to_the_app` | exactly what `/energy-model` serves now |
| `capacity` | the capacity points with their source, the trend per battery, energy per percent by level band, charging efficiency |
| `level_display` | the display-against-bus level model with its learning points |
| `charging` | `book`: every charge of the last year from the charging book (energy at the wall and in the battery, levels, mean power – not where) and the charges the car's telemetry saw; `charges`: the fast charges the stick sent rows for, one by one (per percent of level: power, battery temperature, current, voltage, seconds; fragments left out); with `learned`: the charging curve by level and its share by battery temperature as these charges show them (from every charge, warm or not); the profile over all charges; the planner's built-in curve |
| `plans` | what the route planner said for the last 30 plans (levels, minutes, speeds – not where) |

The build reads the trip table and InfluxDB and can take a while on the first call; the answer is kept for ten
minutes. A part that fails says so (`{"error": ...}`) and leaves the rest.

## Modules

`config.modules` names what IDmate contributes: `dashboard`, the vehicle data above. Navigation, music and
messenger are parts of the app itself; IDmate neither delivers nor switches them.

## Logbook

`GET /api/v1/logbook?year=2026&month=11` gives one month of the vehicle's logbook, built exactly as the
server's own logbook page and PDF (`/trips/logbook`): a display app shows the same rows in its own layout.

| Field | Meaning |
|---|---|
| `year`, `month` | the month served |
| `months` | every month with trips, `"YYYY-MM"`, newest first – for a month picker |
| `edit` | whether this access may change trips (see below) |
| `rows` | the logbook's lines in order, each with `kind` and the fields below |
| `totals` | `odo_start`, `odo_end` (km), `trips`, `total`, `business`, `private`, `open`, `gaps` (km), `purposes` (km per business purpose) |
| `items` | every trip of the month: `id`, `start`, `end`, `from`, `to`, `odo_start`, `odo_end`, `distance`, `soc_start`, `soc_end`, `purpose`, `destination`, `visit_reason`, `note`, `private` |

Row kinds: `trip` – a business trip (`start`, `end`, `odo_start`, `odo_end`, `distance`, `from`, `to`, `purpose`,
`destination` = partner, `visit_reason` = occasion, `note`, `trips` = its id); `open` – the same without a
purpose yet (the logbook marks it); `private` – private trips in a row as one line (`start` of the first, `end`
of the last, `distance`, `count`, `trips` = their ids, no places); `gap` – a jump in the odometer between two
rows (`odo_start`, `odo_end`, `distance`). Private is what the purposes marked private say.

### What to pick from

`GET /api/v1/logbook/options` gives what the server's own trip list offers when trips are assigned: `purposes`
(`name`, `private`, `main` – the pinned main purpose of its quick button –, `color`), `destinations` and
`visit_reasons` (alphabetically), and `usage_30d`: for `purpose`, `destination` and `visit_reason` how often each
value was used on this vehicle in the last 30 days (`{"value": count}`). The trip list shows the used ones first,
most used on top with their count, then the rest alphabetically; an app does the same.

### Editing from the app

Off by default. *Admin → Interfaces → Read API for display devices*, per vehicle with an access: tick **Edit the
logbook from the app**. A new QR code keeps the setting. `GET /config` and `/logbook` tell the app (`edit`).

`POST /api/v1/trips/<id>` with a JSON object of any of `purpose`, `destination`, `visit_reason`, `note` (text;
`""` clears a field; at most 100, 200, 200 and 1000 characters). Only trips of the token's vehicle; nothing
else of a trip can be changed. Answer: telegram `trip` with the trip as `items` serves it.
`403` editing not allowed for this access · `404` no such trip of this vehicle · `400` no or wrong fields.
The server keeps its own logbook and trip log as they are; the app edits the same trips.

Every trip in `items` also carries what it used, as the trip list and the trip page show it: `energy` (kWh),
`consumption` (kWh/100 km) and `t_ext` (°C, outside temperature during the trip) – left out where unknown.

### The way of a trip

`GET /api/v1/trips/<id>/route` gives the way one trip of the token's vehicle went, for a map in the app – the
same points the trip page draws. Asked when the app opens a trip, not polled: it is the one request of the
read API that reads InfluxDB (imported GPX trips come from their waypoints).

| Field | Meaning |
|---|---|
| `id` | the trip |
| `points` | `[[lat, lon], …]` in driving order; points closer than about 10 m to the last one left out, at most 1500 (evenly spread), first and last kept; left out when the server has none |
| `start`, `end` | `lat`, `lon` and `name` (the geocoded address) where the trip began and ended, where known |

`404` no such trip of this vehicle.
