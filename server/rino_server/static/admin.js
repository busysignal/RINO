"use strict";
// The Admin page: users, receivers, shared password, settings, health and log.
let state = null;
/**
 * Writes a time in words of the browser's language.
 *
 * @param {?number} t Unix seconds.
 */
const when = (t) =>
  t ? new Date(t * 1000).toLocaleString([], {dateStyle: "medium", timeStyle: "short"}) : "Never";

/**
 * Changes a user, shows the result, and loads the page again.
 *
 * @param {string} action See admin_user() in accounts.py.
 * @param {string} name
 * @param {object} [extra] What else to send.
 * @param {string} [done] What to say when it worked.
 */
async function userAction(action, name, extra = {}, done = "Saved.") {
  const out = $("userresult");
  out.className = "result";
  out.textContent = "";
  try {
    await api("/api/admin/user", {action, name, ...extra});
    out.className = "result good";
    out.textContent = `${name}: ${done}`;
  } catch (e) {
    out.className = "result bad";
    out.textContent = e.message;
  }
  await load();
}

// ---- receivers and health ----

/**
 * Writes a position.
 *
 * @param {object} r Anything with lat and lon.
 */
const place = (r) => (r.lat === null ? "None" : `${r.lat.toFixed(5)}, ${r.lon.toFixed(5)}`);
const STATUS = {
  approved: "Approved",
  pending: "Waiting for approval",
  moved: "Position changed",
  quarantined: "Quarantined",
};

/**
 * Changes a receiver, shows the result, and loads the lists again.
 *
 * @param {string} action See admin_receiver() in accounts.py.
 * @param {string} site Site ID.
 * @param {object} [extra] What else to send.
 */
async function siteAction(action, site, extra = {}) {
  const out = $("siteresult");
  out.className = "result";
  out.textContent = "";
  try {
    await api("/api/admin/receiver", {action, site, ...extra});
    out.className = "result good";
    out.textContent = `${site}: Saved.`;
  } catch (e) {
    out.className = "result bad";
    out.textContent = e.message;
  }
  await load(false);
}

/**
 * Makes the row of a receiver.
 *
 * @param {object} r
 */
function siteRow(r) {
  const seen = r.reported.lat !== null,
    a = r.status === "approved";
  return el(
    "tr",
    {},
    el(
      "td",
      {},
      el("b", {textContent: r.site_id}),
      el("div", {textContent: r.reported.name || ""}),
    ),
    el(
      "td",
      {},
      STATUS[r.status] || r.status,
      r.reason ? el("div", {className: "small", textContent: r.reason}) : null,
    ),
    el(
      "td",
      {className: "num"},
      r.mobile ? "Mobile" : place(r.status === "pending" ? {lat: null} : r),
    ),
    el(
      "td",
      {className: "num"},
      seen
        ? el("a", {
            target: "_blank",
            rel: "noreferrer",
            textContent: place(r.reported),
            title: "Show this place on OpenStreetMap",
            href: `https://www.openstreetmap.org/?mlat=${r.reported.lat}&mlon=${r.reported.lon}#map=17/${r.reported.lat}/${r.reported.lon}`,
          })
        : r.mobile
          ? "Not sent"
          : "None yet",
    ),
    el("td", {}, r.version || ""),
    el(
      "td",
      {},
      el(
        "div",
        {className: "actions"},
        !a &&
          r.mobile &&
          el("button", {
            textContent: "Approve",
            onclick: () => {
              if (confirm(`Approve the mobile receiver ${r.site_id}?`))
                siteAction("approve", r.site_id);
            },
          }),
        !a &&
          seen &&
          el("button", {
            textContent: "Approve position",
            onclick: () => {
              if (confirm(`Approve ${place(r.reported)} as the antenna position of ${r.site_id}?`))
                siteAction("approve", r.site_id);
            },
          }),
        el("button", {
          className: state.isolated[r.site_id] ? "" : "danger",
          textContent: state.isolated[r.site_id] ? "End isolation" : "Isolate",
          onclick: () => {
            if (state.isolated[r.site_id]) {
              if (confirm(`Accept what ${r.site_id} sends again?`))
                siteAction("release", r.site_id);
              return;
            }
            const reason = prompt(
              `Shut ${r.site_id} out now? Nothing that it sends is accepted until you end this. What it reported stays, and it keeps its recordings. Reason:`,
            );
            if (reason) siteAction("isolate", r.site_id, {reason});
          },
        }),
        r.status !== "quarantined" &&
          el("button", {
            textContent: "Quarantine",
            onclick: () => {
              const reason = prompt(
                `Why should reports of ${r.site_id} not be trusted? They are still received and kept.`,
              );
              if (reason) siteAction("quarantine", r.site_id, {reason});
            },
          }),
        state.renew.includes(r.site_id)
          ? el("span", {className: "small", textContent: "Makes a new token"})
          : el("button", {textContent: "New token", onclick: () => renewToken(r.site_id)}),
        el("button", {
          className: "danger",
          textContent: "Revoke token",
          onclick: () => {
            if (
              confirm(
                `Revoke the token of ${r.site_id}? It cannot report from now on. To let it back in, make an invitation for it under Add a receiver.`,
              )
            )
              siteAction("revoke", r.site_id);
          },
        }),
      ),
    ),
  );
}

