"use strict";
// The map page. State first, then the map, the side panel, and the connection to the server.
const LINGER_S = 10;
let offlineS = 150; // from the server: without a heartbeat for this long, a site is offline

const receivers = new Map(); // site id -> receiver
const txs = new Map(); // transmission id -> transmission
const pins = new Map(); // site id -> {marker, look}
let selected = null; // transmission opened in the list
let playing = null; // reception whose audio is loaded
let clockOffset = 0; // server time minus this computer's time
let map,
  circle = {show: false};
let admin = false; // Super Admin: may change receivers
let editor = false; // Super Admin or Super User: may flag, write notes and open devices
let notices = []; // changes of receivers' settings, newest first
let clicked = null; // the site whose dot was clicked: it glows
let locate = false; // location estimates are on
let area = null; // estimated area of the opened transmission: {id, key, data, layer}

const spots = new Map(); // 3.2: reception id -> its diamond on the map
let way = null; // 3.2: the way of the opened recording: {tx, key, layer}

// ---- numbers in words ----
const now = () => Date.now() / 1000 + clockOffset;
const mhz = (f) => (f / 1e6).toFixed(4).replace(/0$/, "") + " MHz";
const db = (v) => (v === null ? "" : Math.round(v) + " dB");
const secs = (s) =>
  s < 60 ? s.toFixed(1) + " s" : Math.floor(s / 60) + " min " + Math.floor(s % 60) + " s";
const gps = (r) =>
  `${Math.abs(r.lat).toFixed(5)} ${r.lat < 0 ? "S" : "N"}, ` +
  `${Math.abs(r.lon).toFixed(5)} ${r.lon < 0 ? "W" : "E"}`;
