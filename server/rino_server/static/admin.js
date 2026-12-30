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
    el("td", {className: "num"}, place(r.status === "pending" ? {lat: null} : r)),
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
          seen &&
          el("button", {
            textContent: "Approve position",
            onclick: () => {
              if (confirm(`Approve ${place(r.reported)} as the antenna position of ${r.site_id}?`))
                siteAction("approve", r.site_id);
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
        el("button", {textContent: "New token", onclick: () => renewToken(r.site_id)}),
        el("button", {
          className: "danger",
          textContent: "Revoke token",
          onclick: () => {
            if (
              confirm(
                `Revoke the token of ${r.site_id}? The site cannot report until it gets a new one.`,
              )
            )
              siteAction("revoke", r.site_id);
          },
        }),
      ),
    ),
  );
}

// ---- 2.1: tokens made here, and clients that ask to join ----

/**
 * Shows a new token. The server cannot show it a second time.
 *
 * @param {object} r The answer of /api/admin/token.
 */
function showToken(r) {
  $("tokennew").hidden = false;
  $("tokenfor").textContent = `${r.site}: ${r.new ? "added." : "new token."}`;
  $("tokentext").textContent = r.token;
  $("tokenlines").textContent =
    `[site]\nid = ${r.site}\n\n[server]\nurl = ${r.url || location.origin}\ntoken = ${r.token}`;
  $("tokennew").scrollIntoView({block: "center"});
}
$("tokendone").onclick = () => {
  $("tokennew").hidden = true;
  $("tokentext").textContent = $("tokenlines").textContent = "";
};

/**
 * Asks when the present token ends, and makes a new one. The present token can go on working for a
 * day, so that the client reports until it has the new one.
 *
 * @param {string} site Site ID.
 */
function renewToken(site) {
  const keep = el(
    "select",
    {id: "tk"},
    new Option("At once", "0"),
    new Option("In 24 hours", "24"),
    new Option("In 7 days", "168"),
  );
  const out = el("p", {className: "result"});
  out.setAttribute("role", "alert");
  const box = el(
    "dialog",
    {},
    el("h2", {textContent: `New token for ${site}`}),
    el(
      "form",
      {
        onsubmit: async (e) => {
          e.preventDefault();
          try {
            const r = await api("/api/admin/token", {
              site,
              known: true,
              overlap_hours: +keep.value,
            });
            box.close();
            await load(false);
            showToken(r);
          } catch (err) {
            out.className = "result bad";
            out.textContent = err.message;
          }
        },
      },
      el("label", {htmlFor: "tk", textContent: "The present token stops working"}),
      keep,
      out,
      el(
        "div",
        {className: "row"},
        el("button", {textContent: "Make the token"}),
        el("button", {type: "button", textContent: "Cancel", onclick: () => box.close()}),
      ),
    ),
  );
  box.addEventListener("close", () => box.remove());
  document.body.append(box);
  box.showModal();
}

/**
 * Accepts or refuses a client, after a question.
 *
 * @param {object} w The request, from state.waiting.
 * @param {string} action "accept" or "refuse".
 */
async function decide(w, action) {
  const text =
    action === "refuse"
      ? `Refuse ${w.site_id}?`
      : `Does the installer of the client show the code ${w.code}?` +
        (w.known
          ? `\n\n${w.site_id} EXISTS ALREADY. Its present token stops working, and this client takes its place.`
          : "");
  if (!confirm(text)) return;
  const out = $("siteresult");
  try {
    await api("/api/admin/enrollment", {action, id: w.id});
    out.className = "result good";
    out.textContent = `${w.site_id} was ${action === "accept" ? "accepted. It connects within a minute" : "refused"}.`;
  } catch (e) {
    out.className = "result bad";
    out.textContent = e.message;
  }
  await load(false);
}

/** Draws the clients that ask to join. */
function drawWaiting() {
  const list = state.waiting;
  $("waiting").hidden = !list.length;
  $("waitinglist").replaceChildren(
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
              ? el("div", {className: "warn", textContent: "Exists already: would be replaced"})
              : null,
          ),
          el(
            "td",
            {className: "num"},
            el("a", {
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
              el("button", {textContent: "Accept", onclick: () => decide(w, "accept")}),
              el("button", {
                className: "danger",
                textContent: "Refuse",
                onclick: () => decide(w, "refuse"),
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
      (s.last_used ? `, last on ${when(s.last_used)}.` : ".")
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
    const r = await api("/api/admin/map-link", {action});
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
  drawList();
  drawWaiting();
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
onSubmit($("token"), async (f) => {
  const r = await api("/api/admin/token", {
    site: f.elements.site.value,
    days: +f.elements.days.value || undefined,
  });
  f.reset();
  await load(false);
  showToken(r);
  return `${r.site} was added.`;
});
onSubmit($("access"), async (f) => {
  await api("/api/admin/settings", {
    mfa: f.elements.mfa.value,
    logout_minutes: Number(f.elements.logout_minutes.value),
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