// ---- 2.1: clients that ask to join. 2.8: no token is ever shown here ----

/**
 * Asks a receiver to make a new token by itself.
 *
 * @param {string} site Site ID.
 */
async function renewToken(site) {
  if (
    !confirm(
      `Shall ${site} make a new token? It does so by itself within a minute, and nothing is lost. If somebody else may know the present one, use "Revoke token" instead.`,
    )
  )
    return;
  const out = $("siteresult");
  try {
    await api("/api/admin/token", {site});
    out.className = "result good";
    out.textContent = `${site} makes a new token as soon as it is online.`;
  } catch (e) {
    out.className = "result bad";
    out.textContent = e.message;
  }
  await load(false);
}

/**
 * Asks for the decision about a client: compare the code, and check the position on a map.
 *
 * @param {object} w The request, from state.waiting.
 */
function review(w) {
  const field = (id, value) =>
    el("input", {id, inputMode: "decimal", autocomplete: "off", required: true, value});
  const lat = field("rlat", w.mobile ? "0" : w.lat.toFixed(5)),
    lon = field("rlon", w.mobile ? "0" : w.lon.toFixed(5));
  const same = el("input", {id: "rcode", type: "checkbox", required: true});
  const out = el("p", {className: "result"}),
    area = el("div", {className: "pickmap"}),
    moved = el("p", {className: "small"});
  out.setAttribute("role", "alert");
  let map = null,
    pin = null,
    changed = false;
  const words = () => {
    moved.textContent = changed
      ? `Corrected. The operator entered ${place(w)}.`
      : "As the operator entered it. Drag the marker, or type, to correct it.";
  };
  const typed = () => {
    changed = true;
    words();
    const at = [Number(lat.value), Number(lon.value)];
    if (at.every(Number.isFinite) && Math.abs(at[0]) <= 90 && Math.abs(at[1]) <= 180) {
      pin.setLatLng(at);
      map.panTo(at);
    }
  };
  lat.oninput = lon.oninput = typed;
  const box = el(
    "dialog",
    {className: "review"},
    el("h2", {textContent: `Accept ${w.site_id}, ${w.name}?`}),
    el(
      "form",
      {
        onsubmit: async (e) => {
          e.preventDefault();
          try {
            await api("/api/admin/enrollment", {
              action: "accept",
              id: w.id,
              compared: same.checked,
              code: w.code,
              replace: w.known,
              ...(changed ? {lat: Number(lat.value), lon: Number(lon.value)} : {}),
            });
            box.close();
            $("siteresult").className = "result good";
            $("siteresult").textContent =
              `${w.site_id} was accepted. It connects within a minute.`;
            await load(false);
          } catch (err) {
            out.className = "result bad";
            out.textContent = err.message;
          }
        },
      },
      el("p", {className: "bigcode num", textContent: w.code}),
      el(
        "label",
        {className: "check", htmlFor: "rcode"},
        same,
        " The operator's client shows this code",
      ),
      w.invited
        ? null
        : el("p", {
            className: "warn",
            textContent: "It has no invitation. Do you know who is installing it at this moment?",
          }),
      w.known
        ? el("p", {
            className: "warn",
            textContent: `${w.site_id} exists already. Its present token stops working, and this client takes its place. ${w.mobile ? "From now on it is a mobile one." : "Its approved position stays, unless you change it here."}`,
          })
        : null,
      w.mobile
        ? el("p", {
            textContent:
              "Mobile: it has a GPS and no fixed place. Only Super Admins and Super Users see what it records.",
          })
        : area,
      !w.mobile &&
        el(
          "div",
          {className: "grid"},
          el(
            "div",
            {},
            el("label", {htmlFor: "rlat", textContent: "Latitude of the antenna"}),
            lat,
          ),
          el("div", {}, el("label", {htmlFor: "rlon", textContent: "Longitude"}), lon),
        ),
      !w.mobile && moved,
      out,
      el(
        "div",
        {className: "row"},
        el("button", {textContent: "Accept"}),
        el("button", {type: "button", textContent: "Cancel", onclick: () => box.close()}),
      ),
    ),
  );
  box.addEventListener("close", () => {
    if (map) map.remove();
    box.remove();
  });
  document.body.append(box);
  box.showModal();
  if (w.mobile) return;
  words();
  map = L.map(area).setView([w.lat, w.lon], 15);
  L.tileLayer(state.tiles.url, {
    maxZoom: 19,
    attribution: el("span", {textContent: state.tiles.text}).innerHTML,
  }).addTo(map);
  pin = L.marker([w.lat, w.lon], {
    draggable: true,
    title: "Antenna",
    alt: "Position of the antenna",
    icon: L.divIcon({
      className: "",
      iconSize: [28, 28],
      iconAnchor: [14, 14],
      html: '<div class="pickpin"></div>',
    }),
  }).addTo(map);
  pin.on("drag", () => {
    const at = pin.getLatLng().wrap();
    lat.value = at.lat.toFixed(5);
    lon.value = at.lng.toFixed(5);
    changed = true;
    words();
  });
}