const when = (t) =>
  new Date(t * 1000).toLocaleString([], {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
const tone = (r) =>
  r.ctcss_measured === null
    ? "no tone"
    : r.ctcss_measured.toFixed(1) + " Hz tone" + (r.ctcss_ok ? "" : " (not the target)");
const length = (x) =>
  x.active ? Math.max(now() - x.start, 0) : x.end ? x.end - x.start : x.duration || 0;

// ---- map ------------------------------------------------------------------
// The map reports who heard a signal. Every site has the same dot and circle; only popups differ.

/**
 * Decides what a site's popup lists: the opened transmission if there is one. Otherwise everything
 * the site hears now, so 2 m and 70 cm appear together, and what ended a moment ago.
 *
 * @param {string} id Site ID.
 * @returns {{tx: object, rx: object}[]}
 */
function siteLook(id) {
  const mine = (t, test) =>
    t.receptions.filter((x) => x.site_id === id && test(x)).map((rx) => ({tx: t, rx}));
  const open = selected && txs.get(selected);
  const items = open ? mine(open, () => true) : [];
  if (!open) {
    for (const t of txs.values()) {
      if (t.active || now() - t.start < 3600)
        items.push(...mine(t, (x) => x.active || (x.end && now() - x.end < LINGER_S)));
    }
    items.sort((x, y) => y.rx.active - x.rx.active || y.rx.start - x.rx.start);
    // One line per frequency: the newest.
    const seen = new Set();
    for (let i = 0; i < items.length; i++) {
      if (seen.has(items[i].tx.frequency)) items.splice(i--, 1);
      else seen.add(items[i].tx.frequency);
    }
    items.sort((x, y) => x.tx.frequency - y.tx.frequency);
  }
  return items;
}

/**
 * Says whether a site belongs on the map: offline ones only if they were asked for (2.2).
 *
 * @param {object} r The receiver.
 */
function onMap(r) {
  return $("showoffline").checked || siteState(r.site_id) !== "off";
}

/**
 * Says how a site is doing.
 *
 * @param {string} id Site ID.
 * @returns {string} "live" while it receives, "idle", or "off".
 */
function siteState(id) {
  for (const t of txs.values())
    if (t.active && t.receptions.some((x) => x.site_id === id && x.active)) return "live";
  const r = receivers.get(id);
  return r && r.last_seen && now() - r.last_seen < offlineS ? "idle" : "off";
}

/**
 * Makes the words of a popup.
 *
 * @param {string} id Site ID.
 * @param {string} name Its name.
 * @param {{tx: object, rx: object}[]} items From siteLook().
 */
function popup(id, name, items) {
  return el(
    "div",
    {className: "pop"},
    el("b", {textContent: id}),
    name && name !== id ? el("div", {className: "dim", textContent: name}) : null,
    ...items.map(({tx, rx}) =>
      el(
        "div",
        {className: "item" + (rx.active ? "" : " done")},
        el("div", {className: "big num", textContent: mhz(tx.frequency)}),
        el("div", {textContent: tone(rx)}),
        el("div", {
          className: "num",
          textContent: `${db(rx.snr_max_db)} above noise, ${secs(length(rx))}`,
        }),
        el("div", {className: "dim", textContent: rx.active ? "Receiving now" : when(rx.start)}),
        rx.trusted ? null : el("div", {className: "warn", textContent: "Site not verified"}),
      ),
    ),
  );
}

/**
 * Brings dots, circles and popups up to date. Called twice a second, so it changes only what is
 * different.
 */
function drawMap() {
  if (!map) return; // news came before the first answer
  // Offline sites only if they were asked for. An opened transmission shows all sites that heard it,
  // also if they are offline now, were removed, or have moved.
  // 3.2: mobile receivers have no dot. What they recorded is shown by drawSpots().
  const places = new Map();
  for (const r of receivers.values())
    if (r.lat !== null && onMap(r)) places.set(r.site_id, [r.lat, r.lon, r.name]);
  const open = selected && txs.get(selected);
  if (open)
    for (const x of open.receptions)
      if (!x.mobile) places.set(x.site_id, [x.lat, x.lon, x.site_name]);

  for (const [id, pin] of pins)
    if (!places.has(id)) {
      pin.marker.remove();
      pin.circle.remove();
      pins.delete(id);
    }
  for (const [id, [lat, lon, name]] of places) {
    const items = siteLook(id);
    let pin = pins.get(id);
    if (!pin) {
      const marker = L.marker([lat, lon], {
        title: `${id} ${name}`,
        alt: `${id} ${name}`,
        icon: L.divIcon({
          className: "",
          iconSize: [20, 20],
          iconAnchor: [10, 10],
          popupAnchor: [0, -8],
          html: '<div class="bloom"></div><div class="pin"></div>',
        }),
      }).addTo(map);
      // The words change all the time. The button below them stays, or a click on it could get lost.
      const words = el("div", {}),
        box = el(
          "div",
          {},
          words,
          editor &&
            el("button", {
              className: "opendevice",
              textContent: admin ? "Open and change settings" : "Open device",
              onclick: () => openDevice(id, admin),
            }),
        );
      box.className = "sitebox";
      marker.bindPopup(box, {
        autoClose: false,
        closeOnClick: false,
        autoPan: false,
        minWidth: 170,
      });
      // With nothing heard, a click shows the site's name instead.
      marker.on("popupopen", () => {
        if (!siteLook(id).length) say(pins.get(id), siteCard(id), "card");
      });
      // Closed with its x: the site is no longer the clicked one. Later, because a click on the dot
      // also closes the popup first, and is handled below.
      marker.on("popupclose", () =>
        setTimeout(() => {
          if (clicked === id && !marker.isPopupOpen()) {
            clicked = null;
            bloom();
          }
        }, 0),
      );
      marker.on("click", () => {
        clicked = clicked === id ? null : id;
        if (clicked) marker.openPopup();
        else marker.closePopup();
        bloom();
      });
      pin = {marker, words, circle: L.circle([lat, lon], {radius: 0, interactive: false})};
      pins.set(id, pin);
    }
    pin.marker.setLatLng([lat, lon]);
    pin.circle.setLatLng([lat, lon]);
    if (circle.show) {
      pin.circle.setRadius(circle.meters);
      pin.circle
        .setStyle({
          color: circle.color,
          weight: circle.width,
          opacity: 0.9,
          fillOpacity: circle.fill,
        })
        .addTo(map);
    } else pin.circle.remove();
    const ids = items.map((x) => x.rx.id);
    if (ids.length) {
      say(pin, popup(id, name, items), ids.join() + items.map((x) => x.rx.active));
      // Open it only for something new, so that it can be closed.
      if (ids.some((x) => !(pin.shown || []).includes(x))) pin.marker.openPopup();
    } else if (pin.shown && pin.shown.length) {
      // The signal is over. A site that somebody clicked stays open and shows its name instead.
      if (clicked === id) say(pin, siteCard(id), "card");
      else pin.marker.closePopup();
    }
    pin.shown = ids;
  }
  drawSpots();
  bloom();
}

// ---- 3.2: recordings of mobile receivers ----
// The map shows where a recording was made, never where a car is. Only Super Admins and Super Users get them.

/**
 * Says how sure the place of a mobile recording is, or nothing if it is as good as it gets.
 *
 * @param {object} r The reception.
 */
function placeText(r) {
  return {
    old: "The GPS was lost: this is the last place that was known",
    typed: "Without a GPS: this position was entered by hand",
    none: "No place: the GPS had not found its position yet",
  }[r.place];
}

/** Draws one orange diamond for each mobile recording in the list beside the map. */
function drawSpots() {
  const want = new Map();
  for (const t of txs.values()) {
    // The list goes back without an end. Without a filter, the map shows the last 24 hours.
    const shown =
      t.id === selected || (visible(t) && (filtered() || t.active || now() - t.start < 86400));
    if (shown)
      for (const r of t.receptions) if (r.mobile && r.lat !== null) want.set(r.id, [t, r]);
  }
  for (const [id, spot] of spots)
    if (!want.has(id)) {
      spot.remove();
      spots.delete(id);
    }
  for (const [id, [t, r]] of want) {
    let spot = spots.get(id);
    if (!spot) {
      const label = `${r.site_id}, ${mhz(t.frequency)}, ${when(r.start)}`;
      spot = L.marker([r.lat, r.lon], {
        title: label,
        alt: `Mobile recording: ${label}`,
        icon: L.divIcon({
          className: "",
          iconSize: [20, 20],
          iconAnchor: [10, 10],
          html: '<div class="spot"></div>',
        }),
      }).addTo(map);
      spot.on("click", () => {
        if (selected !== t.id) select(t.id);
        else showMap();
      });
      spots.set(id, spot);
    }
    const at = spot.getLatLng();
    if (at.lat !== r.lat || at.lng !== r.lon) spot.setLatLng([r.lat, r.lon]);
    const mark = spot.getElement() && spot.getElement().firstElementChild;
    if (mark)
      mark.className =
        "spot" +
        (r.active ? " live" : "") +
        (r.place === "gps" ? "" : " unsure") +
        (selected && t.id !== selected ? " other" : "");
  }
}

/** Fetches the ways of the opened recording, and again while they grow. */
async function updateWay() {
  const t = selected && txs.get(selected);
  const mine = t ? t.receptions.filter((r) => r.mobile && r.points > 1) : [];
  if (way && (!mine.length || way.tx !== t.id)) {
    if (way.layer) way.layer.remove();
    way = null;
  }
  if (!mine.length) return;
  const key = JSON.stringify(mine.map((r) => [r.id, r.points]));
  if (way && way.key === key) return;
  const me = (way = {tx: t.id, key, layer: way && way.layer});
  try {
    const got = await Promise.all(mine.map((r) => api(`/api/reception/${r.id}/path`)));
    if (way !== me) return; // another one was opened, or it grew meanwhile
    const layer = L.layerGroup(got.flatMap((g) => drawWay(g.points)));
    if (me.layer) me.layer.remove();
    me.layer = layer.addTo(map);
  } catch (e) {
    console.error(e);
  }
}

/**
 * Turns a way into a line with a point for each reading: the stronger the signal, the bigger and darker.
 *
 * @param {number[][]} points Time, latitude, longitude, dB above noise, and age of the GPS reading.
 */
function drawWay(points) {
  const levels = points.map((p) => p[3]).filter((v) => v !== null);
  const low = Math.min(...levels),
    span = Math.max(Math.max(...levels) - low, 1);
  return [
    L.polyline(
      points.map((p) => [p[1], p[2]]),
      {color: "#7a2e00", weight: 2, opacity: 0.7, pane: "way", interactive: false},
    ),
    ...points.map(([t, lat, lon, snr, age]) => {
      const strong = snr === null ? 0 : (snr - low) / span,
        old = age !== null && age > 10;
      return L.circleMarker([lat, lon], {
        pane: "way",
        radius: 3 + 4 * strong,
        color: "#7a2e00",
        weight: 1,
        fillColor: `hsl(${38 - 20 * strong} 100% ${78 - 38 * strong}%)`,
        fillOpacity: old ? 0 : 0.95,
      }).bindTooltip(
        el("span", {
          textContent:
            `${new Date(t * 1000).toLocaleTimeString()}: ` +
            (snr === null ? "signal not measured" : `${db(snr)} above noise`) +
            (old ? `. GPS lost, place ${Math.round(age)} s old` : ""),
        }),
      );
    }),
  ];
}

/**
 * Puts new words into a popup. Its size is worked out again only when something was added or
 * removed.
 *
 * @param {object} pin From pins.
 * @param {Node} content
 * @param {string} look Changes when lines are added or removed.
 */
function say(pin, content, look) {
  pin.words.replaceChildren(content);
  if (pin.look !== look && pin.marker.isPopupOpen()) pin.marker.getPopup().update();
  pin.look = look;
}

// ---- 2.0: bloom ----
/**
 * Dots glow in orange while their site receives, and in light blue when they were clicked. The
 * idea is the bloom effect of map viewers: light that adds up. It is the same for every site: it
 * says that a site hears something, not how strongly. Its strength is [map] bloom in server.conf.
 */
function bloom() {
  for (const [id, pin] of pins) {
    const dot = pin.marker.getElement() && pin.marker.getElement().querySelector(".bloom");
    // Offline sites, if they are shown at all, are gray.
    if (dot) dot.nextElementSibling.classList.toggle("off", siteState(id) === "off");
    if (dot)
      dot.className =
        "bloom" + (siteState(id) === "live" ? " live" : "") + (clicked === id ? " clicked" : "");
    // Only the clicked site offers its button. Otherwise popups that open by themselves would cover more of the map.
    pin.words.parentElement.classList.toggle("clicked", clicked === id);
    // Its popup lies above the others, or one of them could cover the button.
    const box = pin.marker.getPopup().getElement();
    if (box) box.style.zIndex = clicked === id ? 1000 : "";
  }
}

/**
 * Makes the words for a site that hears nothing now.
 *
 * @param {string} id Site ID.
 */
function siteCard(id) {
  const r = receivers.get(id);
  return el(
    "div",
    {className: "pop"},
    el("b", {textContent: r && r.name ? r.name : id}),
    r && r.name ? el("div", {className: "dim", textContent: id}) : null,
    el("div", {className: "dim", textContent: r ? status(r)[1] : "Removed"}),
    r && el("div", {className: "num", textContent: gps(r)}),
    ...notices
      .filter((n) => n.site_id === id)
      .slice(0, 1)
      .map((n) => el("div", {className: "small", textContent: noticeText(n)})),
  );
}

// ---- 2.0: changes of receivers' settings, beside the map ----
/**
 * Describes a change of settings in one line.
 *
 * @param {object} n From state().notices.
 */
function noticeText(n) {
  const what =
    {
      confirmed: "Changed and confirmed",
      failed: "Change failed, earlier settings kept",
      "changed at site": "Changed at the site",
    }[n.state] || "Change under way";
  return `${what} ${when(n.state_at)}: ${n.summary}`;
}
/** Draws the list of changes beside the map. */
function drawNotices() {
  $("changes").hidden = !notices.length;
  $("notices").replaceChildren(
    ...notices
      .slice(0, 6)
      .map((n) =>
        el(
          "li",
          {className: n.state === "confirmed" ? "" : "open"},
          el("b", {textContent: n.site_id + (n.frequencies ? ": frequencies" : ": settings")}),
          el("div", {textContent: noticeText(n)}),
        ),
      ),
  );
}

/** Moves the map so that all sites are visible. */
function fit() {
  const known = [...receivers.values()].filter((r) => r.lat !== null);
  const sites = known.some(onMap) ? known.filter(onMap) : known;
  const all = L.latLngBounds([]);
  for (const r of sites)
    all.extend(L.latLng(r.lat, r.lon).toBounds(2 * (circle.show ? circle.meters : 3000)));
  if (sites.length) map.fitBounds(all, {padding: [20, 20]});
  else map.setView([39, -96], 4);
}

// ---- estimated area -------------------------------------------------------

/** Removes the estimated area from the map. */
function clearArea() {
  if (area && area.layer) area.layer.remove();
  area = null;
}

/** Fetches the area for the opened transmission, and again when its reports change. */
async function updateArea() {
  const t = selected && txs.get(selected);
  if (!t || !locate) {
    clearArea();
    return;
  }
  const key = JSON.stringify([
    t.id,
    t.active,
    t.silent,
    t.receptions.map((r) => [r.id, r.active, r.snr_avg_db]),
  ]);
  if (area && area.key === key) return;
  clearArea();
  const mine = (area = {id: t.id, key, data: null, layer: null});
  if (t.active) return;
  try {
    mine.data = await api(`/api/transmission/${t.id}/location`);
  } catch (e) {
    mine.data = {reason: e.message};
  }
  if (area !== mine) return; // another one was opened meanwhile
  if (mine.data.rows) mine.layer = drawArea(mine.data).addTo(map);
  drawLog();
}

/**
 * Turns the answer into a layer for the map.
 *
 * @param {object} a The answer of /api/transmission/ID/location. Rows of 0, 1 and 2, north first.
 */
function drawArea(a) {
  const c = el("canvas", {width: a.rows[0].length, height: a.rows.length}),
    g = c.getContext("2d");
  g.fillStyle = getComputedStyle(document.documentElement).getPropertyValue("--search-area");
  a.rows.forEach((row, y) =>
    [...row].forEach((v, x) => {
      if (v !== "0") {
        g.globalAlpha = v === "2" ? 0.5 : 0.25;
        g.fillRect(x, y, 1, 1);
      }
    }),
  );
  return L.imageOverlay(
    c.toDataURL(),
    [
      [a.south, a.west],
      [a.north, a.east],
    ],
    {pane: "area", alt: "Estimated area"},
  );
}

/**
 * Describes the estimated area, and what it cannot say.
 *
 * @param {object} t The opened transmission.
 */
function areaText(t) {
  if (!locate) return null;
  const a = area && area.id === t.id ? area.data : null;
  if (t.active)
    return el("p", {
      className: "area",
      textContent: "Estimated area: shown when the transmission ends.",
    });
  if (!a) return el("p", {className: "area", textContent: "Estimated area: calculating."});
  const left = a.left_out && a.left_out.length ? ` Not used: ${a.left_out.join("; ")}.` : "";
  if (!a.rows)
    return el("p", {className: "area", textContent: `No estimated area: ${a.reason}.${left}`});
  const size = (v) => (v < 10 ? v.toFixed(1) : Math.round(v)) + " sq mi";
  return el(
    "div",
    {className: "area"},
    el("b", {textContent: "Estimated area of the transmitter"}),
    el("div", {}, el("i", {className: "key likely"}), `50% likely: within ${size(a.area50)}`),
    el("div", {}, el("i", {className: "key possible"}), `90% likely: within ${size(a.area90)}`),
    el("div", {
      textContent:
        `From ${a.heard} sites that heard it` +
        (t.silent.length ? `. Listening, but heard nothing: ${t.silent.join(", ")}` : "") +
        "." +
        left,
    }),
    el("p", {
      className: "small",
      textContent:
        "This is a search area, not a position. It assumes one transmitter that did not move, " +
        "similar antennas at all sites, and typical terrain. It says nothing about who was transmitting.",
    }),
    el("button", {
      textContent: "Zoom to area",
      onclick: () => {
        for (const p of pins.values()) p.marker.closePopup();
        showMap();
        map.fitBounds(
          [
            [a.south, a.west],
            [a.north, a.east],
          ],
          {paddingTopLeft: [20, 20], paddingBottomRight: [20, 20 + covered()]},
        );
      },
    }),
  );
}

// ---- side panel -----------------------------------------------------------

/**
 * Says what a site does, or what is wrong with it.
 *
 * @param {object} r The receiver.
 * @returns {[boolean, string]} Whether there is a problem, and the text.
 */
function status(r) {
  if (!r.last_seen) return [true, "Never connected"];
  if (r.mobile && now() - r.last_seen >= offlineS)
    return [false, "Switched off since " + when(r.last_seen)];
  if (now() - r.last_seen >= offlineS) return [true, "Offline since " + when(r.last_seen)];
  const bad = r.sdrs.filter((s) => s.error).map((s) => `${s.name}: ${s.error}`);
  if (r.status !== "approved")
    bad.unshift(
      "Not verified: " + (r.reason || "position waiting for approval on the Admin page"),
    );
  if (r.health.clock_synced === false) bad.push("clock is not synchronized");
  if (Math.abs(r.clock_error) > 2)
    bad.push(`clock is off by ${Math.abs(r.clock_error).toFixed(0)} s`);
  if (bad.length) return [true, bad.join("; ")];
  return [false, r.sdrs.flatMap((s) => s.channels.map((c) => mhz(c.frequency))).join(", ")];
}

/** Draws the list of sites: name and ID one above the other, those that are online first. */
function drawReceivers() {
  const kind = new Map([...receivers.keys()].map((id) => [id, siteState(id)]));
  const sorted = [...receivers.values()].sort(
    (a, b) => (kind.get(a.site_id) === "off") - (kind.get(b.site_id) === "off"),
  );
  const items = sorted.map((r) => {
    const [problem, text] = status(r),
      shown = r.lat !== null && onMap(r);
    return el(
      "li",
      {},
      el(
        "button",
        {
          title: r.mobile
            ? "Mobile: the map shows its recordings, not where it is"
            : shown
              ? "Show on the map"
              : "Not on the map while it is offline",
          onclick: () => {
            if (!shown) return;
            clicked = r.site_id;
            goTo(r.lat, r.lon, Math.max(map.getZoom(), 11));
            showMap();
          },
        },
        el("span", {className: "bullet " + kind.get(r.site_id)}),
        el("span", {className: "sitename", textContent: r.name || r.site_id}),
        el("span", {className: "detail", textContent: r.site_id}),
        el("span", {className: "detail" + (problem ? " problem" : ""), textContent: text}),
        r.lat !== null && el("span", {className: "detail num", textContent: gps(r)}),
        r.mobile && el("span", {className: "detail", textContent: "Mobile"}),
      ),
    );
  });
  $("receivers").replaceChildren(
    ...(items.length
      ? items
      : [
          el("li", {
            className: "empty",
            textContent: "None yet. Install a client, and accept it on the Admin page",
          }),
        ]),
  );
  summary();
}

// ---- 2.2: which days and times ----

/**
 * Computes the chosen days, in the time zone of this browser.
 *
 * @returns {[?number, ?number]} From and to in Unix seconds. Null means without a limit.
 */
function chosenDays() {
  const day = (back) => {
    const d = new Date();
    return new Date(d.getFullYear(), d.getMonth(), d.getDate() - back).getTime() / 1000;
  };
  const picked = (id, more) => {
    if (!$(id).value) return null;
    const [y, m, d] = $(id).value.split("-").map(Number);
    return new Date(y, m - 1, d + more).getTime() / 1000;
  };
  const kind = $("days").value;
  if (kind === "dates") return [picked("from", 0), picked("to", 1)];
  if (kind === "0") return [day(0), null];
  if (kind === "1") return [day(1), day(0)];
  return kind ? [day(Number(kind) - 1), null] : [null, null];
}

/**
 * Reads the chosen times of day.
 *
 * @returns {?[number, number]} First and last minute of the day, or null for any time.
 */
function chosenTimes() {
  if ($("times").value !== "choose" || !$("after").value || !$("before").value) return null;
  return ["after", "before"].map((id) => {
    const [h, m] = $(id).value.split(":").map(Number);
    return h * 60 + m;
  });
}

/**
 * Says whether a moment lies within the chosen days and times. The server does the same in
 * history().
 *
 * @param {number} start Unix seconds.
 */
function inTime(start) {
  const [from, to] = chosenDays(),
    times = chosenTimes();
  if ((from !== null && start < from) || (to !== null && start >= to)) return false;
  if (!times) return true;
  const d = new Date(start * 1000),
    minute = d.getHours() * 60 + d.getMinutes(),
    [first, last] = times;
  // From 22:00 to 06:00 goes across midnight.
  return first <= last ? minute >= first && minute <= last : minute >= first || minute <= last;
}

/** Shows the fields that belong to the choice, and loads what fits. */
function filterChanged() {
  $("dates").hidden = $("days").value !== "dates";
  $("clock").hidden = $("times").value !== "choose";
  $("nofilter").hidden = !filtered();
  drawLog();
  older(true).catch(console.error);
}

/** Says whether anything is filtered at all. */
function filtered() {
  return Boolean($("days").value || $("times").value || $("freq").value || $("flagged").checked);
}

/**
 * Says whether the filters let a transmission through.
 *
 * @param {object} t
 */
function visible(t) {
  return (
    (!$("freq").value || t.frequency === Number($("freq").value)) &&
    (!$("flagged").checked || t.flagged) &&
    inTime(t.start)
  );
}

/**
 * Draws the opened transmission: who heard it, recordings, doubts, area, note and flag.
 *
 * @param {object} t
 */
function details(t) {
  const rows = t.receptions.map((r) =>
    el(
      "tr",
      {},
      el("td", {textContent: r.site_id, title: r.site_name || ""}),
      el("td", {className: "num", textContent: db(r.snr_max_db)}),
      el("td", {
        className: "num",
        textContent: r.ctcss_measured === null ? "none" : r.ctcss_measured.toFixed(1),
      }),
      el("td", {
        className: "num",
        textContent: r.offset_hz === null ? "" : Math.round(r.offset_hz),
      }),
      el(
        "td",
        {},
        ...(r.iq_bytes
          ? [
              r.iq_bytes <= 80e6 &&
                el("button", {
                  textContent: "Listen",
                  onclick: () => {
                    playing = r.id;
                    drawLog();
                  },
                }),
              " ",
              el("a", {
                href: `/api/reception/${r.id}/iq`,
                textContent: "IQ",
                title: `${(r.iq_bytes / 1e6).toFixed(1)} MB, SigMF format`,
              }),
            ]
          : [
              el("span", {
                className: "dim",
                textContent: r.active
                  ? "recording"
                  : {
                      deleted: "deleted",
                      missing: "missing",
                      held: "not uploaded: daily limit of the site",
                    }[r.iq_state] || "no file",
              }),
            ]),
      ),
    ),
  );
  const note = el("input", {
    value: t.note,
    placeholder: "Note",
    maxLength: 2000,
    "aria-label": "Note",
  });
  const save = () =>
    api(`/api/transmission/${t.id}`, {note: note.value}).catch((e) => alert(e.message));
  note.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      save();
      note.blur();
    }
  });
  return el(
    "div",
    {className: "body"},
    el(
      "table",
      {},
      el(
        "thead",
        {},
        el(
          "tr",
          {},
          ...["Site", "Signal", "Tone Hz", "Offset Hz", "Recording"].map((h) =>
            el("th", {textContent: h}),
          ),
        ),
      ),
      el("tbody", {}, ...rows),
    ),
    ...t.doubts.map((d) => el("p", {className: "warn", textContent: d})),
    t.grouping === "tentative" &&
      el("p", {
        className: "small",
        textContent:
          "Grouped by time and frequency. Two stations transmitting together can look like one.",
      }),
    t.unknown.length > 0 &&
      el("p", {
        className: "small",
        textContent: `Not known whether they were listening: ${t.unknown.join(", ")}.`,
      }),
    ...t.receptions
      .filter((r) => r.mobile)
      .map((r) =>
        el("p", {
          className: "small",
          textContent:
            `${r.site_id} is mobile. ` +
            (placeText(r) ||
              (r.points > 1
                ? "The diamond marks where the signal was strongest. The line is the way during the recording: big and dark points are strong."
                : "The diamond marks where it was recorded")) +
            (r.lat === null ? "." : ` (${gps(r)}).`),
        }),
      ),
    areaText(t),
    playing &&
      t.receptions.some((r) => r.id === playing) &&
      el("audio", {controls: true, autoplay: true, src: `/api/reception/${playing}/audio.wav`}),
    !editor && t.note ? el("p", {className: "area", textContent: `Note: ${t.note}`}) : null,
    editor &&
      el(
        "div",
        {className: "note"},
        note,
        el("button", {textContent: "Save", onclick: save}),
        el("button", {
          className: "toggle",
          textContent: t.flagged ? "Remove flag" : "Flag as possible Interference",
          onclick: () =>
            api(`/api/transmission/${t.id}`, {flagged: !t.flagged}).catch((e) => alert(e.message)),
        }),
      ),
  );
}

