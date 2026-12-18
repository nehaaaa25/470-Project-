// #3 Nearby Recycling Centre Map: Leaflet + OpenStreetMap tiles.
// The server already filtered the centres by material/search; this file draws them, and with
// "Use my location" sorts the list by distance and can hide centres outside a radius.
document.addEventListener("DOMContentLoaded", () => {
  const mapBox = document.getElementById("centre-map");
  if (!mapBox || typeof L === "undefined") return;

  const centres = JSON.parse(document.getElementById("centre-data").textContent);
  const DHAKA = [23.7806, 90.4070];
  const map = L.map(mapBox).setView(DHAKA, 12);
  L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 19,
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
  }).addTo(map);

  // Popup content is built from text nodes, never from HTML strings, so names cannot inject markup.
  const popupFor = (c) => {
    const box = document.createElement("div");
    const title = document.createElement("a");
    title.href = c.url;
    title.textContent = c.name;
    title.className = "fw-semibold";
    const lines = [c.address, "Open: " + c.hours, c.phone ? "Phone: " + c.phone : null, "Accepts: " + c.materials.join(", ")];
    box.append(title);
    lines.filter(Boolean).forEach((text) => {
      const div = document.createElement("div");
      div.className = "small";
      div.textContent = text;
      box.append(div);
    });
    return box;
  };

  const markers = new Map();
  centres.forEach((c) => {
    const marker = L.marker([c.lat, c.lng], { title: c.name }).addTo(map).bindPopup(popupFor(c));
    markers.set(String(c.id), marker);
  });
  if (centres.length) map.fitBounds(L.latLngBounds(centres.map((c) => [c.lat, c.lng])).pad(0.2), { maxZoom: 15 });

  // Clicking a list item that has a location opens its marker (the link still works with Ctrl/middle click).
  const list = document.getElementById("centre-list");
  list.querySelectorAll("[data-centre-id]").forEach((item) => {
    item.addEventListener("click", (event) => {
      const marker = markers.get(item.dataset.centreId);
      if (!marker || event.ctrlKey || event.metaKey || event.button !== 0) return;
      event.preventDefault();
      list.querySelectorAll(".active-centre").forEach((el) => el.classList.remove("active-centre"));
      item.classList.add("active-centre");
      map.setView(marker.getLatLng(), 15);
      marker.openPopup();
    });
  });

  // Ticking a material re-runs the filter straight away.
  document.querySelectorAll("#map-filter input[name=material]").forEach((box) => {
    box.addEventListener("change", () => document.getElementById("map-filter").submit());
  });

  // ---- Distance (haversine) ----
  const km = (a, b) => {
    const rad = (d) => (d * Math.PI) / 180;
    const dLat = rad(b[0] - a[0]);
    const dLng = rad(b[1] - a[1]);
    const h = Math.sin(dLat / 2) ** 2 + Math.cos(rad(a[0])) * Math.cos(rad(b[0])) * Math.sin(dLng / 2) ** 2;
    return 6371 * 2 * Math.asin(Math.sqrt(h));
  };

  const radiusSelect = document.getElementById("radius");
  const status = document.getElementById("locate-status");
  const shownCount = document.getElementById("shown-count");
  let here = null;
  let hereMarker = null;

  const applyDistance = () => {
    if (!here) return;
    const radius = Number(radiusSelect.value) || Infinity;
    const items = [...list.querySelectorAll("[data-centre-id]")];
    let shown = 0;
    items.forEach((item) => {
      const hasPos = item.dataset.lat !== undefined;
      const d = hasPos ? km(here, [Number(item.dataset.lat), Number(item.dataset.lng)]) : Infinity;
      item.dataset.distance = d;
      item.querySelector(".distance").textContent = hasPos ? `${d.toFixed(1)} km` : "";
      const visible = d <= radius || (!hasPos && radius === Infinity);
      item.hidden = !visible;
      const marker = markers.get(item.dataset.centreId);
      if (marker) visible ? marker.addTo(map) : marker.remove();
      if (visible) shown += 1;
    });
    items.sort((a, b) => Number(a.dataset.distance) - Number(b.dataset.distance)).forEach((item) => list.append(item));
    shownCount.textContent = radius === Infinity ? "sorted by distance" : `${shown} within ${radius} km`;
  };

  document.getElementById("locate-btn").addEventListener("click", () => {
    if (!navigator.geolocation) { status.textContent = "Your browser cannot share its location."; return; }
    status.textContent = "Finding you…";
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        here = [pos.coords.latitude, pos.coords.longitude];
        if (hereMarker) hereMarker.remove();
        hereMarker = L.circleMarker(here, { radius: 8, color: "#1e6fd9", fillOpacity: 0.8 }).addTo(map).bindPopup("You are here");
        radiusSelect.disabled = false;
        status.textContent = "Sorted by distance from you.";
        applyDistance();
        const nearest = list.querySelector("[data-lat]:not([hidden])");
        map.setView(here, 13);
        if (nearest) map.fitBounds(L.latLngBounds([here, [Number(nearest.dataset.lat), Number(nearest.dataset.lng)]]).pad(0.3));
      },
      () => { status.textContent = "Location not available (permission denied or no signal)."; },
      { enableHighAccuracy: false, timeout: 10000, maximumAge: 300000 },
    );
  });
  radiusSelect.addEventListener("change", applyDistance);
});
