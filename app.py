"""Travel Blog -> Map Itinerary app.

Flask backend that orchestrates the pipeline:
  scrape -> Groq extraction -> Nominatim geocoding -> OSRM routing.

The /api/plan endpoint streams newline-delimited JSON (NDJSON) events so the
frontend can reveal places one-by-one as they are geocoded, instead of waiting
for the whole (slow, ~1 place/sec) pipeline to finish before showing anything.
"""
from __future__ import annotations

import json
import time

from dotenv import load_dotenv
from flask import Flask, Response, render_template, request, stream_with_context
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from werkzeug.middleware.proxy_fix import ProxyFix

from extractor import extract_itinerary, scrape_article
from geocode import stream_geocode
from routing import leg_durations

load_dotenv()

app = Flask(__name__)

# Behind Render's load balancer the client IP arrives in X-Forwarded-For; trust
# one proxy hop so rate limiting keys off the real visitor IP, not the proxy.
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)

# Per-IP rate limiting so a public URL can't drain the shared Groq quota or
# hammer the public Photon/OSRM servers. In-memory storage is fine for the
# single-worker free tier; use Redis (storage_uri) if you scale to >1 worker.
limiter = Limiter(key_func=get_remote_address, app=app)


def _event(**data) -> str:
    """Serialize one NDJSON event line."""
    return json.dumps(data) + "\n"


@app.errorhandler(429)
def ratelimit_handler(exc):
    """Return the rate-limit error as an NDJSON event the frontend can show."""
    msg = "Rate limit reached — please wait a minute before mapping another blog."
    return Response(_event(type="error", message=msg), status=429,
                    mimetype="application/x-ndjson")


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/plan", methods=["POST"])
@limiter.limit("5 per minute; 30 per hour")
def plan():
    payload = request.get_json(silent=True) or {}
    url = (payload.get("url") or "").strip()

    def generate():
        if not url:
            yield _event(type="error", message="Please provide a blog URL.")
            return

        timings = {}
        t_start = time.monotonic()

        # 1) Scrape the article.
        yield _event(type="status", message="Reading the blog…")
        t0 = time.monotonic()
        try:
            text = scrape_article(url)
        except Exception as exc:
            yield _event(type="error", message=f"Could not fetch the page: {exc}")
            return
        if not text:
            yield _event(type="error", message="No readable article text found at that URL.")
            return
        timings["scrape"] = round(time.monotonic() - t0, 2)

        # 2) Extract the itinerary (chunked Groq calls; cached by content).
        yield _event(type="status", message="Finding places in the itinerary…")
        t0 = time.monotonic()
        try:
            itinerary = extract_itinerary(text)
        except Exception as exc:
            yield _event(type="error", message=f"Extraction failed: {exc}")
            return
        timings["extract"] = round(time.monotonic() - t0, 2)
        # A sub-second extract means it was served from cache.
        timings["extract_cached"] = timings["extract"] < 0.5

        places = itinerary["places"]
        if not places:
            yield _event(type="error", message="No mappable places were found in that post.")
            return

        yield _event(
            type="meta",
            trip_title=itinerary["trip_title"],
            total_candidates=len(places),
        )

        # 3) Geocode + stream each place as it resolves.
        t0 = time.monotonic()
        located = []
        order = 0
        for res in stream_geocode(places):
            if res["kind"] == "located":
                order += 1
                p = {**res["place"], "order": order}
                located.append(p)
                yield _event(type="place", place=p, done_count=order)
            else:
                yield _event(type="unlocated", name=res["place"]["name"])
        timings["geocode"] = round(time.monotonic() - t0, 2)

        if not located:
            yield _event(type="error", message="None of the places could be located on the map.")
            return

        # 4) Driving route over the located stops.
        yield _event(type="status", message="Calculating the driving route…")
        t0 = time.monotonic()
        route = leg_durations(located)
        timings["route"] = round(time.monotonic() - t0, 2)
        yield _event(
            type="route",
            legs=route["legs"],
            geometry=route["geometry"],
            total_duration_min=route["total_duration_min"],
            total_distance_km=route["total_distance_km"],
        )

        timings["total"] = round(time.monotonic() - t_start, 2)
        timings["places"] = len(located)
        # Server-side profile line (visible in the Flask console).
        print(f"[profile] {url} -> {timings}", flush=True)
        yield _event(type="done", timings=timings)

    headers = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    return Response(
        stream_with_context(generate()),
        mimetype="application/x-ndjson",
        headers=headers,
    )


if __name__ == "__main__":
    # threaded=True so the streaming response doesn't block other requests.
    app.run(debug=True, port=5000, threaded=True)