/**
 * Everything that a row of the list shows. A row is drawn again only if this has changed.
 *
 * @param {object} t
 */
const sig = (t) =>
  JSON.stringify([
    t.active,
    t.flagged,
    t.note,
    t.start,
    t.end,
    t.id === selected,
    t.id === selected && playing,
    t.receptions.map((r) => [
      r.id,
      r.active,
      r.snr_max_db,
      r.iq_bytes,
      r.ctcss_measured,
      r.iq_state,
      r.trusted,
      r.place,
      r.lat,
      r.points > 1,
    ]),
    t.doubts,
    t.silent,
    t.unknown,
    t.id === selected && area && area.id === t.id && area.data,
  ]);

/** Draws the list of transmissions. Rows in which somebody types or listens are left alone. */
function drawLog() {
  const list = [...txs.values()].filter(visible).sort((a, b) => b.start - a.start);
  const old = new Map([...$("log").children].map((li) => [li.dataset.id, li]));
  const items = list.map((t) => {
    const was = old.get(String(t.id)),
      s = sig(t);
    if (was && was.dataset.sig === s) return was;
    const li = el(
      "li",
      {className: (t.active ? "active " : "") + (t.id === selected ? "selected" : "")},
      el(
        "button",
        {
          className: "head",
          onclick: () => select(t.id),
          "aria-expanded": String(t.id === selected),
        },
        el(
          "span",
          {},
          el("span", {className: "freq num", textContent: mhz(t.frequency)}),
          " ",
          t.flagged ? el("span", {className: "flag", textContent: "Flagged"}) : null,
          t.doubts.length
            ? el("span", {className: "flag", textContent: " Uncertain", title: t.doubts.join(" ")})
            : null,
        ),
        el("span", {
          className: "dur num",
          textContent: t.active ? "Live " + secs(length(t)) : secs(length(t)),
        }),
        el("span", {
          className: "sites",
          textContent:
            `${when(t.start)}, heard by ` +
            [...new Set(t.receptions.map((r) => r.site_id))].join(", ") +
            (t.note ? `. ${t.note}` : ""),
        }),
      ),
      t.id === selected && details(t),
    );
    li.dataset.id = t.id;
    li.dataset.sig = s;
    li.dataset.playing = playing || "";
    const busy =
      was &&
      t.id === selected &&
      was.querySelector(".body") &&
      was.dataset.playing === li.dataset.playing &&
      ((was.contains(document.activeElement) && document.activeElement.tagName === "INPUT") ||
        (was.querySelector("audio") && !was.querySelector("audio").paused));
    if (!busy) return li;
    // The note is being typed or the audio is playing: update only the rest of the row.
    for (const part of [".head", "table", ".area", ".toggle"])
      if (was.querySelector(part)) was.querySelector(part).replaceWith(li.querySelector(part));
    was.className = li.className;
    was.dataset.sig = s;
    return was;
  });
  // Move rows only when the order changed: moving one would interrupt typing or audio.
  const cur = [...$("log").children];
  if (!items.length) {
    $("log").replaceChildren(
      el("li", {
        className: "empty",
        textContent: filtered()
          ? "Nothing fits what you have chosen above."
          : "Nothing heard yet. Signals appear here as they are received.",
      }),
    );
  } else {
    const keep = new Set(items);
    for (const c of cur) if (!keep.has(c)) c.remove();
    items.forEach((li, i) => {
      if ($("log").children[i] !== li) $("log").insertBefore(li, $("log").children[i] || null);
    });
  }
}