/**
 * Refuses a client, after a question.
 *
 * @param {object} w The request, from state.waiting.
 */
async function refuse(w) {
  if (!confirm(`Refuse ${w.site_id}? Its operator can ask again.`)) return;
  const out = $("siteresult");
  try {
    await api("/api/admin/enrollment", {action: "refuse", id: w.id});
    out.className = "result good";
    out.textContent = `${w.site_id} was refused.`;
  } catch (e) {
    out.className = "result bad";
    out.textContent = e.message;
  }
  await load(false);
}

/** 3.0: draws the invitations that nobody has used yet. */
function drawInvitations() {
  const list = state.invitations;
  $("invitations").hidden = !list.length;
  $("invitationlist").replaceChildren(
    el(
      "thead",
      {},
      el("tr", {}, ...["For", "Ends", "By", ""].map((h) => el("th", {textContent: h}))),
    ),
    el(
      "tbody",
      {},
      ...list.map((v) =>
        el(
          "tr",
          {},
          el("td", {textContent: v.site_id}),
          el("td", {textContent: when(v.expires)}),
          el("td", {textContent: v.created_by}),
          el(
            "td",
            {},
            el("button", {
              textContent: "End it",
              onclick: async () => {
                try {
                  await api("/api/admin/invite", {action: "end", id: v.id});
                } catch (e) {
                  $("siteresult").className = "result bad";
                  $("siteresult").textContent = e.message;
                }
                await load(false);
              },
            }),
          ),
        ),
      ),
    ),
  );
}

/** Draws the clients that ask to join: 3.1: those with an invitation, and the others. */
function drawWaiting() {
  const open = state.settings && state.settings.join === "open";
  const invited = state.waiting.filter((w) => w.invited || open);
  drawClients("waiting", invited);
  drawClients(
    "uninvited",
    state.waiting.filter((w) => !invited.includes(w)),
  );
  $("queuedays").textContent = `${state.queue_days} day${state.queue_days === 1 ? "" : "s"}`;
}

