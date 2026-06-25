# Travel Blog Mapper

Paste a travel blog link → the app extracts every place and the itinerary,
plots the stops **in visiting order** on a map, and shows **driving times
between consecutive stops**. Places stream in one-by-one with a per-run timing
panel; each stop is categorized (stay / food / activity / …) and the map has a
plain/satellite toggle.

Fully free stack — no billing, no credit card:

- **Scraping:** `trafilatura` (BeautifulSoup fallback)
- **Extraction:** [Groq](https://console.groq.com) free tier (`llama-3.1-8b-instant`), cached by article content
- **Geocoding:** [Photon](https://photon.komoot.io) (OpenStreetMap), looked up in parallel
- **Routing / travel times:** public OSRM server (with per-leg fallback)
- **Map:** Leaflet + OpenStreetMap / Esri satellite tiles
- **Backend:** Flask (streaming NDJSON)

## Setup (local)

```bash
cd travel-mapper
python -m venv .venv
# Windows:  .venv\Scripts\activate
# macOS/Linux:  source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env          # then edit .env and paste your GROQ_API_KEY
python app.py                 # local dev server
```

Open http://127.0.0.1:5000 and paste a travel blog URL (works best on
itinerary-style posts like "10 days in Italy").

## Deploy

See [DEPLOY.md](DEPLOY.md) — `render.yaml` configures a free Render web service
(uses `gunicorn`; that's Linux-only, so locally keep using `python app.py`).

## How it works

```
URL → scrape article → Groq extracts ordered, categorized places (JSON, cached)
    → Photon geocodes each (parallel) → OSRM computes the route + per-leg times
    → Leaflet streams in numbered markers, route line, and an itinerary sidebar
```

## Notes & limitations

- **Caches:** extraction is cached by article content (`.extract_cache`) and
  geocoding by query (`.geocode_cache`), so repeat runs of a blog are near-instant
  and spend no Groq tokens.
- **Travel times are driving** (OSRM public demo profile). Walking/transit would
  need a different routing backend. Hops with no road route show a straight-line
  distance instead.
- Groq, Photon, and OSRM public endpoints are free and meant for light/personal
  use — for a trafficked public deployment, see the caveats in [DEPLOY.md](DEPLOY.md).
- Extraction quality depends on the post being a real itinerary; vague place
  names are resolved using trip context but a few may land in "Couldn't locate".