/**
 * Opens a transmission, or closes it if it is open.
 *
 * @param {?number} id
 */
function select(id) {
  selected = selected === id ? null : id;
  playing = null;
  if (selected) {
    for (const p of pins.values()) {
      p.marker.closePopup();
      p.shown = [];
    }
    const pts = txs
      .get(selected)
      .receptions.filter((r) => r.lat !== null)
      .map((r) => [r.lat, r.lon]);
    showMap();
    if (!pts.length) {
      // 3.2: a mobile recording without a place
    } else if (SHEET.matches)
      map.fitBounds(pts, {
        paddingTopLeft: [50, 90],
        paddingBottomRight: [50, 20 + covered()],
        maxZoom: 12,
      });
    else if (!pts.every((p) => map.getBounds().contains(p)))
      map.fitBounds(pts, {padding: [90, 90], maxZoom: 12});
  }
  draw();
  if (selected && SHEET.matches) {
    const li = $("log").querySelector("li.selected");
    if (li) li.scrollIntoView({block: "start"});
  }
}

/**
 * Moves the map to a place, to the middle of what a sheet on a phone leaves free.
 *
 * @param {number} lat
 * @param {number} lon
 * @param {number} zoom
 */
function goTo(lat, lon, zoom) {
  const middle = map.project([lat, lon], zoom).add([0, covered() / 2]);
  map.setView(map.unproject(middle, zoom), zoom);
}

