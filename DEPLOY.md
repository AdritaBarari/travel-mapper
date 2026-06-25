# Deploying to Render

This app is a Flask service with a streaming endpoint. Render's free **Web
Service** tier hosts it well for a demo. (`render.yaml` in this repo configures
everything; `gunicorn` is the production server — it's Linux-only, so locally you
still run `python app.py`.)

## Step 0 — Get the code on GitHub

`travel-mapper` is currently a **subfolder** of your `Projects` git repo. The
one-click Blueprint (Option A) only auto-detects `render.yaml` at a repo **root**,
so the cleanest path is to make `travel-mapper` its own repo:

```bash
cd C:\Users\Adrita\Projects\travel-mapper
git init
git add .
git commit -m "Travel Blog Mapper"
# create an empty GitHub repo, then:
git remote add origin https://github.com/<you>/travel-mapper.git
git push -u origin main
```

`.env` and the cache files are already in `.gitignore`, so your key isn't pushed.

> Prefer to keep it inside the `Projects` repo? Then skip the Blueprint and use
> **Option B**, setting the service's **Root Directory** to `travel-mapper`.

## Option A — Blueprint (recommended, one click)

1. Push this repo to GitHub (Step 0).
2. In Render: **New + → Blueprint**, select the repo. Render reads `render.yaml`.
3. When prompted, paste your **`GROQ_API_KEY`** (it is marked `sync: false`, so it
   is never stored in the repo — only in Render).
4. **Apply** / **Create**. First build takes a few minutes; you get a public
   `https://travel-mapper-xxxx.onrender.com` URL.

## Option B — Manual web service (no blueprint)

1. Render: **New + → Web Service**, connect the repo.
2. Settings:
   - **Runtime:** Python
   - **Build Command:** `pip install -r requirements.txt`
   - **Start Command:** `gunicorn app:app --workers 1 --threads 8 --timeout 120 --bind 0.0.0.0:$PORT`
3. **Environment:** add `GROQ_API_KEY` (your Groq key) and `PYTHON_VERSION` = `3.11.9`.
4. **Plan:** Free. Create.

## After deploy

- Open the URL, paste a travel blog link, **Map it**.
- The per-run timing panel still shows at the bottom — use it to confirm response
  times in the hosted environment.

## Free-tier behaviour to expect

- **Cold starts:** the service sleeps after ~15 min idle; the next visit waits
  ~30–60s for it to wake, *then* the normal pipeline runs. Fine for a demo link.
- **Ephemeral disk:** `.geocode_cache` / `.extract_cache` reset on every deploy or
  wake, so the first run after a restart re-extracts (spends Groq tokens) and
  re-geocodes. For a persistent cache, attach a Render **Disk** (paid) mounted at
  the project dir, or move the caches to Redis/a DB.

## Before serving real public traffic

This relies on free shared services that aren't built for production load:

- **Groq:** one shared key = every visitor draws from the same daily token cap.
  Use Groq's paid tier, per-user keys, or rely on the extraction cache + rate
  limiting.
- **Photon / OSRM public servers:** their public endpoints are not for production
  traffic. For a trafficked portal, self-host OSRM (a regional OSM extract) and
  Photon, or switch to a paid geocoding/routing API.
- **Rate limiting is built in** (`flask-limiter`): `/api/plan` is capped at
  **5/min and 30/hour per IP** (`ProxyFix` makes it key off the real visitor IP
  behind Render's proxy). Tune the numbers in the `@limiter.limit(...)` line in
  `app.py`. It uses in-memory storage — correct for the single-worker free tier;
  if you scale to **more than one worker**, point the limiter at Redis via
  `storage_uri` or each worker keeps its own counts.
