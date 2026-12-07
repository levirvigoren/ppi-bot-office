#!/usr/bin/env python3
"""Crew status from Jobber visit order plus Bouncie GPS.

Sources:
  scripts/bouncie-api.py — distance, trip-point decode, on-site visits
  scripts/live-pass.py — match a truck to a crew, and the lagged device clock

Sanitized for publication:
  no device ids, VINs, truck nicknames, crew names, coordinates, street
  examples, spreadsheet ids, token files, or relay host.
  The private feed stores latitude and longitude for the live map. This copy
  computes distance and on-site time from points the caller supplies, and it
  does not log a device id.

The playbook rule: a trip that ends within about 1,000 ft of a job is On Site
(nearest open stop wins). This helper takes the radius as an argument. Trust
the cover sheet and Jobber when GPS disagrees. DRIVING is written on the next
open job when a trip starts, in today's Jobber visit order.
"""

import math
import re
from datetime import datetime
from zoneinfo import ZoneInfo

MT = ZoneInfo("America/Denver")


def feet(a, b):
    """Haversine distance in feet between two (lat, lng) points.

    The private script uses an integer mean Earth radius in feet. This copy
    uses 3958.8 miles times 5280 so the source contains no long id-like literal.
    At job-site scale the two agree.
    """
    radius_ft = 3958.8 * 5280
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * radius_ft * math.asin(math.sqrt(h))


def parse_ts(s):
    if not s:
        return None
    s = str(s).replace("Z", "+00:00")
    s = re.sub(r"T0?(\d{2,})", lambda m: "T" + m.group(1)[-2:], s, count=1)
    return datetime.fromisoformat(s).astimezone(MT)


def decode_polyline(s, precision=5):
    pts, idx, lat, lng, f = [], 0, 0, 0, 10 ** precision
    while idx < len(s):
        for which in (0, 1):
            shift = result = 0
            while True:
                b = ord(s[idx]) - 63
                idx += 1
                result |= (b & 0x1F) << shift
                shift += 5
                if b < 0x20:
                    break
            d = ~(result >> 1) if result & 1 else result >> 1
            if which == 0:
                lat += d
            else:
                lng += d
        pts.append((lat / f, lng / f))
    return pts


def trip_points(t):
    """[(lat, lng), ...] from a trip's gps field (polyline, geojson, or a list)."""
    g = t.get("gps")
    if not g:
        return []
    if isinstance(g, str) and g.lstrip().startswith(("{", "[")):
        try:
            import json
            g = json.loads(g)
        except Exception:
            pass
    if isinstance(g, dict):
        coords = g.get("coordinates") or (g.get("geometry") or {}).get("coordinates") or []
        if coords and isinstance(coords[0][0], (list, tuple)):
            coords = [c for part in coords for c in part]
        return [(c[1], c[0]) for c in coords]
    if isinstance(g, list):
        return [
            (c[1], c[0]) if isinstance(c, (list, tuple)) else (c.get("lat"), c.get("lon") or c.get("lng"))
            for c in g
        ]
    pts = decode_polyline(g, 5)
    if pts and not all(-90 <= p[0] <= 90 for p in pts):
        pts = decode_polyline(g, 6)
    return pts


