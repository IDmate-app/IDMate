"""The numbers behind the statistics of the charging statement: kWh, km,
consumption and cost per 100 km by month, at home and with charging on the road.
No Flask in here; blueprints/charge_statement.py shows them."""

from datetime import datetime
from statistics import median

import config
import ladekosten
import stick_cfg
from ladekosten import IS_HOME_SQL

# The odometer stamped on a charge came from CAN; the car's dashboard (and
# the charge card provider's statement) reads about 5 km more. So the
# external-charges table of the print — the one that gets reconciled against
# the provider's statement — shows the stamp plus this offset (config).
# Since stick firmware 1.6.10 the stick adds it itself; charges after that
# switch (stick_cfg.corrected_since) are printed as stored.
EXT_PRINT_ODO_OFFSET_KM = config.ODO_OFFSET_KM


# Charges that tell what a percent point costs, and how far a single charge may be off.
KWH_POINT_LIFT, KWH_POINT_NEAR, KWH_POINT_BAND = 20, 15, (0.75, 1.33)
# Less than this means charging nobody recorded, more means energy of another car.
MIN_KWH_100, MAX_KWH_100 = 8, 45


def kwh_per_point(sessions):
    """Per session the car's usual kWh at the meter per percent point of charge:
    the median of the 15 nearest charges at home that lift at least 20 points.
    None for a car with fewer than three of them."""
    known = [(i, s['total_kwh'] / (s['soc_end'] - s['soc_start'])) for i, s in enumerate(sessions)
             if s['is_home_charge'] and s['total_kwh'] and s['soc_start'] is not None
             and s['soc_end'] is not None and s['soc_end'] - s['soc_start'] >= KWH_POINT_LIFT]
    if len(known) < 3:
        return [None] * len(sessions)
    return [median(v for _, v in sorted(known, key=lambda k: abs(k[0] - i))[:KWH_POINT_NEAR])
            for i in range(len(sessions))]


def home_segment(prev, cur, d, usual):
    """Energy between two charges at home d km apart, in kWh at the meter:
    (driven, stored).

    driven: what the km since the previous charge took; None when the car came
    back fuller than it left (charged elsewhere, not recorded). stored: what the
    battery holds now beyond its level after the previous charge.

    The battery says how much was driven: the points lost since the previous
    charge, at the kWh this charge took per point. A charge far off the car's
    usual value per point is no measure; then the usual value counts:
    - too much energy: several charges in one record. The surplus was driven in
      between and counts, unless the km cannot account for it (another car on
      the same meter).
    - too little energy: part of the charge is missing in the record. The
      battery knows better than the meter.
    Without the state of charge the metered energy has to do."""
    kwh = cur['total_kwh'] or 0
    left, back, full = prev['soc_end'], cur['soc_start'], cur['soc_end']
    if left is None or back is None:
        return kwh, 0.0
    lift = full - back if full is not None else None
    point, odd = usual, False
    if lift is not None and lift >= 5:
        odd = usual and not KWH_POINT_BAND[0] <= kwh / lift / usual <= KWH_POINT_BAND[1]
        point = usual if odd else kwh / lift
    elif lift is not None and usual:  # too short to measure a point, but not to miss 5 of them
        odd = abs(kwh - lift * usual) > 5 * usual
    if not point:
        return kwh, 0.0
    put_in = lift * point if odd else kwh
    driven = max(left - back, 0) * point
    stored = put_in - driven
    if left - back < -2:
        return None, stored
    if kwh > put_in and (driven + kwh - put_in) / d * 100 <= MAX_KWH_100:
        driven += kwh - put_in
    return driven, stored


