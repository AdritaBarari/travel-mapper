"""Scrape a travel blog and extract an ordered itinerary via Groq.

Pipeline: fetch URL -> clean article text -> LLM returns structured JSON of
places in visiting order, each with a geocoding-friendly query string.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shelve
import time

import requests
import trafilatura
from bs4 import BeautifulSoup
from groq import Groq, RateLimitError

# Long itinerary posts run tens of thousands of characters. Rather than
# truncating (which silently drops the later days), we split the article into
# overlapping chunks and extract each one. Small chunks also keep every request
# well under Groq's free-tier TPM caps.
CHUNK_CHARS = 14_000      # ~3.5k input tokens/request; fewer calls = fewer TPM 429s
CHUNK_OVERLAP = 800       # carry context across boundaries so a split day isn't lost
MAX_CHUNKS = 8            # safety cap (~112k chars of article)
# 8b-instant has a separate, higher free-tier limit than the 70B model and is
# ~2x faster — chosen to avoid Groq token-limit errors on the free tier.
GROQ_MODEL = "llama-3.1-8b-instant"

# Extraction results are cached by (model + article hash) so re-running the same
# blog costs zero Groq tokens.
_EXTRACT_CACHE_PATH = os.path.join(os.path.dirname(__file__), ".extract_cache")

_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36"
)

_SYSTEM_PROMPT = """You are a travel itinerary extractor. You are given the raw \
text of a travel blog post. Extract every distinct, real-world PLACE the author \
visits (cities, landmarks, attractions, restaurants, hotels, viewpoints, etc.), \
in the ORDER they are visited in the trip.

Return ONLY a JSON object with this exact shape:
{
  "trip_title": "short title of the trip",
  "places": [
    {
      "order": 1,
      "name": "Eiffel Tower",
      "geocode_query": "Eiffel Tower, Paris, France",
      "category": "activity",
      "day": 1,
      "description": "Iconic iron tower with city views from the top"
    }
  ]
}

Rules:
- "order" is a 1-based integer reflecting visiting sequence; never repeat or skip.
- "geocode_query" MUST be specific enough to geocode on its own: include the \
place name plus its city and country whenever they can be inferred. Never return \
a vague query like "the temple" or "downtown" — resolve it using trip context.
- "category" classifies the stop. Use EXACTLY one of:
    "stay"      -> hotels, lodges, Airbnbs, campsites, hostels, check-ins / overnight accommodation
    "food"      -> restaurants, cafes, bars, wineries, markets, anywhere primarily about eating/drinking
    "activity"  -> attractions, landmarks, museums, hikes, viewpoints, beaches, tours, sights to see/do
    "transport" -> airports, train/bus stations, ferry terminals, car rental, border crossings
    "city"      -> a town/city/region named as a destination or base, not a specific spot within it
    "other"     -> anything that does not fit the above