/**
 * 3.1: goes to "Add a receiver", filled in for a client that needs an invitation.
 *
 * @param {object} w The request, from state.waiting.
 */
function inviteFor(w) {
  $("is").value = w.site_id;
  $("in").value = w.name;
  $("ik").value = w.mobile ? "mobile" : "fixed";
  $("is").scrollIntoView({block: "center"});
  $("is").focus();
}

/**
 * Draws one list of clients.
 *
 * @param {string} id The section. Its table has the same name with "list" at the end.
 * @param {object[]} list The requests.
 */
function drawClients(id, list) {
  $(id).hidden = !list.length;
  $(`${id}list`).replaceChildren(
    el(
      "thead",
      {},
      el(
        "tr",
        {},
        ...["Code", "Site", "Position", "SDRs", "From", ""].map((h) => el("th", {textContent: h})),
      ),
    ),
    el(
      "tbody",
      {},
      ...list.map((w) =>
        el(
          "tr",
          {},
          el("td", {}, el("b", {className: "num code", textContent: w.code})),
          el(
            "td",
            {},
            el("b", {textContent: w.site_id}),
            el("div", {textContent: w.name}),
            w.known
              ? el("div", {
                  className: "warn",
                  textContent: w.invited
                    ? "Exists already: would be replaced"
                    : "Exists already: needs an invitation",
                })
              : null,
          ),
          el(
            "td",
            {className: "num"},
            w.mobile
              ? "Mobile"
              : el("a", {
                  target: "_blank",
                  rel: "noreferrer",
                  textContent: place(w),
                  href: `https://www.openstreetmap.org/?mlat=${w.lat}&mlon=${w.lon}#map=17/${w.lat}/${w.lon}`,
                }),
          ),
          el(
            "td",
            {},
            ...(w.sdrs.length ? w.sdrs : ["None"]).map((t) => el("div", {textContent: t})),
          ),
          el(
            "td",
            {},
            el("div", {className: "num", textContent: w.address}),
            el("div", {className: "small", textContent: when(w.created)}),
          ),
          el(
            "td",
            {},
            el(
              "div",
              {className: "actions"},
              w.known && !w.invited
                ? el("button", {textContent: "Invite", onclick: () => inviteFor(w)})
                : el("button", {textContent: "Accept", onclick: () => review(w)}),
              el("button", {
                className: "danger",
                textContent: "Refuse",
                onclick: () => refuse(w),
              }),
            ),
          ),
        ),
      ),
    ),
  );
}

/** Loads the health of the server and draws it. */
async function loadHealth() {
  const h = await api("/api/admin/health"),
    gb = (n) => (n / 1e9).toFixed(1) + " GB",
    s = h.storage;
  $("alerts").replaceChildren(
    ...(h.alerts.length ? h.alerts : ["No problems found."]).map((t) =>
      el("li", {textContent: t}),
    ),
  );
  $("logstate").textContent = h.log.problem
    ? `WARNING: ${h.log.problem}.`
    : `${h.log.entries} entries were checked: none altered or missing.`;
  $("logstate").className = h.log.problem ? "warn" : "";
  // 3.0: what was refused in the last day
  const refused = Object.values(h.security).filter((k) => k.day);
  $("refused").textContent = refused.length
    ? `Refused in the last 24 hours: ${refused.map((k) => `${k.day} ${k.text}`).join(", ")}.`
    : "Nothing was refused in the last 24 hours.";
  $("healthtext").textContent =
    `${h.release}. Recordings use ${gb(s.used)} of ${gb(s.budget)}, of which ${gb(s.protected)} are marked as possible interference. The archive holds ${gb(s.archive)} of ${gb(s.archive_budget)}. ` +
    `Disk: ${gb(s.disk_free)} free of ${gb(s.disk_total)}. Longest delay since the start ` +
    `${(h.uptime_s / 86400).toFixed(1)} days ago: ${Math.round(h.load.loop_delay_max_ms)} ms.`;
}
setInterval(() => loadHealth().catch(() => {}), 30000);

// ---- 2.0: the shared password, and the log ----

/**
 * Says how often something was done.
 *
 * @param {number} n
 */