def interval_walk(sessions_ordered):
    """The reference interval walk behind the print's monthly charts.

    Walk all sessions in odometer order; a segment runs from one charge to the
    next. HOME charts count only home→home segments, with the energy that was
    DRIVEN since the previous charge (home_segment), never the whole refill: a
    fill-up before a road trip or after a short hop would inflate the month
    (seen 08/2026: 28.1 shown vs ~19 real, 10/2026: 25.9 vs 20.6). No battery
    capacity involved; charging losses stay in proportionally. Segments below
    8 kWh/100km are skipped — that signature means UNTRACKED external charging
    in between.

    The "incl. external" walk counts the SAME home segments plus every
    ext-touching segment (odometer stamps bring the trip km into the
    denominator, receipts into the numerator) — and it must CONSERVE ENERGY
    AND MONEY: what a home charge stored beyond the driven share powers the
    trip km right after, so it is carried along and released into the next
    ext-touching segment. Without that carry the incl. value dropped ~36 EUR
    of real spend in 08/2026 and ended BELOW the home value despite 70 ct/kWh
    external energy. A month without external charges never releases the
    carry and therefore yields EXACTLY the home numbers; a trip month lands on
    "all money / all km". Ext-touching segments book into the month of the EXT
    side, never into a home month, and skip the 8-kWh floor (a partial DC
    charge legitimately covers more km than its kWh suggest).

    Returns (cons_by_month, incl_by_month):
      cons_by_month: ym -> {'kwh':, 'dist':, 'cost':}   home→home only
      incl_by_month: ym -> {'kwh':, 'dist':, 'cost':}   + ext segments
    """
    cons_by_month, incl_by_month = {}, {}

    def book(months, ym, kwh, dist, cost):
        m = months.setdefault(ym, {'kwh': 0, 'dist': 0, 'cost': 0})
        m['kwh'] += kwh
        m['dist'] += dist
        m['cost'] += cost

    sessions = list(sessions_ordered)
    usual = kwh_per_point(sessions)
    carry = carry_kwh = 0.0  # EUR and kWh in the battery: paid at home, not driven yet
    price = None  # EUR/kWh of the last charge at home, for one that took nothing
    for i, s in enumerate(sessions):
        kwh, cost = s['total_kwh'] or 0, s['session_cost'] or 0
        if s['is_home_charge'] and kwh > 0:
            price = cost / kwh
        if not i:
            continue
        prev = sessions[i - 1]
        d = s['odometer'] - prev['odometer']
        if s['is_home_charge'] and prev['is_home_charge']:
            if d <= 0:
                continue
            driven, stored = home_segment(prev, s, d, usual[i])
            if driven and driven / d * 100 >= MIN_KWH_100:
                for months in (cons_by_month, incl_by_month):
                    book(months, s['ym'], driven, d, driven * (price or 0))
            carry_kwh += stored
            carry += stored * (price or 0)
        elif d > 0 or (d == 0 and not s['is_home_charge']):
            # d == 0: restarted external charge at the same stop, no new km,
            # but the receipt still belongs into the €/100km pot.
            book(incl_by_month, prev['ym'] if s['is_home_charge'] else s['ym'], kwh + carry_kwh, d, cost + carry)
            carry = carry_kwh = 0.0
    return cons_by_month, incl_by_month