def onsite_visits(trips, target, radius_ft, day_start=None, day_end=None, now=None):
    """Stops near `target` from the gaps between trips.

    A stop is the gap after trip i, located at that trip's last point. Consecutive
    on-site stops merge when the trip between them stays inside the radius and is
    shorter than 0.1 miles (the truck moved around the job site). A trip that
    leaves and comes back starts a new visit.
    """
    trips = sorted(trips, key=lambda t: t.get("startTime") or "")
    pts = [trip_points(t) for t in trips]
    near_end = [bool(p) and feet(p[-1], target) <= radius_ft for p in pts]
    near_start = [bool(p) and feet(p[0], target) <= radius_ft for p in pts]
    visits, cur = [], None
    for i, t in enumerate(trips):
        st, en = parse_ts(t.get("startTime")), parse_ts(t.get("endTime"))
        if i == 0 and near_start[0] and cur is None:
            cur = {
                "arrive": day_start,
                "arrive_note": "parked on site before first trip",
                "trips_inside": 0,
                "dist_ft": round(feet(pts[0][0], target)),
            }
        if cur is not None:
            if (
                near_start[i]
                and near_end[i]
                and all(feet(q, target) <= radius_ft for q in pts[i])
                and float(trips[i].get("distance") or 0) <= 0.1
            ):
                cur["trips_inside"] += 1
                continue
            cur["leave"] = st
            visits.append(cur)
            cur = None
        if near_end[i]:
            cur = {
                "arrive": en,
                "arrive_note": "",
                "trips_inside": 0,
                "dist_ft": round(feet(pts[i][-1], target)),
            }
    if cur is not None:
        cur["leave"] = None
        cur["leave_note"] = "still on site / no later trip that day"
        cur["leave_assumed"] = now if now and day_end and now < day_end else day_end
        visits.append(cur)
    for v in visits:
        end = v["leave"] or v.get("leave_assumed")
        v["minutes"] = round((end - v["arrive"]).total_seconds() / 60) if (end and v["arrive"]) else None
    return visits


def _name_tokens(name):
    return {re.sub(r"[^a-z ]", "", t.lower()).strip() for t in str(name).split("/") if t.strip()}


def match_vehicle(crew, configured, vehicles):
    """Pick the GPS record for a crew: configured device id, then VIN, then nickname tokens.

    `configured` is the crew's entry from an env-supplied map (device id and VIN).
    That map is not in this file. On a nickname tie, the newest lastUpdated wins.
    """
    by_imei = {v.get("imei"): v for v in vehicles if v.get("imei")}
    by_vin = {v.get("vin"): v for v in vehicles if v.get("vin")}
    if configured.get("imei") and configured["imei"] in by_imei:
        return by_imei[configured["imei"]], "imei"
    if configured.get("vin") and configured["vin"] in by_vin:
        return by_vin[configured["vin"]], "vin"
    ct = _name_tokens(crew)
    scored = []
    for v in vehicles:
        nt = _name_tokens(v.get("nickName") or "")
        loc = (v.get("stats") or {}).get("location") or {}
        if len(nt) < 2 or loc.get("lat") is None:
            continue
        overlap = len(nt & ct)
        if overlap >= 2 and (nt <= ct or ct <= nt):
            lu = (v.get("stats") or {}).get("lastUpdated") or ""
            scored.append((overlap, lu, v))
    if not scored:
        return None, "unmatched"
    scored.sort(key=lambda x: (x[0], x[1]))
    return scored[-1][2], "name"


def clock_is_behind(stats, loc, previous, now):
    """True when the device clock lags and the truck is still clearly live.

    One truck reports a lastUpdated that sits about a day behind real movement.
    Trip events are never dropped for looking old. When the device is running,
    moving, or its timestamp is advancing, the pass time is used instead.
    `previous` is the last reading for that device (may include lat/lng). This
    function returns only the corrected timestamp and a flag.
    """
    raw_asof = stats.get("lastUpdated")
    last = parse_ts(raw_asof)
    moved = False
    if previous.get("lat") is not None and loc.get("lat") is not None:
        moved = abs(previous["lat"] - loc["lat"]) > 1e-5 or abs(previous.get("lng", 0) - loc.get("lon", 0)) > 1e-5
    advanced = bool(raw_asof and previous.get("lastUpdated") and raw_asof > previous["lastUpdated"])
    live = bool(stats.get("isRunning") or (stats.get("speed") or 0) > 1 or moved or advanced)
    if last and (now - last).total_seconds() > 15 * 60 and live:
        return now.isoformat(), True
    return raw_asof, False


if __name__ == "__main__":
    print("sample only: GPS on-site and truck-match logic, no device ids")