- "description" is a single concise line (max ~14 words) saying what the place is \
or what the traveller does there, drawn from the blog. NEVER leave it empty — if \
the blog gives no detail, write a short factual description of the place yourself.
- "day" is the itinerary day number if the post is organised by days; otherwise null.
- Skip generic mentions that are not mappable locations (e.g. "the airport" with \
no city, "a nice cafe" with no name/place).
- If the text is not a travel itinerary, return {"trip_title": "", "places": []}.
- Output JSON only. No markdown, no commentary."""

# Allowed categories; anything else is normalised to "other".
_CATEGORIES = {"stay", "food", "activity", "transport", "city", "other"}
_CATEGORY_LABELS = {
    "stay": "Accommodation",
    "food": "Food / drink",
    "activity": "Activity",
    "transport": "Transport stop",
    "city": "Destination",
    "other": "Stop",
}


def scrape_article(url: str) -> str:
    """Return the main article text of a blog post.

    Tries trafilatura (best at stripping nav/ads) and falls back to a plain
    BeautifulSoup text extraction.
    """
    downloaded = trafilatura.fetch_url(url)
    if downloaded:
        text = trafilatura.extract(
            downloaded, include_comments=False, include_tables=False
        )
        if text and text.strip():
            return text.strip()

    # Fallback: fetch and strip tags ourselves.
    resp = requests.get(url, headers={"User-Agent": _USER_AGENT}, timeout=20)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")
    for tag in soup(["script", "style", "nav", "header", "footer", "aside"]):
        tag.decompose()
    text = soup.get_text(separator="\n", strip=True)
    return text.strip()


def _chunk_text(text: str) -> list[str]:
    """Split article text into overlapping chunks in document order."""
    if len(text) <= CHUNK_CHARS:
        return [text]
    chunks = []
    start = 0
    while len(chunks) < MAX_CHUNKS:
        end = start + CHUNK_CHARS
        chunks.append(text[start:end])
        if end >= len(text):
            break  # this chunk reached the end — don't emit a tiny trailing chunk
        start += CHUNK_CHARS - CHUNK_OVERLAP
    return chunks


def _retry_after_seconds(exc: RateLimitError, default: float = 20.0) -> float:
    """Seconds to wait after a Groq 429, from the retry-after header or message."""
    try:
        header = exc.response.headers.get("retry-after")
        if header:
            return min(float(header) + 0.5, 65.0)
    except Exception:
        pass
    # Fallback: parse "Please try again in 18.92s" from the error message.
    match = re.search(r"try again in ([\d.]+)s", str(exc))
    if match:
        return min(float(match.group(1)) + 0.5, 65.0)
    return default


def _extract_chunk(snippet: str, client: Groq, max_retries: int = 4) -> dict:
    """Run one Groq extraction call, retrying on the free-tier TPM rate limit.

    Long articles fan out into several chunk calls in quick succession, which can
    trip Groq's 12k tokens/min cap; on a 429 we wait the suggested cooldown and
    retry rather than failing the whole extraction.
    """
    for attempt in range(max_retries):
        try:
            completion = client.chat.completions.create(
                model=GROQ_MODEL,
                temperature=0,
                response_format={"type": "json_object"},
                messages=[
                    {"role": "system", "content": _SYSTEM_PROMPT},
                    {"role": "user", "content": f"Travel blog text:\n\n{snippet}"},
                ],
            )
            return json.loads(completion.choices[0].message.content)
        except RateLimitError as exc:
            if attempt == max_retries - 1:
                raise
            time.sleep(_retry_after_seconds(exc))
    return {"places": []}  # unreachable, keeps type checkers happy


def _extract_cache_key(text: str) -> str:
    # "v2" = description field; bump when the extraction schema changes.
    return f"{GROQ_MODEL}:v2:{hashlib.sha256(text.encode('utf-8')).hexdigest()}"


def extract_itinerary(text: str) -> dict:
    """Extract the full itinerary, chunking long articles so no days are dropped.

    Results are cached by (model + article content), so re-running the same blog
    returns instantly and spends zero Groq tokens.

    Shape: {"trip_title": str, "places": [{order, name, geocode_query, category,
            day, notes}]}
    """
    # 1) Return a cached extraction if we've seen this exact article before.
    key = _extract_cache_key(text)
    try:
        with shelve.open(_EXTRACT_CACHE_PATH) as cache:
            if key in cache:
                return cache[key]
    except Exception:
        pass  # cache problems should never block a real extraction

    api_key = os.environ.get("GROQ_API_KEY")
    if not api_key:
        raise RuntimeError("GROQ_API_KEY is not set (put it in .env).")

    client = Groq(api_key=api_key)

    trip_title = ""
    cleaned: list[dict] = []
    seen: set[str] = set()

    # Process chunks in document order; the blog is chronological, so document
    # order == visiting order. Dedupe across overlapping boundaries by query.
    for chunk in _chunk_text(text):
        data = _extract_chunk(chunk, client)
        if not trip_title:
            trip_title = (data.get("trip_title") or "").strip()

        # Keep each chunk's own visiting order, then append to the global list.
        chunk_places = sorted(
            data.get("places") or [],
            key=lambda p: (p.get("order") is None, p.get("order") or 0),
        )
        for p in chunk_places:
            query = (p.get("geocode_query") or p.get("name") or "").strip()
            name = (p.get("name") or query).strip()
            if not query or query.lower() in seen:
                continue
            seen.add(query.lower())
            category = (p.get("category") or "other").strip().lower()
            if category not in _CATEGORIES:
                category = "other"
            # One-line description; fall back to legacy "notes" or a label.
            description = (p.get("description") or p.get("notes") or "").strip()
            if not description:
                description = f"{_CATEGORY_LABELS.get(category, 'Stop')} in the itinerary"
            cleaned.append(
                {
                    "order": None,  # global order assigned after the merge
                    "name": name,
                    "geocode_query": query,
                    "category": category,
                    "day": p.get("day"),
                    "description": description,
                }
            )

    # Assign the global 1..n visiting order across all chunks.
    for i, p in enumerate(cleaned, start=1):
        p["order"] = i

    result = {"trip_title": trip_title, "places": cleaned}

    # 2) Cache the result so re-runs of this blog cost no tokens.
    try:
        with shelve.open(_EXTRACT_CACHE_PATH) as cache:
            cache[key] = result
    except Exception:
        pass

    return result