def collect(db, vehicle, device, year_str, month, pauschale_kwh, price_kwh, billed_total):
    """Up to twelve months that end with the month of the statement.

    vehicle: its row. device: the one its trips are stored under. pauschale_kwh:
    flat rate for charges without a stored amount. price_kwh, billed_total: what
    the statement of the month bills."""
    plate = vehicle["plate"]
    end_ym = f"{year_str}-{month.zfill(2)}"

    # Find earliest month with data (trips or charges)
    first_trip = db.execute(
        "SELECT strftime('%Y-%m', start_time) AS ym FROM trips "
        "WHERE device = ? AND odo_end IS NOT NULL ORDER BY start_time LIMIT 1",
        (device,)
    ).fetchone()
    first_charge = db.execute(
        "SELECT strftime('%Y-%m', start_time) AS ym FROM charge_sessions "
        "WHERE vehicle_plate = ? AND " + IS_HOME_SQL + " ORDER BY start_time LIMIT 1",
        (plate,)
    ).fetchone()
    earliest_yms = [r['ym'] for r in [first_trip, first_charge] if r and r['ym']]
    # At most 12 months back
    end_val = int(year_str) * 12 + int(month)
    start_12 = end_val - 11
    start_12_ym = f"{(start_12 - 1) // 12}-{(start_12 - 1) % 12 + 1:02d}"
    first_ym = min(earliest_yms) if earliest_yms else start_12_ym
    if first_ym < start_12_ym:
        first_ym = start_12_ym

    # Build month list from first_ym to end_ym
    stats_months = []
    fy, fmo = int(first_ym[:4]), int(first_ym[5:7])
    ey, em = int(end_ym[:4]), int(end_ym[5:7])
    cy, cm = fy, fmo
    while cy * 12 + cm <= ey * 12 + em:
        stats_months.append((cy, cm))
        cm += 1
        if cm > 12:
            cm = 1
            cy += 1

    # Monthly odometer high-water mark from BOTH sources: the trips' odo_end
    # AND the odometer stamped on every charge. Trip tracking has gaps (the
    # telemetry stick is offline on long trips), the odometer does not — so
    # every distance below is derived from the odometer, never from
    # SUM(trips.distance_km), which silently undercounts a travel month.
    odo_rows = db.execute(
        "SELECT ym, MAX(o) AS max_odo FROM ("
        "  SELECT strftime('%Y-%m', start_time) AS ym, odo_end AS o FROM trips "
        "   WHERE device = ? AND odo_end IS NOT NULL "
        "  UNION ALL "
        "  SELECT strftime('%Y-%m', start_time) AS ym, odometer AS o FROM charge_sessions "
        "   WHERE vehicle_plate = ? AND odometer IS NOT NULL "
        ") GROUP BY ym ORDER BY ym",
        (device, plate)
    ).fetchall()
    odo_by_month = {r['ym']: r['max_odo'] for r in odo_rows}

    # Driven km per month = odometer high-water delta vs the previous month
    # that has a reading. Months before the first reading stay unknown.
    driven_by_month = {}
    _prev_odo = None
    # Closed statements retain the original high-water rule. In open
    # months restart the baseline after a falling reading, so one bad
    # reading cannot hide the distance between two later valid readings.
    import charge_guard
    boundary = charge_guard.floor(db)
    for _ym in sorted(odo_by_month):
        _cur_odo = odo_by_month[_ym]
        if _prev_odo is not None and _cur_odo > _prev_odo:
            driven_by_month[_ym] = _cur_odo - _prev_odo
        if _prev_odo is None or _cur_odo > _prev_odo or not boundary or _ym >= boundary[:7]:
            _prev_odo = _cur_odo

    # Charge energy from charge_sessions (meter-based, non-external)
    charge_rows = db.execute(
        "SELECT strftime('%Y-%m', start_time) AS ym, "
        "SUM(meter_end - meter_start) AS meter_kwh, "
        "SUM(total_kwh) AS sum_kwh, "
        "SUM(CASE WHEN cost_pauschale IS NOT NULL THEN cost_pauschale "
        "    ELSE COALESCE(total_kwh, 0) * ? END) AS sum_cost "
        "FROM charge_sessions WHERE vehicle_plate = ? AND " + IS_HOME_SQL + " "
        "GROUP BY ym ORDER BY ym",
        (pauschale_kwh, plate)
    ).fetchall()
    charge_by_month = {}
    # Months billed at actual cost show that cost here too, so the
    # statistics never contradict the statement.
    actual_bills = ladekosten.actual_bills(db)
    for r in charge_rows:
        bill = actual_bills.get(r["ym"])
        m_cost = (float(ladekosten.cost(r["sum_kwh"], bill["amount"], bill["kwh"]))
                  if bill else r["sum_cost"] or 0)
        charge_by_month[r['ym']] = {'kwh': r['sum_kwh'] or 0, 'cost': m_cost}

    # Consumption per 100km via the reference interval walk (see
    # interval_walk: home→home segments, the energy really driven,
    # 8-kWh floor against untracked external charging).
    all_sessions_ordered = db.execute(
        "SELECT strftime('%Y-%m', start_time) AS ym, odometer, " + IS_HOME_SQL + " AS is_home_charge, "
        "total_kwh, soc_start, soc_end, "
        "CASE WHEN " + IS_HOME_SQL + " THEN "
        "  CASE WHEN cost_pauschale IS NOT NULL THEN cost_pauschale "
        "       ELSE COALESCE(total_kwh, 0) * ? END "
        "ELSE COALESCE(cost_total, 0) END AS session_cost "
        "FROM charge_sessions "
        "WHERE vehicle_plate = ? AND odometer IS NOT NULL "
        "ORDER BY datetime(start_time)",
        (pauschale_kwh, plate)
    ).fetchall()
    all_sessions_ordered = [
        {**dict(r), 'session_cost': (r['total_kwh'] or 0) * actual_bills[r['ym']]['price']}
        if r['is_home_charge'] and r['ym'] in actual_bills else r
        for r in all_sessions_ordered]
    cons_by_month, incl_by_month = interval_walk(all_sessions_ordered)

    # External-charge sums per month — for the ext-stats section below.
    ext_rows = db.execute(
        "SELECT strftime('%Y-%m', start_time) AS ym, "
        "SUM(total_kwh) AS kwh, SUM(cost_total) AS cost, COUNT(*) AS n "
        "FROM charge_sessions WHERE vehicle_plate = ? AND NOT " + IS_HOME_SQL + " "
        "GROUP BY ym ORDER BY ym",
        (plate,)
    ).fetchall()
    ext_by_month = {r['ym']: {'kwh': r['kwh'] or 0, 'cost': r['cost'] or 0, 'n': r['n']}
                    for r in ext_rows}

    monthly = []
    for sy, sm in stats_months:
        ym_key = f"{sy}-{sm:02d}"
        label = f"{sm:02d}/{sy}"
        m_kwh = charge_by_month.get(ym_key, {}).get('kwh', 0)
        m_cost = charge_by_month.get(ym_key, {}).get('cost', 0)
        m_odo = odo_by_month.get(ym_key)
        cm = cons_by_month.get(ym_key, {})
        cm_dist = cm.get('dist', 0)
        cm_kwh = cm.get('kwh', 0)
        cm_cost = cm.get('cost', 0)
        cons_100 = (cm_kwh / cm_dist * 100) if cm_dist > 0 and cm_kwh > 0 else None
        cost_100 = (cm_cost / cm_dist * 100) if cm_dist > 0 and cm_cost > 0 else None
        # No home charge in the month yet → no energy VALUE (the chart
        # draws an X); a literal 0 would claim a measured zero.
        monthly.append({
            'label': label,
            'kwh': round(m_kwh, 2) if ym_key in charge_by_month else None,
            'dist': round(cm_dist, 1),
            'cost': round(m_cost, 2), 'odo': round(m_odo) if m_odo else None,
            'cons_100': round(cons_100, 2) if cons_100 is not None else None,
            'cost_100': round(cost_100, 2) if cost_100 is not None else None,
            'driven': round(driven_by_month.get(ym_key, 0)),
            'kwh_ext': round(ext_by_month.get(ym_key, {}).get('kwh', 0), 2),
        })

    # Current month values for tiles
    cur_ym = f"{year_str}-{month.zfill(2)}"
    cur_month = charge_by_month.get(cur_ym, {})

    # ── External-charge stats (table for current month) ──
    # €/100 km incl. external charges comes from the SAME interval walk as
    # the home chart (incl_by_month), just extended by every segment that
    # touches a tracked external charge. Invariant: a month without
    # external charges shows EXACTLY the home €/100km bar — the home model
    # is the reference, the ext chart adapts to it, never the reverse.
    # The externally driven km enter via the odometer stamps on the
    # external sessions, so a travel month keeps a sane value. Two earlier
    # attempts failed differently: home-interval km with FULL ext cost on
    # top (~61 EUR/100km), and SUM(trips.distance_km), which undercounts
    # when the telemetry has gaps (462 trip-km vs 2430 real km).
    monthly_with_ext = []
    for sy, sm in stats_months:
        ym_key = f"{sy}-{sm:02d}"
        label = f"{sm:02d}/{sy}"
        im = incl_by_month.get(ym_key, {})
        im_dist = im.get('dist', 0)
        im_cost = im.get('cost', 0)
        im_kwh = im.get('kwh', 0)
        cost_100_ext = (im_cost / im_dist * 100) if im_dist > 0 and im_cost > 0 else None
        cons_100_ext = (im_kwh / im_dist * 100) if im_dist > 0 and im_kwh > 0 else None
        monthly_with_ext.append({
            'label': label,
            'cost_100_ext': round(cost_100_ext, 2) if cost_100_ext is not None else None,
            'cons_100_ext': round(cons_100_ext, 2) if cons_100_ext is not None else None,
        })

    # Resolve operator (canonical name + icon) per external session.
    # The display name comes ONLY from the operators table — session.operator
    # is used as a lookup key but is otherwise too sparse to display directly.
    # Chain: 1) session.operator → operators by name (case-insensitive)
    #        2) session.location_name → charge_locations → operator (joined)
    op_resolve_map = {}  # name_lower → {'name': canonical, 'icon_url': ...}
    for r in db.execute("SELECT name, icon_filename FROM operators").fetchall():
        icon_url = f"/media/operator-icons/{r['icon_filename']}" if r['icon_filename'] else None
        op_resolve_map[r['name'].lower()] = {'name': r['name'], 'icon_url': icon_url}

    loc_resolve_map = {}  # location_name → {'name': operator-canonical-or-None, 'icon_url': ...}
    for cl in db.execute(
        "SELECT cl.name, cl.icon_filename, op.name AS op_name, "
        "op.icon_filename AS op_icon "
        "FROM charge_locations cl "
        "LEFT JOIN operators op ON cl.operator_id = op.id"
    ).fetchall():
        if cl['icon_filename']:
            icon_url = f"/media/charge-icons/{cl['icon_filename']}"
        elif cl['op_icon']:
            icon_url = f"/media/operator-icons/{cl['op_icon']}"
        else:
            icon_url = None
        loc_resolve_map[cl['name']] = {'name': cl['op_name'], 'icon_url': icon_url}

    ext_sessions_rows = db.execute(
        "SELECT id, start_time, location_name, operator, total_kwh, cost_total, odometer "
        "FROM charge_sessions "
        "WHERE vehicle_plate = ? AND NOT " + IS_HOME_SQL + " "
        "AND strftime('%Y-%m', start_time) = ? "
        "ORDER BY datetime(start_time)",
        (plate, cur_ym)
    ).fetchall()
    # Since stick 1.6.10 the stored km are already dashboard km: only
    # charges before that switch get the offset on the print.
    odo_cut = stick_cfg.corrected_since(db, vehicle["device"])
    ext_sessions_fmt = []
    for s in ext_sessions_rows:
        d = dict(s)
        try:
            dt = datetime.fromisoformat(s['start_time'])
            d['date_fmt'] = dt.strftime("%d.%m.%Y")
            d['time_fmt'] = dt.strftime("%H:%M")
        except Exception:
            d['date_fmt'] = (s['start_time'] or '')[:10]
            d['time_fmt'] = ''

        icon_url = None
        operator_display = None
        if s['operator']:
            m = op_resolve_map.get(s['operator'].lower())
            if m:
                icon_url = m.get('icon_url')
                operator_display = m.get('name')
        if (icon_url is None and operator_display is None) and s['location_name']:
            m = loc_resolve_map.get(s['location_name'])
            if m:
                icon_url = m.get('icon_url')
                operator_display = m.get('name')

        d['icon_url'] = icon_url
        d['operator_display'] = operator_display
        off = EXT_PRINT_ODO_OFFSET_KM if (odo_cut is None or (s['start_time'] or '') < odo_cut) else 0
        d['odometer_print'] = (s['odometer'] + off if s['odometer'] is not None else None)
        ext_sessions_fmt.append(d)

    cur_ext = ext_by_month.get(cur_ym, {})

    # Driven distance for the current-month tile — odometer-based, like the
    # chart denominator. SUM(trips.distance_km) is NOT usable here: it drops
    # every kilometre the telemetry missed.
    month_total_dist = driven_by_month.get(cur_ym, 0)

    # Tariff comparison: home price vs. external avg in current month
    home_ct = price_kwh * 100
    ext_kwh_cur = cur_ext.get('kwh', 0) or 0
    ext_cost_cur = cur_ext.get('cost', 0) or 0
    ext_ct = (ext_cost_cur / ext_kwh_cur * 100) if ext_kwh_cur > 0 else None
    home_kwh_cur = cur_month.get('kwh', 0) or 0
    diff_eur = (home_kwh_cur * (ext_ct - home_ct) / 100) if (ext_ct is not None and home_kwh_cur > 0) else None

    return {
        'monthly': monthly,
        # Months without a value for driving on electricity from home ("X" in the document)
        'gaps': [m['label'] for m in monthly if m['cons_100'] is None],
        'month_kwh': round(cur_month.get('kwh', 0), 2),
        # Tile = REAL km driven this month (odometer high-water delta,
        # matches the chart denominators) — NOT the charge-interval sum,
        # which leaks the previous month's km.
        'month_dist': round(month_total_dist, 1),
        'month_cost': round(billed_total, 2),
        'monthly_with_ext': monthly_with_ext,
        'ext_sessions': ext_sessions_fmt,
        'month_ext_kwh': round(cur_ext.get('kwh', 0), 2),
        'month_ext_cost': round(cur_ext.get('cost', 0), 2),
        'month_ext_count': cur_ext.get('n', 0),
        'month_total_dist': round(month_total_dist, 0),
        'home_ct': home_ct,
        'ext_ct': ext_ct,
        'home_kwh_cur': home_kwh_cur,
        'diff_eur': diff_eur,
    }

