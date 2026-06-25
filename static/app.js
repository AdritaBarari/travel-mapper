// Travel Blog Mapper — frontend.
// Streams places from /api/plan and reveals them on the map one-by-one, with a
// live spinner/counter so the user always sees progress. The side panel is
// draggable.

// ---------------------------------------------------------------- base map ---
const streets = L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
  maxZoom: 19,
  attribution: "&copy; OpenStreetMap contributors",
});

// Free Esri World Imagery satellite tiles (no API key required).
const satellite = L.tileLayer(
  "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
  {
    maxZoom: 19,
    attribution:
      "Imagery &copy; Esri, Maxar, Earthstar Geographics, and the GIS User Community",
  }
);

// Default to satellite so the terrain is visible from the start.
const map = L.map("map", { layers: [satellite] }).setView([20, 0], 2);
L.control
  .layers({ Satellite: satellite, Plain: streets }, null, { collapsed: false })
  .addTo(map);

let layerGroup = L.layerGroup().addTo(map);
const markersByOrder = {};

// ---------------------------------------------------------------- elements ---
const form = document.getElementById("plan-form");
const submitBtn = document.getElementById("submit-btn");
const statusEl = document.getElementById("status");
const resultsEl = document.getElementById("results");

// Per-run state, rebuilt on each submit.
let run = null;

// Category -> icon, label, colour. Drives both the row chip and marker tint.
const CATS = {
  stay: { label: "Stay", icon: "🛏️", color: "#7c3aed" },
  food: { label: "Food", icon: "🍽️", color: "#ea580c" },
  activity: { label: "Activity", icon: "📸", color: "#16a34a" },
  transport: { label: "Transport", icon: "🚗", color: "#0891b2" },
  city: { label: "City", icon: "🏙️", color: "#2563eb" },
  other: { label: "Other", icon: "📍", color: "#6b7280" },
};
const catOf = (c) => CATS[c] || CATS.other;

function numberedIcon(n, color) {
  return L.divIcon({
    className: "",
    html: `<div class="marker-pin" style="background:${color}"><span>${n}</span></div>`,
    iconSize: [26, 26],
    iconAnchor: [13, 26],
    popupAnchor: [0, -26],
  });
}

// --------------------------------------------------------------- streaming ---
form.addEventListener("submit", async (e) => {
  e.preventDefault();
  const url = document.getElementById("url").value.trim();
  if (!url) return;

  startRun();
  setStatus("Reading the blog…", "loading", true);

  try {
    const resp = await fetch("/api/plan", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url }),
    });
    if (!resp.ok && !resp.body) {
      setStatus("Server error.", "error");
      return;
    }

    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });

      let nl;
      while ((nl = buffer.indexOf("\n")) >= 0) {
        const line = buffer.slice(0, nl).trim();
        buffer = buffer.slice(nl + 1);
        if (line) handleEvent(JSON.parse(line));
      }
    }
  } catch (err) {
    setStatus("Network error: " + err.message, "error");
  } finally {
    submitBtn.disabled = false;
  }
});

function startRun() {
  submitBtn.disabled = true;
  layerGroup.clearLayers();
  for (const k of Object.keys(markersByOrder)) delete markersByOrder[k];
  resultsEl.innerHTML = "";
  run = { bounds: L.latLngBounds([]), placesList: null, header: null, unlocated: [] };
}

function handleEvent(ev) {
  switch (ev.type) {
    case "status":
      setStatus(ev.message, "loading", true);
      break;
    case "meta":
      onMeta(ev);
      break;
    case "place":
      onPlace(ev);
      break;
    case "unlocated":
      run.unlocated.push(ev.name);
      break;
    case "route":
      onRoute(ev);
      break;
    case "done":
      onDone(ev);
      break;
    case "error":
      setStatus(ev.message, "error");
      break;
  }
}