const times = (n) => (n === 0 ? "never" : n === 1 ? "once" : `${n} times`);

/** Draws the state of the shared password. */
function drawShared() {
  const s = state.shared;
  $("sharedstate").textContent = s
    ? `It works until ${when(s.expires)}. Made by ${s.created_by} on ${when(s.created)}, used ${times(s.uses)}` +
      (s.last_used ? `, last on ${when(s.last_used)}.` : ".") +
      (s.expires
        ? ` It ends on ${when(s.expires)}.`
        : " It has no end date: to give it one, make a new link.") +
      (s.names ? " Visitors see the names of the sites." : " Visitors do not see the names.")
    : "There is none now, so nobody can log in without a user name.";
  $("makeshared").textContent = s
    ? "Renew: make a new one, and end this one"
    : `Make one for ${state.shared_days} days`;
  $("endshared").hidden = !s;
}
/**
 * Makes or ends the shared password.
 *
 * @param {string} action "new" or "end".
 */
async function sharedAction(action) {
  const out = $("sharedresult");
  out.className = "result";
  out.textContent = "";
  try {
    const r = await api("/api/admin/shared", {action});
    $("sharednew").hidden = !r.password;
    $("sharedtext").textContent = r.password || "";
    out.className = "result good";
    out.textContent =
      action === "end"
        ? "Ended. Everybody who used it was logged out."
        : `It works for ${r.days} days.`;
  } catch (e) {
    out.className = "result bad";
    out.textContent = e.message;
  }
  await load(false);
}
$("makeshared").onclick = () => {
  if (!state.shared || confirm("Everybody who uses the present one will be logged out. Go on?"))
    sharedAction("new");
};
$("endshared").onclick = () => {
  if (confirm("End the shared password now? Everybody who uses it will be logged out."))
    sharedAction("end");
};

// ---- 2.2: the link to the map, and clearing the list ----

/** Draws the state of the link, and who opened it. */
function drawLink() {
  const s = state.map_link;
  $("linkstate").textContent = s
    ? `It works. Made by ${s.created_by} on ${when(s.created)}, opened ${times(s.uses)}` +
      (s.last_used ? `, last on ${when(s.last_used)}.` : ".")
    : "There is none now, so nobody sees the map without a login.";
  $("makelink").textContent = s ? "Make a new link, and end this one" : "Make the link";
  $("endlink").hidden = !s;
  $("visited").hidden = !state.map_visitors.length;
  $("visitors").replaceChildren(
    el(
      "thead",
      {},
      el(
        "tr",
        {},
        ...["Network address", "Times", "First", "Last"].map((h) => el("th", {textContent: h})),
      ),
    ),
    el(
      "tbody",
      {},
      ...state.map_visitors.map((v) =>
        el(
          "tr",
          {},
          el("td", {className: "num", textContent: v.address || "Unknown"}),
          el("td", {className: "num", textContent: v.times}),
          el("td", {textContent: when(v.first)}),
          el("td", {textContent: when(v.last)}),
        ),
      ),
    ),
  );
}

/**
 * Makes or ends the link.
 *
 * @param {string} action "new" or "end".
 */
async function linkAction(action) {
  const out = $("linkresult");
  out.className = "result";
  out.textContent = "";
  try {
    const r = await api("/api/admin/map-link", {
      action,
      ...(action === "new"
        ? {days: Number($("linkdays").value), names: $("linknames").value === "yes"}
        : {}),
    });
    $("linknew").hidden = !r.key;
    $("linktext").textContent = r.key ? `${location.origin}/#map=${r.key}` : "";
    out.className = "result good";
    out.textContent = r.key
      ? "The link works now."
      : "Ended. All maps that were opened with it close.";
  } catch (e) {
    out.className = "result bad";
    out.textContent = e.message;
  }
  await load(false);
}
$("makelink").onclick = () => {
  if (!$("linkdays").reportValidity()) return;
  if (!state.map_link || confirm("The present link stops working for everybody. Go on?"))
    linkAction("new");
};
$("endlink").onclick = () => {
  if (confirm("End the link now? All maps that were opened with it close.")) linkAction("end");
};