/** Offers every known frequency in the filter. */
function drawFreqs() {
  const want = new Set([...txs.values()].map((t) => t.frequency));
  for (const r of receivers.values())
    for (const s of r.sdrs) for (const c of s.channels) want.add(c.frequency);
  const have = new Set([...$("freq").options].map((o) => Number(o.value)));
  for (const f of [...want].sort((a, b) => a - b))
    if (!have.has(f)) $("freq").add(new Option(mhz(f), f));
}

/** Draws everything. */
function draw() {
  $("live").hidden = !selected;
  updateArea();
  updateWay();
  drawFreqs();
  drawReceivers();
  drawNotices();
  drawLog();
  drawMap();
}

/** Twice a second: counts the seconds of live signals. */
function tick() {
  for (const li of $("log").querySelectorAll("li.active")) {
    const t = txs.get(Number(li.dataset.id));
    if (t && t.active) li.querySelector(".dur").textContent = "Live " + secs(length(t));
  }
  drawMap();
}

// ---- data -----------------------------------------------------------------

/** Loads everything from the server. The first time, this also makes the map. */
async function refresh() {
  const s = await api("/api/state");
  clockOffset = s.time - Date.now() / 1000;
  circle = s.circle;
  admin = s.admin;
  editor = s.editor;
  notices = s.notices;
  $("admin").hidden = !admin;
  $("devices").hidden = !editor;
  $("account").hidden = s.shared;
  document.documentElement.style.setProperty("--bloom", s.bloom);
  locate = s.locate;
  offlineS = s.offline_s;
  document.body.classList.toggle("darkmap", s.map_style === "dark");
  setTitle(s.brand);
  addPages(s.pages);
  $("who").textContent = s.user || "";
  receivers.clear();
  for (const r of s.receivers) receivers.set(r.site_id, r);
  for (const t of txs.values()) t.active = 0; // the new list says what is live now
  for (const t of s.transmissions) txs.set(t.id, t);
  if (!map) {
    map = L.map("map");
    map.createPane("area").style.zIndex = 300; // above the streets, below the circles
    map.createPane("way").style.zIndex = 450; // 3.2: above the circles, below dots and diamonds
    L.tileLayer(s.tile_url, {
      maxZoom: 19,
      attribution: el("span", {textContent: s.tile_attribution}).innerHTML,
    }).addTo(map);
    fit();
    $("more").hidden = s.transmissions.length < 200;
  }
  draw();
}