function onMeta(ev) {
  // Build the sidebar skeleton once we know the trip; rows append as they arrive.
  resultsEl.innerHTML =
    (ev.trip_title ? `<div class="trip-title">${escapeHtml(ev.trip_title)}</div>` : "") +
    `<div class="trip-summary" id="trip-header">Locating places… 0 found</div>` +
    `<div class="section-label">Itinerary</div>` +
    `<div id="places-list"></div>` +
    `<div id="legs-section"></div>` +
    `<div id="unlocated-box"></div>`;
  run.header = document.getElementById("trip-header");
  run.placesList = document.getElementById("places-list");
  setStatus(`Locating ${ev.total_candidates} places (about 1 per second)…`, "loading", true);
}

function onPlace(ev) {
  const p = ev.place;
  const cat = catOf(p.category);

  // Marker (appears immediately), tinted by category.
  const marker = L.marker([p.lat, p.lng], { icon: numberedIcon(p.order, cat.color) })
    .addTo(layerGroup)
    .bindPopup(
      `<strong>${p.order}. ${escapeHtml(p.name)}</strong>` +
        `<br><em>${cat.icon} ${cat.label}${p.day ? " · Day " + p.day : ""}</em>` +
        (p.description ? `<br>${escapeHtml(p.description)}` : "")
    );
  markersByOrder[p.order] = marker;

  // Grow the map view to follow the route as it builds.
  run.bounds.extend([p.lat, p.lng]);
  map.fitBounds(run.bounds, { padding: [40, 40], maxZoom: 9, animate: true });

  // Sidebar row (with a fade-in so it visibly "drops in").
  const row = document.createElement("div");
  row.className = "place-item place-item--new";
  row.dataset.order = p.order;
  row.innerHTML =
    `<div class="place-badge" style="background:${cat.color}">${p.order}</div>
     <div class="place-body">
       <div class="place-name">${escapeHtml(p.name)}${
      p.approx ? ' <span class="approx-tag">≈ approx</span>' : ""
    }</div>
       <div class="place-meta">
         <span class="cat-chip" style="color:${cat.color};border-color:${cat.color}33;background:${cat.color}14">${
      cat.icon
    } ${cat.label}</span>${p.day ? '<span class="meta-dim">Day ' + p.day + "</span>" : ""}
       </div>
       ${p.description ? '<div class="place-desc">' + escapeHtml(p.description) + "</div>" : ""}
     </div>`;
  row.addEventListener("click", () => {
    const m = markersByOrder[row.dataset.order];
    if (m) {
      map.setView(m.getLatLng(), Math.max(map.getZoom(), 10));
      m.openPopup();
    }
  });
  run.placesList.appendChild(row);

  run.header.textContent = `${ev.done_count} places located…`;
}

function onRoute(ev) {
  // Route polyline (OSRM geometry is [lng,lat]; Leaflet wants [lat,lng]).
  if (ev.geometry && ev.geometry.length) {
    const latlngs = ev.geometry.map(([lng, lat]) => [lat, lng]);
    L.polyline(latlngs, { color: "#2563eb", weight: 4, opacity: 0.7 }).addTo(layerGroup);
  }

  if (ev.legs && ev.legs.length) {
    const parts = [`<div class="section-label">Travel times (driving)</div>`];
    ev.legs.forEach((leg) => {
      const time =
        leg.duration_min != null
          ? `<span class="leg-time">${formatMinutes(leg.duration_min)}</span> · ${leg.distance_km} km`
          : `<span class="leg-noroute">no road route</span> · ${leg.distance_km} km straight line`;
      parts.push(
        `<div class="leg-item">${escapeHtml(leg.from)} → ${escapeHtml(leg.to)}<br>${time}</div>`
      );
    });
    document.getElementById("legs-section").innerHTML = parts.join("");
  }

  const count = Object.keys(markersByOrder).length;
  run.header.textContent =
    `${count} stops · ${ev.total_distance_km} km · ~${formatMinutes(ev.total_duration_min)} driving total`;
}