/** Draws how many transmissions are listed, and how many were cleared. */
function drawList() {
  $("liststate").textContent =
    `Listed: ${state.listed}. Cleared, but still on the server: ${state.cleared}.`;
  $("restorelist").hidden = !state.cleared;
}

/**
 * Clears the list of transmissions, or brings it back.
 *
 * @param {object} body What to send.
 * @param {function(number): string} words Says what was done.
 */
async function listAction(body, words) {
  const out = $("listresult");
  out.className = "result";
  out.textContent = "";
  try {
    const r = await api("/api/admin/transmissions", body);
    out.className = "result good";
    out.textContent = words(r.count);
  } catch (e) {
    out.className = "result bad";
    out.textContent = e.message;
  }
  await load(false);
}
$("clearlist").onclick = () => {
  const flagged = $("clearflagged").checked;
  if (
    confirm(
      `Clear the list for everybody? Flagged transmissions ${flagged ? "go, too" : "stay in it"}. You can bring everything back.`,
    )
  )
    listAction(
      {action: "clear", flagged},
      (n) => `${n} transmissions were taken out of the list.`,
    );
};
$("restorelist").onclick = () =>
  listAction({action: "restore"}, (n) => `${n} transmissions are back in the list.`);

/**
 * Loads the log and draws it.
 *
 * @param {string} q What to search for.
 * @returns {Promise<string>} What to say if there is nothing.
 */
async function loadLog(q = "") {
  const rows = await api("/api/admin/audit?q=" + encodeURIComponent(q));
  $("log").replaceChildren(
    el(
      "thead",
      {},
      el(
        "tr",
        {},
        ...["Time", "Who", "Address", "Action", "About", "Detail"].map((h) =>
          el("th", {textContent: h}),
        ),
      ),
    ),
    el(
      "tbody",
      {},
      ...rows.map((r) =>
        el(
          "tr",
          {},
          el("td", {className: "num", textContent: new Date(r.time * 1000).toLocaleString()}),
          ...[r.actor, r.ip, r.action, r.subject, r.detail].map((t) => el("td", {textContent: t})),
        ),
      ),
    ),
  );
  return rows.length ? "" : "Nothing found.";
}

/**
 * Makes the two rows of a user: one to read, and a hidden one with the forms.
 *
 * @param {object} u
 * @returns {HTMLElement[]}
 */
function userRow(u) {
  const role = el(
    "select",
    {
      "aria-label": `Role of ${u.name}`,
      onchange: (e) => userAction("role", u.name, {role: e.target.value}),
    },
    new Option("Read only", "readonly"),
    new Option("Super User", "superuser"),
    new Option("Super Admin", "admin"),
  );
  role.value = u.role;
  const more = el("tr", {hidden: true, className: "edit"}, el("td", {colSpan: 6}, userForms(u)));
  return [
    el(
      "tr",
      {},
      el(
        "td",
        {},
        el("b", {textContent: u.name}),
        u.name === state.me ? " (you)" : "",
        u.disabled ? el("div", {className: "warn", textContent: "Disabled"}) : null,
      ),
      el("td", {}, role),
      el("td", {textContent: u.email || "None"}),
      el("td", {textContent: u.mfa ? "On" : "Off"}),
      el(
        "td",
        {},
        when(u.last_login),
        u.last_ip ? el("div", {className: "small num", textContent: u.last_ip}) : null,
      ),
      el(
        "td",
        {},
        el("button", {
          textContent: "Edit",
          onclick: () => {
            more.hidden = !more.hidden;
          },
        }),
      ),
    ),
    more,
  ];
}

/**
 * Makes the forms for changing a user.
 *
 * @param {object} u
 */
