# User manual

[← README](../README.md)

A short tour of every page. The vehicle in the header is the active one; most pages show its data.

- [Dashboard](#dashboard)
- [Trip log](#trip-log)
- [Journeys](#journeys)
- [Charge tracker](#charge-tracker)
- [Analysis](#analysis)
- [Electricity and charging cost](#electricity-and-charging-cost)
- [Exports](#exports)
- [Settings](#settings)
- [Profile](#profile)

## Dashboard

![Dashboard](screenshots/Dashboard.png)

Live map with heading, SoC, range (from your recent consumption), charging state and the last trip. Updates every few seconds while the car is awake.

**Learn BMS** (Settings → Vehicles → "Learn BMS"): a button at the bottom of the dashboard. Enter what the car shows — SoC, range, average consumption — and IDmate stores it with the CAN values of that moment (only when the BMS value is younger than 5 minutes; the passenger can do it while driving). From these points it learns how the car's display relates to the BMS (buffer, temperature), rebuilds VW's range (which stretch of consumption it follows) and shows an own range span from your trips at a similar temperature. Wrong entries can be deleted in the dialog.

## Trip log

![Trip log](screenshots/Trip%20Log.png)

- Trips are detected automatically from the telemetry (stops, telemetry gaps, a charge in between).
- Set purpose, destination, reason and notes per trip or for many at once.
- Geofences fill in the destination; **route rules** can set the purpose (e.g. home → office = business).
- **Merge** two trips or **split** one at a stop.
- **Visits** view: when you were away from home and how long on site.
- Export as CSV or as a monthly **logbook PDF** (business trips in detail, private trips summarised).
- A red asterisk marks trips filled in by hand that look implausible (speed, consumption, overlaps).

## Journeys

![Journeys](screenshots/Journeys.png)

- Group the trips of a holiday or tour; trips in the date range join by themselves.
- One map, all charges on the way, consumption and cost, GPX export.
- **Share live:** a link plus a four-digit code for guests; they see only the track and the car.

## Route planner

Plans a trip with its charging stops and sends it to the Mate app in the car. Needs an own map server (`VALHALLA_URL`).

- **Start, stops, destination:** type, pick from the chips, or press long on the map. Without a start the car's position counts.
- **Departure** now or later (weather of that time); **battery at departure:** the car's level of now or another; **battery on arrival:** the least level wanted.
- **Charging stations:** mark operators with a star as favourites. The list starts with the operators on the route just planned, then those you have charged at, then the Danish and the other ones. Tap a favourite to leave it out for this trip. *Favourites only* takes others just where it would not be enough otherwise.
- **More settings:** driving style or a speed of your own, avoid motorways, tolls, ferries or borders, charge up to, least level at a charger, minimum power and minimum time of a stop. All of it is kept per vehicle.
- **Result:** up to three routes (optimal, fastest, shortest or an alternative), each with its stops. They are shown only where they are different roads. An alternative is another way to the destination: one that only leaves the motorway for a way round through a town is left out. Tap one to choose it, on the card or on the map.
- **Dots on the map:** every charging station up to about 10 km from the route, favourites yellow, others grey. Tap one and choose *Charge here*: the trip is planned over it. Zoomed out, only those right by the route are shown.
- **Other charger** at a stop swaps it or leaves it out; the trip is planned again at once.
- **Send to Mate** hands over the chosen route. Mate takes it at the next start of its navigation.

## Charge tracker

![Charge log](screenshots/Charge%20Log.png)

**Wallbox charges** come from 15-minute meter readings (see [Home Assistant](home-assistant.md)). Readings are grouped into one session per plug-in; a new session starts after a pause if the car was driven in between (a recorded trip or a higher odometer value) or if the pause is longer than 12 hours. Several cars on one meter are fine.

**Split a charge** (charge page): if one charge still holds several plug-ins, IDmate lists its runs and suggests where to split. This also works for billed charges: the total kWh and cost stay the same, the parts are numbered 98a, 98b, … and the split can be undone.

**External charges** (DC, public AC):
- detected automatically from a SoC rise between two trips,
- or entered by hand,
- or read from a **receipt screenshot**: kWh, cost, start, end and operator are recognised (OCR) and pre-filled.

The operator comes from the charge location (geofence) first, then from the receipt.

**Print / billing:** a monthly statement for your employer. Set it up in the editor, choose there what goes into the PDF, and the method per calendar year:
- **Flat rate:** the price per kWh from Settings → Charges.
- **Actual cost:** enter the supplier's electricity bill of the month (gross cost and kWh of the household). The price is cost ÷ kWh, so the base fee is included pro rata. Attach a copy of the bill. Without a bill for the month, printing is blocked.

A table shows flat rate, actual cost and an estimate for every month of the year, and which method brings more so far. The page **Basis** explains the price with the calculation and all sources. **+ 15 minutes** adds every single reading as an annex, if someone asks for it. The statement is checked against the meter: if energy is missing or counted twice, printing is blocked until it is fixed. Mark a month as billed to freeze it.

**Tibber** (Settings → Interfaces, optional): with a token from developer.tibber.com, IDmate fetches the household's monthly consumption and cost and every hour's price once a day. It prefills the electricity bill in the print view and makes the comparison of both methods accurate. Tibber reports the cost without the monthly fees, so enter those once for a month of 30 days, including VAT (Tibber fee, grid base price, metering); IDmate works out the other months by their length, exactly if you also enter the amount for 31 days. The bill stays the proof for the employer. The token is stored encrypted and never shown again.

**Charges with readings** ([Exports](#exports)): every charge with its single 15-minute readings, the electricity bills and, with Tibber, every hour's price and household consumption, as CSV.

**Gaps** (Settings → Gaps): missing meter energy, with an editor to fill it in. Duplicate readings are removed under Settings → Charges.

## Analysis

![Analysis](screenshots/Analysis%20Overview.png)

Five tabs. Trips, vehicle and charging use the date range at the top.

| Tab | Shows |
|---|---|
| Trips | distance, time, consumption per month, business vs. private by purpose, world map and heatmap |
| Vehicle | battery (SoC, energy per trip, range, **state of health**: own measurement, median, trend, next to what the BMS reports), consumption vs. temperature and speed, **vehicle report** for the whole history as PDF |
| Charging | home vs. external, AC/DC, operators, cost |
| Power cost | [flat rate against real cost](#electricity-and-charging-cost), times of charging, grid mix (admins) |
| Compare | two vehicles under the same conditions |

### Vehicle report

A one-page certificate of the car:

- **Battery:** usable capacity and SoH with its spread, trend per year, battery swaps, BMS value for comparison, buffer watch.
- **Consumption:** battery side and grid side (with charging losses), last 12 months, per season, per month with outside temperature, consumption at 20 °C, recuperation.
- **Charging:** home/external, AC/DC, measured charging efficiency, usual SoC window, average price.
- **Mileage** and **data quality** with an "IDmate check" score (energy recorded, odometer complete, no findings).
- Footer with date, version and a check code.

### How the battery is measured

- **Capacity** = energy the car's counter saw going into the battery ÷ SoC gain, per charge. Without a counter: metered kWh × charging efficiency ÷ SoC gain.
- A **SoC profile** per car corrects that 1 % of SoC is not the same energy everywhere.
- **DC charges** are put on the AC level (cell losses at high current).
- One fit per battery: a swap never bends the line of the old one.
- **Buffer watch:** if the car opened its hidden buffer, the usable energy would stay the same, but the rest voltage at a displayed SoC would move. IDmate tracks it per month.

### Comparing two vehicles

Analysis → **Compare**. A plain average compares roads and seasons, not cars. So both consumption models answer for the **same trips**, and only for speeds and temperatures both cars have driven.

- The first sentence says who uses less and by how much; the range shows how sure the trips make that. It does not cover a wrongly learned battery capacity, which would shift a car's whole curve.
- The **cross-check** compares trips of equal speed and temperature without any model. If it disagrees, the page says so.
- Curves by speed and by outside temperature, as consumption or range. **Dashed** = this car hardly drove there, the value is extrapolated. Dots are single trips.
- **Are the models any good?** checks each model: number of trips, error per speed range, and the consumption worked out from the energy charged.

Trips older than a year need an outside temperature. IDmate fetches it once from the weather archive after the update; until then older trips are left out and the page says how many.

## Electricity and charging cost

Analysis → **Power cost** (for users who may see every vehicle). It answers: what if every charge were settled to the cent instead of by the flat rate?

- **Gain or loss** = flat rate − energy at the price of its quarter hour − share of the fixed fees. The fees of a month are spread over all kWh of the household; the car carries the share of the kWh it charged.
- The fixed fees come from Settings → Interfaces → Tibber. If the metering operator sends its own bill, enter the yearly amount there; it counts in this report only.
- **Try another flat rate** recalculates everything with another amount.
- **How green**: share of renewables and CO₂ of the country's grid in the hours of charging, from [Energy-Charts.info](https://www.energy-charts.info) (Fraunhofer ISE, CC BY 4.0). Not the mix of your own contract. Only the country and dates are sent; `GRID_MIX_COUNTRY` sets the country (default `de`), empty switches it off.
- Charging by weekday and hour, the price over the day, how much the choice of time saved, all months and all charges as tables.

It is a report, not a document for the statement.

## Exports

Administration → **Exports**: every download in one place. Choose vehicle, period and month at the top, then fetch files one by one or tick several and get **one ZIP**, for all vehicles if you like. Parts that could not be made are listed in the ZIP.

| Group | Files |
|---|---|
| Consumption model | model, training data, display and learning points, vehicle report; all vehicles as one ZIP with their comparison. No places, plates or device names in the model files |
| Trips | trip list (CSV), logbook (PDF), tracks and journeys (GPX) |
| Charging | charge list, charges with their readings (CSV), statement (PDF) |
| Technical | diagnostic package (admins), contains places and plates |

## Settings

![Settings](screenshots/Settings%20Overview.png)

| Tab | For |
|---|---|
| Logbook | trip values (purposes, destinations, reasons): rename, merge, delete |
| Geofencing | places and charge locations (radius or polygon), operators, icons, suggestions from frequent stops |
| Routes | rules that set the trip purpose |
| Vehicles | plate, device, capacity; **battery swaps**; charging efficiency (measured or fixed) |
| Users | accounts, admin role, which vehicles each user sees |
| Charges | flat rate, billed-until lock, rebuild sessions, remove duplicate readings |
| Gaps | missing meter energy: backfill and edit |
| Import | trips and charges from CSV, GPX tracks, TeslaMate |
| Telemetry | stick battery, data volume, mobile carrier coverage |
| Interfaces | Home Assistant: per vehicle, values from or to Home Assistant; TeslaMate; Tibber; read API |
| Database / Diagnostics | maintenance, health checks, log, ZIP export for troubleshooting |
| Settings | rescan trips, language, map style |

## Profile

![Profile](screenshots/Profile.png)

Avatar, language, theme, map style, password, **passkeys** (Face ID / Touch ID) and TOTP 2FA with recovery codes.
