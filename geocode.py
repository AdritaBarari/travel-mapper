"""Geocode place queries to coordinates using the Photon (OpenStreetMap) API.

Photon (https://photon.komoot.io) is a free, key-less OSM geocoder with no hard
1-request-per-second cap, so unlike Nominatim we can resolve places **in
parallel** — turning a ~70-place trip from ~70s into a few seconds.

Each place is tried with a fallback chain that progressively drops the most
specific component ("Florence Cathedral, Florence, Italy" -> "Florence, Italy"),
so a landmark that can't be matched exactly still lands in the right city rather
than being dropped. `approx` flags places resolved by a broadened query.
Successful coordinates are cached to a local shelve file for instant re-runs.
"""
from __future__ import annotations

import os
import shelve
import threading
from concurrent.futures import ThreadPoolExecutor

import requests

_CACHE_PATH = os.path.join(os.path.dirname(__file__), ".geocode_cache")
_PHOTON_URL = "https://photon.komoot.io/api/"
_HEADERS = {"User-Agent": "travel-mapper/1.0"}

# Photon tolerates concurrent use for light/personal traffic; keep the pool modest.
GEOCODE_WORKERS = 6

_cache_lock = threading.Lock()


def _fallback_queries(query: str) -> list[str]:
    """Build a most-specific-first list of query variants.

    "Eiffel Tower, Paris, France" -> ["Eiffel Tower, Paris, France",
                                      "Paris, France", "France"]
    Only the first is exact; the rest broaden the search to recover the city
    when the exact landmark name isn't found.
    """
    parts = [p.strip() for p in query.split(",") if p.strip()]
    variants = [query.strip()]
    for i in range(1, len(parts)):
        variant = ", ".join(parts[i:])
        if variant and variant not in variants:
            variants.append(variant)
    return variants


def _photon(query: str) -> tuple[float, float] | None:
    """Geocode a single query string via Photon. Returns (lat, lng) or None."""
    try:
        resp = requests.get(
            _PHOTON_URL,
            params={"q": query, "limit": 1},
            headers=_HEADERS,
            timeout=10,
        )
        resp.raise_for_status()
        features = resp.json().get("features") or []
        if features:
            lng, lat = features[0]["geometry"]["coordinates"]
            return (lat, lng)
    except Exception:
        return None
    return None


def _resolve(query: str, cache) -> tuple[tuple[float, float] | None, bool]:
    """Return (coords, approx). approx=True if a broadened query was used.

    Only successful coordinates are cached (misses are re-attempted next run so a
    transient failure isn't poisoned permanently). The cache is shared across the
    geocoding thread pool, so reads/writes are guarded by a lock.
    """
    for idx, variant in enumerate(_fallback_queries(query)):
        key = variant.lower()
        with _cache_lock:
            cached = cache.get(key, "__miss__")
        if cached != "__miss__":
            return cached, idx > 0

        coords = _photon(variant)
        if coords is not None:
            with _cache_lock:
                cache[key] = coords
            return coords, idx > 0
    return None, False


def stream_geocode(places: list[dict]):
    """Yield each place's geocoding result, in visiting order.

    Lookups run concurrently across a thread pool, but results are yielded in the
    original visiting order so the UI numbers and route stay correct.

    Yields {"kind": "located", "place": {...lat, lng, approx}} or
    {"kind": "unlocated", "place": {...}}.
    """
    with shelve.open(_CACHE_PATH) as cache:
        def task(place):
            coords, approx = _resolve(place["geocode_query"], cache)
            return place, coords, approx

        with ThreadPoolExecutor(max_workers=GEOCODE_WORKERS) as pool:
            # executor.map preserves input order while running tasks in parallel.
            for place, coords, approx in pool.map(task, places):
                if coords is None:
                    yield {"kind": "unlocated", "place": place}
                else:
                    yield {
                        "kind": "located",
                        "place": {**place, "lat": coords[0], "lng": coords[1], "approx": approx},
                    }


def geocode_places(places: list[dict]) -> tuple[list[dict], list[dict]]:
    """Resolve all places at once.

    Returns (located, unlocated). Located places gain "lat"/"lng"/"approx" keys
    and are renumbered 1..n in visiting order.
    """
    located: list[dict] = []
    unlocated: list[dict] = []
    for res in stream_geocode(places):
        (located if res["kind"] == "located" else unlocated).append(res["place"])

    located.sort(key=lambda p: p["order"])
    for i, p in enumerate(located, start=1):
        p["order"] = i
    return located, unlocated
