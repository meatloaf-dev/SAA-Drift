"""Builds data/swarm_history.js -- the Swarm-A measurement archive over the South Atlantic
Anomaly, one step per month from the first data in December 2013 to the present.

    VIRES_TOKEN=... python3 scripts/build_swarm_history.py          # fill in whatever is missing
    VIRES_TOKEN=... python3 scripts/build_swarm_history.py --full   # rebuild every month

Two things come out of a single API call per month, so the build costs one request per step
rather than two:

  field   every measurement in the box, binned to a 2.5 deg grid and averaged. A month of
          PT10S sampling is ~34,000 points spread over ~330 ground tracks, which fills the
          grid well enough that the same cells are populated month after month -- that is what
          makes the steps comparable, and it is what the pass tracks on their own cannot do,
          because they sit at different longitudes each month.
  tracks  one representative day out of the same rows, thinned to a point a minute, split into
          passes. The real ground tracks, drawn over the field they measured.

ALTITUDE. Swarm-A has decayed from about 460 km to about 430 km across the mission, and F
grows as the satellite drops. Near the anomaly dF/dr is about -10 nT/km, so 30 km of decay
adds roughly 300 nT -- against a real weakening of order 1,500 nT over the same years, that is
a 20% error in the headline number, and in the opposite direction. So every measurement is
first corrected to a common reference radius on the dipole relation F ~ r^-3 before anything is
averaged. The mean radius actually measured is published per month alongside the field, so the
size of the correction stays auditable rather than buried.
"""
import datetime as dt
import json
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build_data as B                                   # noqa: E402  (needs VIRES_TOKEN first)

OUT = "data/swarm_history.js"
FIRST_MONTH = (2013, 12)        # Swarm launched 2013-11-22; the first full month of data
SAMPLING = "PT10S"
CELL_DEG = 2.5
REF_RADIUS_KM = 6831.0          # ~460 km above the ellipsoid, the altitude the field grids use
TRACK_STRIDE = 6                # PT10S rows -> a point a minute along the drawn tracks
GAP_S = 120                     # a break longer than this starts a new pass
MIN_PASS_PTS = 6
MIN_CELL_PTS = 4                # a cell clipped by one passing track is noise, not a measurement

LAT0, LAT1, LON0, LON1 = B.SAA_BOX
NLAT = int(round((LAT1 - LAT0) / CELL_DEG))
NLON = int(round((LON1 - LON0) / CELL_DEG))