function userForms(u) {
  const email = el("input", {
    type: "email",
    value: u.email,
    "aria-label": "Email address",
    placeholder: "Email address",
  });
  const pass = el("input", {
    type: "password",
    autocomplete: "new-password",
    "aria-label": "New password",
    placeholder: "New password (10 or more)",
  });
  return el(
    "div",
    {className: "actions"},
    el(
      "span",
      {},
      email,
      el("button", {
        textContent: "Save email",
        onclick: () => userAction("email", u.name, {email: email.value}),
      }),
    ),
    el(
      "span",
      {},
      pass,
      el("button", {
        textContent: "Set password",
        onclick: () =>
          userAction(
            "password",
            u.name,
            {password: pass.value},
            "New password set. Tell them in person or by phone.",
          ),
      }),
    ),
    state.mail &&
      u.email &&
      el("button", {
        textContent: "Email a password link",
        onclick: () =>
          userAction("send-link", u.name, {}, "The link was sent. It works for 48 hours."),
      }),
    u.mfa &&
      el("button", {
        textContent: "Remove authenticator app",
        onclick: () => {
          if (
            confirm(
              `Remove the authenticator app of ${u.name}? Do this only when you are sure who asks.`,
            )
          )
            userAction("mfa-reset", u.name, {}, "Removed.");
        },
      }),
    el("button", {
      textContent: u.disabled ? "Enable login" : "Disable login",
      onclick: () =>
        userAction(
          u.disabled ? "enable" : "disable",
          u.name,
          {},
          u.disabled ? "Can log in again." : "Logged out, and cannot log in.",
        ),
    }),
    el("button", {
      className: "danger",
      textContent: "Remove user",
      onclick: () => {
        if (confirm(`Remove ${u.name}? This cannot be undone.`))
          userAction("remove", u.name, {}, "Removed.");
      },
    }),
  );
}

/** Shows how the circles on the map would look. */
function preview() {
  const f = $("circles").elements,
    p = $("preview").style;
  p.borderColor = f.circle_color.value;
  p.borderWidth = f.circle_width.value + "px";
  p.background =
    f.circle_color.value +
    Math.round(f.circle_fill.value * 2.55)
      .toString(16)
      .padStart(2, "0");
  $("preview").hidden = !f.circle_show.checked;
}

/**
 * Loads everything and draws the page.
 *
 * @param {boolean} [settings] False leaves the settings forms alone, because somebody may be
 *     typing.
 */
async function load(settings) {
  state = await api("/api/admin");
  setTitle(state.brand, "Admin");
  addPages(state.pages);
  $("users").replaceChildren(
    el(
      "thead",
      {},
      el(
        "tr",
        {},
        ...["User", "Role", "Email", "MFA", "Last login", ""].map((h) =>
          el("th", {textContent: h}),
        ),
      ),
    ),
    el("tbody", {}, ...state.users.flatMap(userRow)),
  );
  $("sites").replaceChildren(
    el(
      "thead",
      {},
      el(
        "tr",
        {},
        ...["Site", "Status", "Approved position", "Reported position", "Version", ""].map((h) =>
          el("th", {textContent: h}),
        ),
      ),
    ),
    el(
      "tbody",
      {},
      ...(state.receivers.length
        ? state.receivers.map(siteRow)
        : [
            el(
              "tr",
              {},
              el("td", {
                colSpan: 6,
                textContent:
                  "None yet. Run the installer on a client: it then asks to join, and appears here",
              }),
            ),
          ]),
    ),
  );
  loadHealth().catch((e) => {
    $("healthtext").textContent = e.message;
  });
  drawShared();
  drawLink();
  drawInvitations();
  drawList();
  drawWaiting();
  if (!$("ic").value) $("ic").value = state.channels;
  if (!$("idd").value) $("idd").value = Math.max(1, Math.round(state.invite_days));
  $("joinmail").textContent = state.join_mail
    ? "All Super Admins with an email address are told by email when a client asks."
    : "";
  if (settings !== false) loadLog().catch(() => {});
  $("ap").required = !state.mail;
  $("addhint").textContent = state.mail
    ? "Leave the password empty to email them a link, so that they choose their own."
    : "At least 10 characters. Email is off, so tell them the password yourself. They can change it on their Account page.";
  $("mailstate").textContent = state.mail
    ? "On. Users with an email address can reset their password themselves."
    : "Off. To turn on password resets by email, fill in [email] in /etc/rino/server.conf and restart the server.";
  $("mailtest").hidden = !state.mail;
  const names = {
    mfa: "MFA",
    circle_show: "circles on or off",
    circle_miles: "circle radius",
    circle_color: "circle color",
    circle_width: "circle line",
    circle_fill: "circle fill",
    offline_minutes: "when receivers count as offline",
    logout_minutes: "automatic logout",
    join: "who may ask to join",
  };
  $("changed").textContent = state.changed.length
    ? `Changed on this page, and used instead of server.conf: ${state.changed.map((k) => names[k]).join(", ")}.`
    : "Nothing was changed on this page. The values in server.conf are used.";
  $("restore").hidden = !state.changed.length;
  if (settings === false) return;
  const s = state.settings,
    a = $("access").elements,
    c = $("circles").elements;
  a.mfa.value = s.mfa;
  a.logout_minutes.value = s.logout_minutes;
  a.join.value = s.join;
  $("labapp").hidden = !state.lab_without_app;
  c.circle_show.checked = s.circle_show;
  for (const k of ["circle_miles", "circle_width", "circle_fill"]) c[k].value = s[k];
  c.circle_color.value = s.circle_color || state.map_marker;
  preview();
}

