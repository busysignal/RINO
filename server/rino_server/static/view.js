"use strict";
// 2.2: the map for visitors with the secret link. It shows which sites are online, roughly where they
// are, and what they hear now. The server sends nothing else to such a visitor: see maplink.py.

const pins = new Map(); // site id -> {marker, circle, words, look}
let map = null;

/**
 * Writes a frequency in MHz.
 *
 * @param {number} f Hz.
 */
const mhz = (f) => (f / 1e6).toFixed(4).replace(/0$/, "") + " MHz";

/**
 * Makes the words of a popup.
 *
 * @param {object} r The site, from viewer_state() in maplink.py.
 * @returns {HTMLElement}
 */
function words(r) {
  return el(
    "div",
    {className: "pop"},
    el("b", {textContent: r.name || r.site_id}),
    r.name && r.name !== r.site_id && el("div", {textContent: r.site_id}),
    ...(r.hears.length
      ? r.hears.map((h) =>
          el(
            "div",
            {className: "item"},
            el("div", {className: "big num", textContent: mhz(h.frequency)}),
            el("div", {textContent: "Receiving now"}),
          ),
        )
      : [el("div", {textContent: "Online, hears nothing now"})]),
  );
}

/**
 * Puts a new site on the map.
 *
 * @param {object} r The site.
 * @returns {object} Its pin.
 */
function newPin(r) {
  const at = [r.lat, r.lon],
    box = el("div", {className: "sitebox"});
  const marker = L.marker(at, {
    title: r.name || r.site_id,
    alt: r.name || r.site_id,
    icon: L.divIcon({
      className: "",
      iconSize: [20, 20],
      iconAnchor: [10, 10],
      popupAnchor: [0, -8],
      html: '<div class="bloom"></div><div class="pin"></div>',
    }),
  }).addTo(map);
  marker.bindPopup(box, {autoClose: false, closeOnClick: false, autoPan: false, minWidth: 150});
  return {marker, box, circle: L.circle(at, {radius: 0, interactive: false}), look: ""};
}

/**
 * Brings the map up to date.
 *
 * @param {object} s The answer of the server.
 */
function draw(s) {
  const online = new Set(s.receivers.map((r) => r.site_id));
  for (const [id, pin] of pins)
    if (!online.has(id)) {
      pin.marker.remove();
      pin.circle.remove();
      pins.delete(id);
    }
  for (const r of s.receivers) {
    if (!pins.has(r.site_id)) pins.set(r.site_id, newPin(r));
    const pin = pins.get(r.site_id),
      live = r.hears.length > 0,
      look = JSON.stringify([r.name, r.hears.map((h) => h.frequency)]);
    pin.marker.setLatLng([r.lat, r.lon]);
    pin.circle.setLatLng([r.lat, r.lon]);
    if (s.circle.show) {
      pin.circle.setRadius(s.circle.meters);
      pin.circle
        .setStyle({
          color: s.circle.color,
          weight: s.circle.width,
          opacity: 0.9,
          fillOpacity: s.circle.fill,
        })
        .addTo(map);
    } else pin.circle.remove();
    pin.marker.getElement().querySelector(".bloom").className = "bloom" + (live ? " live" : "");
    if (pin.look === look) continue;
    // A popup opens for a new signal and closes when the signal is over.
    pin.box.replaceChildren(words(r));
    if (live) pin.marker.openPopup();
    else if (pin.live) pin.marker.closePopup();
    if (pin.marker.isPopupOpen()) pin.marker.getPopup().update();
    pin.look = look;
    pin.live = live;
  }
}

/** Loads the state. The first time, this also makes the map. */
async function refresh() {
  const s = await api("/api/state");
  setTitle(s.brand);
  document.documentElement.style.setProperty("--bloom", s.bloom);
  document.body.classList.toggle("darkmap", s.map_style === "dark");
  if (!map) {
    map = L.map("map");
    L.tileLayer(s.tile_url, {
      maxZoom: 14, // the positions are rounded, so more would only mislead
      attribution: el("span", {textContent: s.tile_attribution}).innerHTML,
    }).addTo(map);
    const all = L.latLngBounds([]);
    for (const r of s.receivers)
      all.extend(L.latLng(r.lat, r.lon).toBounds(2 * (s.circle.show ? s.circle.meters : 3000)));
    if (s.receivers.length) map.fitBounds(all, {padding: [20, 20]});
    else map.setView([39, -96], 4);
  }
  draw(s);
}

// ---- the connection ----

let waiting = null;
/** Loads the state soon. Many changes at once lead to one request. */
function soon() {
  if (waiting === null)
    waiting = setTimeout(() => {
      waiting = null;
      refresh().catch(console.error);
    }, 700);
}

/** Follows the changes. The server says only that something changed, not what. */
function listen() {
  const es = new EventSource("/api/stream");
  es.addEventListener("hello", () => {
    refresh()
      .then(() => {
        $("link").textContent = "Live";
        $("link").className = "";
      })
      .catch(console.error);
  });
  es.addEventListener("change", soon);
  es.onerror = () => {
    $("link").textContent = "Connection lost, retrying";
    $("link").className = "lost";
    if (es.readyState === EventSource.CLOSED)
      setTimeout(() => refresh().then(listen, () => setTimeout(listen, 5000)), 3000);
  };
}

$("tologin").onclick = async () => {
  await api("/logout", {});
  location.href = "/";
};
setInterval(soon, 15000); // sites that went offline
listen();