/** Follows the changes that the server sends. */
function listen() {
  const es = new EventSource("/api/stream");
  // On every (re)connection, fetch everything: events may have been missed.
  es.addEventListener("hello", () => {
    refresh()
      .then(() => {
        $("link").textContent = "Live";
        $("link").className = "";
      })
      .catch(console.error);
  });
  es.addEventListener("settings", () => refresh().catch(console.error)); // changed on the Admin page
  // A Super Admin cleared the list, or brought it back.
  es.addEventListener("cleared", () => {
    selected = null;
    playing = null;
    txs.clear();
    refresh().catch(console.error);
  });
  es.addEventListener("tx", (e) => {
    const t = JSON.parse(e.data);
    txs.set(t.id, t);
    draw();
  });
  es.addEventListener("receivers", (e) => {
    const first = ![...receivers.values()].some((r) => r.lat !== null);
    receivers.clear();
    for (const r of JSON.parse(e.data)) receivers.set(r.site_id, r);
    if (first && map) fit();
    draw();
  });
  es.onerror = () => {
    $("link").textContent = "Connection lost, retrying";
    $("link").className = "lost";
    if (es.readyState === EventSource.CLOSED)
      setTimeout(() => api("/api/state").then(listen, () => setTimeout(listen, 5000)), 3000);
  };
}

