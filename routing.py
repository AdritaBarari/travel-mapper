"""Driving route + per-leg travel times via the public OSRM server.

Primary requirement: a drive time for every consecutive A->B hop.

Strategy:
  1. Fast path - one OSRM /route call over all waypoints returns the full
     polyline plus a leg per pair. This works when every hop is routable.
  2. Robust fallback - if the single request fails (OSRM returns "NoRoute"
     whenever ANY one hop is unroutable, e.g. a place geocoded into the ocean),
     route each leg INDEPENDENTLY and in parallel, so one bad hop no longer
     wipes out every drive time. Unroutable hops are flagged with a
     straight-line distance and no time.
"""
from __future__ import annotations

import math
from concurrent.futures import ThreadPoolExecutor

import requests

_OSRM_BASE = "https://router.project-osrm.org/route/v1/driving/"
_ROUTE_WORKERS = 6

_EMPTY = {"geometry": None, "legs": [], "total_duration_min": 0, "total_distance_km": 0}


def _haversine_km(a: dict, b: dict) -> float:
    """Great-circle distance in km, used as a fallback for unroutable hops."""
    r = 6371.0
    p1, p2 = math.radians(a["lat"]), math.radians(b["lat"])
    dlat = p2 - p1
    dlng = math.radians(b["lng"] - a["lng"])
    h = math.sin(dlat / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlng / 2) ** 2
    return round(2 * r * math.asin(math.sqrt(h)), 1)


def _osrm(coords: str, timeout: int):
    """GET an OSRM route; return the first route dict or None."""
    try:
        resp = requests.get(
            f"{_OSRM_BASE}{coords}",
            # "simplified" returns a Douglas-Peucker-reduced polyline that looks
            # identical on the map but is ~50x smaller than "full" — "full" can
            # be 150k+ points / multiple MB, which stalls serialize/transfer/render.
            params={"overview": "simplified", "geometries": "geojson", "steps": "false"},
            timeout=timeout,
        )
        resp.raise_for_status()
        data = resp.json()
    except Exception:
        return None
    if data.get("code") != "Ok" or not data.get("routes"):
        return None
    return data["routes"][0]


def _full_route(places: list[dict]) -> dict | None:
    """Fast path: one request over all waypoints. None if any hop is unroutable."""
    coords = ";".join(f"{p['lng']},{p['lat']}" for p in places)
    route = _osrm(coords, timeout=30)
    if route is None or len(route.get("legs", [])) != len(places) - 1:
        return None

    legs = []
    for i, leg in enumerate(route["legs"]):
        legs.append(
            {
                "from": places[i]["name"],
                "to": places[i + 1]["name"],
                "duration_min": round(leg.get("duration", 0) / 60, 1),
                "distance_km": round(leg.get("distance", 0) / 1000, 1),
                "routable": True,
            }
        )
    return {
        "geometry": route.get("geometry", {}).get("coordinates"),
        "legs": legs,
        "total_duration_min": round(route.get("duration", 0) / 60, 1),
        "total_distance_km": round(route.get("distance", 0) / 1000, 1),
    }


def _pairwise_route(places: list[dict]) -> dict:
    """Robust fallback: route each consecutive pair on its own, in parallel."""
    pairs = list(zip(places, places[1:]))

    def route_pair(pair):
        a, b = pair
        route = _osrm(f"{a['lng']},{a['lat']};{b['lng']},{b['lat']}", timeout=15)
        if route is not None:
            return {
                "routable": True,
                "duration_min": round(route.get("duration", 0) / 60, 1),
                "distance_km": round(route.get("distance", 0) / 1000, 1),
                "geometry": route.get("geometry", {}).get("coordinates") or [],
            }
        # No road route (e.g. a mis-geocoded point): fall back to straight line.
        return {
            "routable": False,
            "duration_min": None,
            "distance_km": _haversine_km(a, b),
            "geometry": [[a["lng"], a["lat"]], [b["lng"], b["lat"]]],
        }

    with ThreadPoolExecutor(max_workers=_ROUTE_WORKERS) as pool:
        results = list(pool.map(route_pair, pairs))

    legs, geometry = [], []
    total_dur = total_dist = 0.0
    for (a, b), res in zip(pairs, results):
        legs.append(
            {
                "from": a["name"],
                "to": b["name"],
                "duration_min": res["duration_min"],
                "distance_km": res["distance_km"],
                "routable": res["routable"],
            }
        )
        geometry.extend(res["geometry"])
        total_dist += res["distance_km"]
        if res["routable"] and res["duration_min"]:
            total_dur += res["duration_min"]

    return {
        "geometry": geometry or None,
        "legs": legs,
        "total_duration_min": round(total_dur, 1),
        "total_distance_km": round(total_dist, 1),
    }


def leg_durations(places: list[dict]) -> dict:
    """Drive time + distance for each consecutive hop through `places`.

    Returns {geometry, legs:[{from,to,duration_min,distance_km,routable}],
             total_duration_min, total_distance_km}. `duration_min` is None for a
             hop with no road route (its distance is then straight-line).
    """
    if len(places) < 2:
        return dict(_EMPTY)
    return _full_route(places) or _pairwise_route(places)