// ---- the forms ----
$("circles").addEventListener("input", preview);

onSubmit($("add"), async (f) => {
  const e = f.elements,
    name = e.name.value,
    invited = !e.password.value;
  const r = await api("/api/admin/user", {
    action: "add",
    name,
    email: e.email.value,
    role: e.role.value,
    password: e.password.value || undefined,
  });
  f.reset();
  await load(false);
  if (r.warning) throw new Error(r.warning);
  return invited ? `${name} was added, and a link was sent by email.` : `${name} was added.`;
});
onSubmit($("invite"), async (f) => {
  const e = f.elements;
  const wish = {
    site: e.site.value,
    name: e.name.value,
    channels: e.channels.value,
    days: Number(e.days.value),
    mobile: e.kind.value === "mobile", // 3.2
  };
  let r;
  try {
    r = await api("/api/admin/invite", wish);
  } catch (err) {
    if (!err.data || !err.data.known) throw err;
    if (!confirm(`${err.message} Then OK makes an invitation for it.`)) return "";
    r = await api("/api/admin/invite", {...wish, again: true});
  }
  $("inviteagain").hidden = !r.known;
  $("inviteagaintext").textContent = r.again;
  $("invitesite").textContent = r.site;
  $("invitetext").textContent = r.line;
  $("inviteline").hidden = false;
  await load(false);
  return "";
});
$("invitecopy").onclick = async () => {
  try {
    await navigator.clipboard.writeText($("invitetext").textContent);
    $("invitecopy").textContent = "Copied";
  } catch {
    getSelection().selectAllChildren($("invitetext")); // then it can be copied by hand
  }
  setTimeout(() => ($("invitecopy").textContent = "Copy"), 2000);
};
onSubmit($("access"), async (f) => {
  await api("/api/admin/settings", {
    mfa: f.elements.mfa.value,
    logout_minutes: Number(f.elements.logout_minutes.value),
    join: f.elements.join.value,
  });
  await load();
  return "Saved.";
});
onSubmit($("circles"), async (f) => {
  const e = f.elements,
    color = e.circle_color.value;
  await api("/api/admin/settings", {
    circle_show: e.circle_show.checked,
    circle_miles: Number(e.circle_miles.value),
    circle_width: Number(e.circle_width.value),
    circle_fill: Number(e.circle_fill.value),
    circle_color: color === state.map_marker ? "" : color,
  });
  await load();
  return "Saved.";
});
onSubmit($("logsearch"), async (f) => loadLog(f.elements.q.value));
onSubmit($("mailtest"), async () => `Sent to ${(await api("/api/admin/email-test", {})).to}.`);
onSubmit($("restore"), async () => {
  await api("/api/admin/settings", {restore: true});
  await load();
});
load().catch((e) => {
  $("userresult").textContent = e.message;
});
// Somebody installs a client right now: show it without reloading the page.
setInterval(async () => {
  if (!state || document.querySelector("dialog[open]")) return;
  try {
    state.waiting = (await api("/api/admin")).waiting;
    drawWaiting();
  } catch {
    /* the next try will do */
  }
}, 5000);