function onDone(ev) {
  if (run.unlocated.length) {
    document.getElementById("unlocated-box").innerHTML =
      `<div class="unlocated"><strong>Couldn't locate:</strong> ${run.unlocated
        .map(escapeHtml)
        .join(", ")}</div>`;
  }
  setStatus("", "loading", false);
  renderTimings(ev && ev.timings);
}

function renderTimings(t) {
  if (!t) return;
  const slow = t.total > 20;
  const cell = (label, v) => `<span>${label} <b>${v}s</b></span>`;
  let html =
    `<div class="timings${slow ? " timings-slow" : ""}">` +
    `<div class="timings-row">` +
    cell("scrape", t.scrape) +
    cell(t.extract_cached ? "extract (cached)" : "extract", t.extract) +
    cell("geocode", t.geocode) +
    cell("route", t.route) +
    `</div>` +
    `<div class="timings-total">⏱ total ${t.total}s` +
    (t.places ? ` · ${t.places} stops` : "") +
    `</div>`;
  if (slow) {
    // Name the dominant phase so it's obvious what to look at.
    const phases = { scrape: t.scrape, extract: t.extract, geocode: t.geocode, route: t.route };
    const worst = Object.entries(phases).sort((a, b) => b[1] - a[1])[0];
    html += `<div class="timings-warn">⚠ Over 20s — slowest phase: <b>${worst[0]}</b> (${worst[1]}s)</div>`;
  }
  html += `</div>`;
  document.getElementById("unlocated-box").insertAdjacentHTML("beforebegin", html);
}

function setStatus(msg, kind, spinning) {
  statusEl.className = msg ? `status-${kind}` : "";
  statusEl.innerHTML = msg
    ? (spinning ? '<span class="spinner"></span>' : "") + escapeHtml(msg)
    : "";
}

function formatMinutes(min) {
  if (min < 60) return `${Math.round(min)} min`;
  const h = Math.floor(min / 60);
  const m = Math.round(min % 60);
  return m ? `${h} h ${m} min` : `${h} h`;
}

function escapeHtml(s) {
  return String(s)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

// ----------------------------------------------------- draggable side panel ---
(function makePanelDraggable() {
  const panel = document.getElementById("sidebar");
  const handle = document.getElementById("drag-handle");
  if (!panel || !handle) return;

  let dragging = false;
  let startX, startY, startLeft, startTop;

  function onMove(e) {
    if (!dragging) return;
    let left = startLeft + (e.clientX - startX);
    let top = startTop + (e.clientY - startY);
    // Keep the panel within the viewport.
    const maxLeft = window.innerWidth - panel.offsetWidth;
    const maxTop = window.innerHeight - 40;
    left = Math.max(0, Math.min(left, maxLeft));
    top = Math.max(0, Math.min(top, maxTop));
    panel.style.left = left + "px";
    panel.style.top = top + "px";
  }

  function endDrag() {
    if (!dragging) return;
    dragging = false;
    panel.classList.remove("dragging");
    // Listen on window so the drag keeps tracking even when the cursor moves
    // off the handle (pointer capture alone is unreliable for fast drags).
    window.removeEventListener("pointermove", onMove);
    window.removeEventListener("pointerup", endDrag);
  }

  handle.addEventListener("pointerdown", (e) => {
    e.preventDefault();
    dragging = true;
    const rect = panel.getBoundingClientRect();
    // Switch to fixed positioning on first drag so it floats over the map.
    panel.style.position = "fixed";
    panel.style.left = rect.left + "px";
    panel.style.top = rect.top + "px";
    panel.style.right = "auto";
    panel.style.height = rect.height + "px";
    startX = e.clientX;
    startY = e.clientY;
    startLeft = rect.left;
    startTop = rect.top;
    panel.classList.add("dragging");
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", endDrag);
  });
})();