/**
 * Loads older transmissions.
 *
 * @param {boolean} reset Start from the newest, after a filter was changed.
 */
async function older(reset) {
  const shown = [...txs.values()].filter(visible);
  const q = new URLSearchParams();
  if (!reset && shown.length) q.set("before", Math.min(...shown.map((t) => t.start)));
  if ($("freq").value) q.set("frequency", $("freq").value);
  if ($("flagged").checked) q.set("flagged", "1");
  const [from, to] = chosenDays(),
    times = chosenTimes();
  if (from !== null) q.set("from", from);
  if (to !== null) q.set("to", to);
  if (times) {
    q.set("minutes", times.join("-"));
    q.set("zone", Intl.DateTimeFormat().resolvedOptions().timeZone || "");
    q.set("offset", -new Date().getTimezoneOffset());
  }
  const got = await api("/api/history?" + q);
  for (const t of got) txs.set(t.id, t);
  $("more").hidden = got.length < 100;
  draw();
}

// ---- 2.2: the panel can be made wider or narrower, or folded away ----

const PANEL_WIDTH = 390,
  PANEL_MIN = 320,
  PANEL_SNAP = 200; // dragged to less than this, it closes

/**
 * Reads something that this browser remembers.
 *
 * @param {string} name
 * @returns {string} Nothing if it was never kept, or cannot be read.
 */
