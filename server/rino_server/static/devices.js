"use strict";
// 2.0: the Devices page, for Super Admins and Super Users.
let canEdit = false;
let offlineS = 150; // from the server: without a heartbeat for this long, a site is offline

/**
 * Makes one row of the table.
 *
 * @param {object} r The device.
 * @param {string[]} columns Which cells, in this order.
 * @returns {HTMLElement}
 */
function row(r, columns) {
  const on = r.last_seen && Date.now() / 1000 - r.last_seen < offlineS;
  const cells = {
    site: el("td", {}, el("b", {textContent: r.site_id}), el("div", {textContent: r.name || ""})),
    state: el(
      "td",
      {},
      el("span", {className: "dot " + (on ? "idle" : "off")}),
      on
        ? " Online"
        : r.last_seen
          ? " Offline since " + deviceTime(r.last_seen)
          : " Never connected",
    ),
    uptime: el(
      "td",
      {},
      uptimeBars(r.uptime),
      el("div", {
        className: "num",
        textContent: r.uptime ? r.uptime.pct + "%" : "Not measured yet",
      }),
    ),
    reboots: el("td", {className: "num", textContent: r.reboots}),
    settings: el(
      "td",
      {},
      ...r.sdrs.flatMap((s) =>
        s.channels.map((c) =>
          el("div", {className: "num", textContent: megahertz(c.frequency) + " MHz"}),
        ),
      ),
      r.config &&
        el("div", {
          className: ["failed", "changed at site"].includes(r.config.state) ? "warn" : "small",
          textContent: `Revision ${r.config.rev}: ${STATE_TEXT[r.config.state]}`,
        }),
    ),
    version: el("td", {textContent: r.version || ""}),
    address: el("td", {className: "num", textContent: r.address || ""}),
    open: el(
      "td",
      {},
      el("button", {
        textContent: canEdit && r.remote_ok ? "Open and change" : "Open",
        "aria-label": `Open ${r.site_id}`,
        onclick: () => openDevice(r.site_id, canEdit),
      }),
    ),
  };
  return el("tr", {}, ...columns.map((c) => cells[c]));
}

/** Loads the list and draws it. */
async function load() {
  const s = await api("/api/devices?days=30");
  canEdit = s.admin;
  offlineS = s.offline_s;
  $("offlinebox").hidden = !s.admin;
  // Not while somebody is typing a new value.
  if (document.activeElement !== $("om")) $("om").value = s.offline_s / 60;
  setTitle(s.brand, "Devices");
  addPages(s.pages);
  $("who").textContent = s.user;
  $("admin").hidden = !s.admin;
  $("intro").textContent =
    "Uptime is measured with a heartbeat every 15 seconds, over the last 30 days and only while this server was running. " +
    (canEdit
      ? "Open a receiver to change what it listens to."
      : "Only a Super Admin can change settings.");
  $("alerts").replaceChildren(
    ...(s.alerts.length ? s.alerts : ["No problems found."]).map((t) =>
      el("li", {textContent: t}),
    ),
  );
  const columns = [
    "site",
    "state",
    "uptime",
    "reboots",
    "settings",
    "version",
    ...(s.admin ? ["address"] : []),
    "open",
  ];
  const head = {
    site: "Site",
    state: "State",
    uptime: "Online, 30 days",
    reboots: "Reboots",
    settings: "Listening on",
    version: "Version",
    address: "Address",
    open: "",
  };
  $("devices").replaceChildren(
    el("thead", {}, el("tr", {}, ...columns.map((c) => el("th", {textContent: head[c]})))),
    el(
      "tbody",
      {},
      ...(s.devices.length
        ? s.devices.map((r) => row(r, columns))
        : [
            el(
              "tr",
              {},
              el("td", {
                colSpan: columns.length,
                textContent: "None yet. Install a client, and accept it on the Admin page",
              }),
            ),
          ]),
    ),
  );
}
onSubmit($("offline"), async (f) => {
  await api("/api/admin/settings", {offline_minutes: Number(f.elements.minutes.value)});
  $("om").blur();
  await load();
  return "Saved. Open maps change at once.";
});
// An address such as /devices#NORTH-01 opens that device.
load()
  .then(() => {
    if (location.hash.length > 1) openDevice(decodeURIComponent(location.hash.slice(1)), canEdit);
  })
  .catch((e) => {
    $("deviceresult").className = "result bad";
    $("deviceresult").textContent = e.message;
  });
setInterval(() => {
  if (!document.querySelector("dialog[open]")) load().catch(() => {});
}, 15000);