def months_through(today):
    y, m = FIRST_MONTH
    out = []
    while (y, m) <= (today.year, today.month):
        out.append(f"{y:04d}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def month_bounds(ym):
    y, m = int(ym[:4]), int(ym[5:])
    start = dt.date(y, m, 1)
    end = dt.date(y + 1, 1, 1) if m == 12 else dt.date(y, m + 1, 1)
    return start.isoformat(), end.isoformat()


def fetch_month(ym):
    begin, end = month_bounds(ym)
    csv = B.wps_execute("vires:fetch_filtered_data", {
        "collection_ids": json.dumps({"MAGA_LR_1B": ["SW_OPER_MAGA_LR_1B"]}),
        "begin_time": begin + "T00:00:00Z", "end_time": end + "T00:00:00Z",
        "sampling_step": SAMPLING,
        "filters": (f"Latitude >= {LAT0} AND Latitude <= {LAT1} AND "
                    f"Longitude >= {LON0} AND Longitude <= {LON1}"),
        "variables": "Latitude,Longitude,Radius,F",
    }, "text/csv").decode()
    lines = csv.strip().splitlines()
    if len(lines) < 2:
        return []
    ci = {c.strip(): i for i, c in enumerate(lines[0].split(","))}
    rows = []
    for line in lines[1:]:
        if not line.strip():
            continue
        v = [x.strip() for x in line.split(",")]
        try:
            rec = (v[ci["Timestamp"]], float(v[ci["Latitude"]]),
                   float(v[ci["Longitude"]]), float(v[ci["Radius"]]), float(v[ci["F"]]))
        except (KeyError, IndexError, ValueError):
            continue
        # ESA writes gaps and flagged samples as NaN, which float() parses without complaint
        # and which then poisons any average it reaches
        if not all(math.isfinite(x) for x in rec[1:]):
            continue
        rows.append(rec)
    rows.sort(key=lambda r: r[0])
    dropped = len(lines) - 1 - len(rows)
    if dropped:
        print(f"  {ym}  dropped {dropped} non-finite rows")
    return rows


def to_reference_altitude(f_nt, radius_m):
    """A measurement taken at radius r, expressed at REF_RADIUS_KM. F ~ r^-3 is the dipole
    relation; over the few tens of km involved the higher-degree terms change this by far less
    than the correction itself, and leaving it out is the larger error by an order of magnitude."""
    return f_nt * (radius_m / 1000.0 / REF_RADIUS_KM) ** 3


def bin_month(rows):
    """Grid of mean corrected F, plus the mean radius behind it and the lowest single reading."""
    n = NLAT * NLON
    f_sum, r_sum, count = [0.0] * n, [0.0] * n, [0] * n
    low = None
    for ts, lat_gc, lon, radius, f in rows:
        lat_gd, _ = B.geoc2geod(lat_gc, radius)
        li = int((lat_gd - LAT0) / CELL_DEG)
        oi = int((lon - LON0) / CELL_DEG)
        if not (0 <= li < NLAT and 0 <= oi < NLON):
            continue                                    # the filter is on geocentric latitude,
        k = li * NLON + oi                              # so a point can land just outside once
        fc = to_reference_altitude(f, radius)           # converted
        f_sum[k] += fc
        r_sum[k] += radius / 1000.0
        count[k] += 1
        if low is None or fc < low[0]:
            low = (fc, lat_gd, lon)
    field = [round(f_sum[i] / count[i]) if count[i] >= MIN_CELL_PTS else None for i in range(n)]
    filled = sum(1 for v in field if v is not None)
    radii = [r_sum[i] / count[i] for i in range(n) if count[i] >= MIN_CELL_PTS]
    return {
        "field": field,
        "filled": filled,
        "mean_radius_km": round(sum(radii) / len(radii), 1) if radii else None,
        "min": [round(low[0]), round(low[1], 2), round(low[2], 2)] if low else None,
    }


def tracks_for_day(rows):
    """One representative day of ground tracks: the mid-month day with a full set of passes,
    thinned to a point a minute. Picked near the middle of the month so it is not a partial
    first or last day, and so the drawn date sits close to the step the scrubber shows."""
    by_day = {}
    for r in rows:
        by_day.setdefault(r[0][:10], []).append(r)
    if not by_day:
        return None, []
    full = [d for d, rs in by_day.items() if len(rs) >= 0.6 * max(len(x) for x in by_day.values())]
    days = sorted(full or by_day)
    day = days[len(days) // 2]
    passes, cur, prev = [], [], None
    for i, (ts, lat_gc, lon, radius, f) in enumerate(by_day[day]):
        if i % TRACK_STRIDE:
            continue
        t = dt.datetime.strptime(ts[:19], "%Y-%m-%dT%H:%M:%S")
        if prev is not None and (t - prev).total_seconds() > GAP_S:
            passes.append(cur)
            cur = []
        lat_gd, _ = B.geoc2geod(lat_gc, radius)
        cur.append([round(lat_gd, 2), round(lon, 2), round(to_reference_altitude(f, radius))])
        prev = t
    if cur:
        passes.append(cur)
    return day, [p for p in passes if len(p) >= MIN_PASS_PTS]


def fill_time_gaps(steps):
    """Close the cells a month happens to have missed, from the same cell either side in time.

    Most months fill the whole grid, but in about one month in fourteen the ground tracks
    cluster in longitude and leave part of the box untouched -- 2016-02 and 2022-01 miss over a
    quarter of it. Those are real holes in the sampling, but holes that blink in and out across
    a 157-step animation read as the field doing something, which is the one thing this tab must
    not imply. So a missing cell is interpolated between the nearest month before and the nearest
    month after that did measure it; with the field moving about 2.5 nT a month at a given cell
    and the gaps running one or two months, that is an error of a few nT on a value near 18,500.
    Where only one side exists (a gap at either end of the archive) the nearest value carries.
    How many cells this touched is recorded per month and shown on the page."""
    n = len(steps)
    ncell = len(steps[0]["field"])
    for s in steps:
        s["gaps"] = 0
    for k in range(ncell):
        known = [i for i in range(n) if steps[i]["field"][k] is not None]
        if not known or len(known) == n:
            continue
        for i in range(n):
            if steps[i]["field"][k] is not None:
                continue
            before = [j for j in known if j < i]
            after = [j for j in known if j > i]
            if before and after:
                a, b = before[-1], after[0]
                fa, fb = steps[a]["field"][k], steps[b]["field"][k]
                steps[i]["field"][k] = round(fa + (fb - fa) * (i - a) / (b - a))
            else:
                steps[i]["field"][k] = steps[(before or after)[-1 if before else 0]]["field"][k]
            steps[i]["gaps"] += 1
    return steps


def main():
    full = "--full" in sys.argv
    today = dt.date.today()
    want = months_through(today)

    have = {}
    if not full:
        prev = B.read_js(OUT)
        if prev and prev.get("cell_deg") == CELL_DEG and prev.get("ref_radius_km") == REF_RADIUS_KM:
            have = {m: i for i, m in enumerate(prev["months"])}
            # the newest stored month was probably built before that month finished, and the
            # one before it can still gain late-arriving products, so both are always redone
            for m in prev["months"][-2:]:
                have.pop(m, None)
            print(f"{len(have)} months already built; fetching {len(want) - len(have)}")
        else:
            prev = None
            print("no reusable file (or the grid changed) -> full rebuild")
    else:
        prev = None

    steps = []
    for ym in want:
        if prev and ym in have:
            i = have[ym]
            reused = {k: prev[k][i] for k in ("months", "field", "tracks", "track_day",
                                              "mean_radius_km", "minimum")}
            reused["gaps"] = (prev.get("gaps") or [0] * len(prev["months"]))[i]
            steps.append(reused)
            continue
        rows = fetch_month(ym)
        if not rows:
            print(f"  {ym}  no data")
            continue
        binned = bin_month(rows)
        day, passes = tracks_for_day(rows)
        steps.append({"months": ym, "field": binned["field"], "tracks": passes, "track_day": day,
                      "mean_radius_km": binned["mean_radius_km"], "minimum": binned["min"]})
        print(f"  {ym}  {len(rows):6d} pts  {binned['filled']:4d}/{NLAT*NLON} cells  "
              f"r={binned['mean_radius_km']} km  min {binned['min'][0]} nT  "
              f"{len(passes)} passes on {day}")

    if not steps:
        sys.exit("no months built")
    fill_time_gaps(steps)
    patched = [(s["months"], s["gaps"]) for s in steps if s["gaps"]]
    if patched:
        print(f"filled sampling gaps in {len(patched)} of {len(steps)} months "
              f"(worst {max(g for _, g in patched)}/{NLAT*NLON} cells): "
              + ", ".join(f"{m} {g}" for m, g in patched[:6]) + (" ..." if len(patched) > 6 else ""))
    doc = {
        "satellite": "Swarm-A",
        "product": "SW_OPER_MAGA_LR_1B",
        "sampling": SAMPLING,
        "frame": "geodetic WGS84",
        "box": {"lat": [LAT0, LAT1], "lon": [LON0, LON1]},
        "cell_deg": CELL_DEG,
        "nlat": NLAT, "nlon": NLON,
        "ref_radius_km": REF_RADIUS_KM,
        "note": ("Measured field, not a model. Every reading is corrected to a common radius of "
                 f"{REF_RADIUS_KM} km on the dipole relation F ~ r^-3 before averaging, because "
                 "Swarm-A's orbit has decayed about 30 km across the mission and the resulting "
                 "rise in F is around a fifth of the real change, in the opposite direction. The "
                 "mean radius each month was actually flown at is published alongside."),
        "generated": dt.datetime.utcnow().replace(microsecond=0).isoformat() + "Z",
        "months": [s["months"] for s in steps],
        "field": [s["field"] for s in steps],
        "tracks": [s["tracks"] for s in steps],
        "track_day": [s["track_day"] for s in steps],
        "mean_radius_km": [s["mean_radius_km"] for s in steps],
        "minimum": [s["minimum"] for s in steps],
        "gaps": [s["gaps"] for s in steps],
    }
    B.write_js(OUT, "SWARM_HISTORY", doc)
    lows = [m[0] for m in doc["minimum"] if m]
    print(f"{len(steps)} months, {doc['months'][0]}..{doc['months'][-1]}; "
          f"measured minimum {lows[0]} -> {lows[-1]} nT ({lows[-1]-lows[0]:+d} nT), "
          f"mean radius {doc['mean_radius_km'][0]} -> {doc['mean_radius_km'][-1]} km")


if __name__ == "__main__":
    main()