function kept(name) {
  try {
    return localStorage.getItem("rino-" + name) || "";
  } catch {
    return "";
  }
}

/**
 * Lets this browser remember something.
 *
 * @param {string} name
 * @param {string|number} value
 */
function keep(name, value) {
  try {
    localStorage.setItem("rino-" + name, String(value));
  } catch {
    /* a private window: then it counts only until the page closes */
  }
}

/**
 * Sets the width of the panel.
 *
 * @param {number} wanted Pixels.
 * @param {boolean} remember Whether the user chose it.
 */
function setWidth(wanted, remember) {
  const width = Math.round(Math.max(PANEL_MIN, Math.min(wanted, innerWidth * 0.75)));
  $("panel").style.setProperty("--panel-width", width + "px");
  $("grip").setAttribute("aria-valuenow", width);
  if (remember) keep("panel-width", width);
  if (map) map.invalidateSize({pan: false});
}

/**
 * Folds the panel away, or brings it back.
 *
 * @param {boolean} closed
 */
function fold(closed) {
  document.body.classList.toggle("folded", closed);
  $("fold").textContent = closed ? "\u25C0" : "\u25B6";
  $("fold").title = closed ? "Show the panel" : "Hide the panel";
  $("fold").setAttribute("aria-label", $("fold").title);
  $("fold").setAttribute("aria-expanded", String(!closed));
  keep("panel-closed", closed ? "1" : "");
  if (map) map.invalidateSize({pan: false});
}

$("fold").onclick = () => fold(!document.body.classList.contains("folded"));
$("grip").onpointerdown = (down) => {
  if (SHEET.matches) return; // on a phone, sheet.js moves it up and down
  const before = $("panel").offsetWidth;
  $("grip").setPointerCapture(down.pointerId);
  document.body.classList.add("dragging");
  $("grip").onpointermove = (e) => {
    const width = innerWidth - e.clientX;
    if (width < PANEL_SNAP) {
      // Opened again, it has the width that it had before.
      if (!document.body.classList.contains("folded")) {
        fold(true);
        setWidth(before, true);
      }
    } else {
      if (document.body.classList.contains("folded")) fold(false);
      setWidth(width, true);
    }
  };
};
$("grip").onpointerup = $("grip").onpointercancel = () => {
  $("grip").onpointermove = null;
  document.body.classList.remove("dragging");
};
$("grip").ondblclick = () => {
  if (!SHEET.matches) setWidth(PANEL_WIDTH, true);
};
$("grip").onkeydown = (e) => {
  const step = {ArrowLeft: 30, ArrowRight: -30}[e.key];
  if (!step || SHEET.matches) return;
  e.preventDefault();
  setWidth($("panel").offsetWidth + step, true);
};
setWidth(Number(kept("panel-width")) || PANEL_WIDTH, false);
fold(kept("panel-closed") === "1");

// ---- start ----
$("live").onclick = () => select(selected);
$("more").onclick = () => older(false);
for (const id of ["freq", "flagged", "days", "times", "from", "to", "after", "before"])
  $(id).onchange = filterChanged;
$("nofilter").onclick = () => {
  for (const id of ["freq", "days", "times"]) $(id).value = "";
  $("flagged").checked = false;
  filterChanged();
};
$("showoffline").checked = kept("offline") === "1";
$("showoffline").onchange = () => {
  keep("offline", $("showoffline").checked ? "1" : "");
  drawReceivers();
  drawMap();
};
setInterval(() => {
  if (map) tick();
}, 500);
setInterval(drawReceivers, 10000);
listen();
