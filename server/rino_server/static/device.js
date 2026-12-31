"use strict";
// 2.0: one receiver in detail: uptime, events, its settings, and changing them.
// Used by the Devices page and by the map. Only a Super Admin gets the form; the server checks that again.

const OPEN_STATES = ["queued", "delivered", "applied"];
const STATE_TEXT = {
  queued: "Waiting for the receiver to check in",
  delivered: "Sent, the receiver is trying it",
  applied: "First check passed, second check follows",
  confirmed: "Confirmed: the receiver runs it",
  failed: "Failed, earlier settings kept",
  cancelled: "Cancelled",
  superseded: "Replaced by a later one",
  "changed at site": "Changed at the site",
};
/**
 * Writes a time in words of the browser's language.
 *
 * @param {?number} t Unix seconds.
 */
const deviceTime = (t) =>
  t ? new Date(t * 1000).toLocaleString([], {dateStyle: "medium", timeStyle: "medium"}) : "Never";
/**
 * Writes a frequency in MHz.
 *
 * @param {number} f Hz.
 */
const megahertz = (f) => (f / 1e6).toFixed(4);

/**
 * One bar for each day: height and color say how much of it the site was online.
 *
 * @param {?object} u From uptime() in devices.py.
 * @returns {HTMLElement}
 */
function uptimeBars(u) {
  const days = u ? u.days : [];
  return el(
    "div",
    {
      className: "bars",
      role: "img",
      "aria-label": u ? `Online ${u.pct}% of the time measured` : "Not measured yet",
    },
    ...days.map((d) => {
      const i = el("i", {
        title: `${d.day} (UTC): online ${d.pct}%`,
        className: d.pct >= 99 ? "" : d.pct >= 90 ? "some" : "low",
      });
      i.style.height = Math.max(d.pct, 6) + "%";
      return i;
    }),
  );
}

/**
 * Describes what each SDR listens to.
 *
 * @param {object} s Settings in canonical form.
 * @returns {string[]} One line for each SDR.
 */
function channelsText(s) {
  return Object.entries(s.sdrs).map(
    ([name, d]) =>
      `${name}: ` + d.channels.map(([f, t]) => `${megahertz(f)} MHz, tone ${t} Hz`).join("; "),
  );
}

/**
 * Opens the window of one receiver, and keeps it up to date while it is open.
 *
 * @param {string} site Site ID.
 * @param {boolean} canEdit Whether to offer the form.
 */
async function openDevice(site, canEdit) {
  const old = document.querySelector("dialog.device");
  if (old) old.close();
  const body = el("div", {});
  const box = el(
    "dialog",
    {className: "device"},
    el(
      "div",
      {className: "row"},
      el("h2", {textContent: site}),
      el("button", {textContent: "Close", onclick: () => box.close()}),
    ),
    body,
  );
  let timer = null,
    form = null;
  box.addEventListener("close", () => {
    clearTimeout(timer);
    box.remove();
  });
  document.body.append(box);
  box.showModal();

  /** Loads the data and draws the window. */
  async function show() {
    let d;
    try {
      d = await api("/api/device/" + encodeURIComponent(site));
    } catch (e) {
      body.replaceChildren(el("p", {className: "result bad", textContent: e.message}));
      return;
    }
    if (!box.open) return;
    const last = d.revisions.find((r) => !["cancelled", "superseded"].includes(r.state));
    // Somebody may be typing: the form is made once, and again only after a change was sent.
    if (!form && canEdit)
      form = settingsForm(d, site, () => {
        form = null;
        show();
      });
    const keep = body.querySelector("details[open]")
      ? [...body.querySelectorAll("details[open]")].map((x) => x.dataset.part)
      : [];
    const typing = form && form.contains(document.activeElement);
    // One group of fields for each SDR.
    const parts = [
      facts(d),
      trails(d, site, canEdit, show),
      progress(d, last, site, canEdit, show),
      form,
      revisions(d, canEdit && form),
      events(d),
      reports(site),
    ];
    if (typing) {
      // replace everything around the form, not the form
      const now = [...body.children];
      parts.forEach((p, i) => {
        if (p && p !== form && now[i]) now[i].replaceWith(p);
      });
    } else body.replaceChildren(...parts.filter(Boolean));
    for (const x of body.querySelectorAll("details"))
      if (keep.includes(x.dataset.part)) x.open = true;
    timer = setTimeout(show, last && OPEN_STATES.includes(last.state) ? 3000 : 15000);
  }
  await show();
}

/**
 * Draws state, uptime and versions.
 *
 * @param {object} d The answer of /api/device/SITE.
 * @returns {HTMLElement}
 */
function facts(d) {
  const r = d.receiver,
    on = r.last_seen && Date.now() / 1000 - r.last_seen < d.offline_s;
  const rows = [
    ["Name", r.name || "None"],
    ["State", on ? "Online" : "Offline since " + deviceTime(r.last_seen)],
    [
      "Online in the last 30 days",
      d.uptime ? d.uptime.pct + "% of the time measured" : "Not measured yet",
    ],
    ["Reboots in 30 days", String(d.reboots)],
    ["Computer running since", deviceTime(d.booted)],
    ["RINO program running since", deviceTime(d.started)],
    ["RINO version", r.version || "Unknown"],
  ];
  if (d.address !== undefined) rows.push(["Network address", d.address || "Unknown"]);
  if (r.health && r.health.temperature_c)
    rows.push(["Temperature", `${r.health.temperature_c} °C`]);
  // 2.6
  if (r.health && r.health.analysis_waiting !== undefined && r.health.analysis_waiting !== null)
    rows.push(["Recordings waiting for analysis", String(r.health.analysis_waiting)]);
  if (r.health && r.health.cellular)
    rows.push([
      "Uploaded today, on mobile data",
      `${(r.health.upload_today / 1e9).toFixed(2)} GB of ` +
        (r.health.upload_limit ? `${r.health.upload_limit / 1e9} GB` : "no limit"),
    ]);
  // 3.4: what the receiver did about a lost SDR
  const h = r.health || {};
  if (h.recovery_limit)
    rows.push(
      [
        "Restarts for a lost SDR",
        `${h.recovery_restarts} of ${h.recovery_limit} now, ${h.recovery_month} in 30 days` +
          (h.recovery ? "" : ". Recovery is turned off there"),
      ],
      ["Restarts of its computer for it", `${h.recovery_reboots} in 30 days`],
      ["Resets of a USB port", `${h.recovery_resets} in 30 days`],
    );
  for (const s of r.sdrs)
    rows.push([
      s.name,
      s.ok ? `Works (${s.driver})` + (s.error ? ": " + s.error : "") : "Problem: " + s.error,
    ]);
  return el(
    "section",
    {},
    uptimeBars(d.uptime),
    el(
      "dl",
      {},
      ...rows.flatMap(([a, b]) => [el("dt", {textContent: a}), el("dd", {textContent: b})]),
    ),
  );
}

/**
 * 3.2: lists the trails of a mobile receiver: where it drove on each day.
 *
 * @param {object} d The answer of /api/device/SITE.
 * @param {string} site Site ID.
 * @param {boolean} canEdit Whether to offer the button that asks for them.
 * @param {function()} again Draws the window again.
 * @returns {?HTMLElement} Nothing for a fixed receiver.
 */
function trails(d, site, canEdit, again) {
  if (!d.trails) return null;
  const link = (day, format) =>
    el("a", {
      href: `/api/device/${encodeURIComponent(site)}/trail/${day}?format=${format}`,
      textContent: format.toUpperCase(),
    });
  return el(
    "section",
    {},
    el("h3", {textContent: "Trail"}),
    el("p", {
      className: "small",
      textContent:
        "This receiver is mobile. It keeps its trail for itself, until somebody asks for it. The map never shows it. Every download is logged.",
    }),
    d.trails.length > 0 &&
      el(
        "table",
        {},
        el(
          "tbody",
          {},
          ...d.trails.map((t) =>
            el(
              "tr",
              {},
              el("td", {className: "num", textContent: `${t.day} (UTC)`}),
              el("td", {className: "num", textContent: `${t.points} points`}),
              el("td", {}, link(t.day, "gpx"), " ", link(t.day, "csv")),
            ),
          ),
        ),
      ),
    d.trail_wanted
      ? el("p", {
          role: "status",
          textContent: `Asked for ${deviceTime(d.trail_wanted)}. It comes as soon as the receiver is online.`,
        })
      : !d.trails.length && el("p", {textContent: "None is on this server."}),
    canEdit &&
      !d.trail_wanted &&
      el("button", {
        textContent: "Ask for the trail",
        onclick: async () => {
          try {
            await api(`/api/admin/device/${encodeURIComponent(site)}/trail`, {});
          } catch (e) {
            alert(e.message);
          }
          again();
        },
      }),
  );
}

/**
 * Draws what the receiver listens to, and how far the latest change has come.
 *
 * @param {object} d The answer of /api/device/SITE.
 * @param {object} [last] The latest revision that counts.
 * @param {string} site Site ID.
 * @param {boolean} canEdit Whether to offer the button for cancelling.
 * @param {function()} again Draws the window again.
 * @returns {HTMLElement}
 */
function progress(d, last, site, canEdit, again) {
  const list = d.running
    ? channelsText(d.running.settings).map((t) => el("li", {className: "num", textContent: t}))
    : [
        el("li", {
          textContent: "Not known. This receiver needs RINO 2.0 or later for remote settings.",
        }),
      ];
  const from = !d.running
    ? ""
    : d.running.source === "dashboard"
      ? `From the dashboard, revision ${d.revision}.`
      : "From receiver.conf at the site.";
  const out = el(
    "section",
    {},
    el("h3", {textContent: "Listening on"}),
    el("ul", {className: "plain"}, ...list),
    el("p", {className: "small", textContent: from}),
  );
  if (d.remote === "refused")
    out.append(
      el("p", {className: "warn", textContent: "This site does not allow changes from here."}),
    );
  if (last) {
    const steps = [
      ["Ordered", last.created],
      ["Sent", last.delivered],
      ["First check", last.applied],
      ["Confirmed", last.confirmed],
    ];
    out.append(
      el("h3", {textContent: `Latest change: revision ${last.rev}`}),
      el(
        "ol",
        {className: "steps"},
        ...steps.map(([name, t]) =>
          el(
            "li",
            {className: t ? "done" : ""},
            el("b", {textContent: name}),
            el("span", {textContent: t ? deviceTime(t) : "Not yet"}),
          ),
        ),
      ),
      el("p", {
        className: ["failed", "changed at site"].includes(last.state) ? "warn" : "",
        role: "status",
        textContent:
          STATE_TEXT[last.state] +
          (last.detail && last.state !== "applied" ? `: ${last.detail}` : "") +
          ".",
      }),
    );
    if (canEdit && last.state === "queued")
      out.append(
        el("button", {
          textContent: "Cancel this change",
          onclick: async () => {
            try {
              await api(`/api/admin/device/${encodeURIComponent(site)}/cancel`, {});
            } catch (e) {
              alert(e.message);
            }
            again();
          },
        }),
      );
  }
  return out;
}

// ---- the form, for Super Admins ----

/**
 * Makes the form.
 *
 * @param {object} d The answer of /api/device/SITE.
 * @param {string} site Site ID.
 * @param {function()} done Called when the server has taken a change.
 * @returns {?HTMLElement} Nothing if the site does not allow changes.
 */
function settingsForm(d, site, done) {
  if (d.remote !== "allowed" || !d.running) return null;
  const box = el("form", {className: "settings"}),
    radios = {};
  /** Makes a field for a number. */
  const num = (value, label, step, min, max) =>
    el("input", {
      type: "number",
      value: value === null ? "" : value,
      step,
      min,
      max,
      "aria-label": label,
    });

  /**
   * Fills the form with settings.
   *
   * @param {object} s Settings in canonical form.
   * @param {number} base The newest revision this is based on. The server refuses if there is a
   *     newer one.
   */
  function fill(s, base) {
    const parts = Object.entries(s.sdrs).map(([name, v]) => {
      const driver = d.running.limits[name] ? d.running.limits[name].driver : "";
      const rows = el("div", {className: "channels"});
      /** Adds the fields of one more frequency. */
      const add = (f = "", t = 162.2) => {
        const row = el(
          "div",
          {className: "channel"},
          el(
            "label",
            {},
            "Frequency in MHz",
            num(f, `${name} frequency in MHz`, "0.0001", 1, 6000),
          ),
          el("label", {}, "Tone in Hz", num(t, `${name} tone in Hz`, "0.1", 60, 260)),
          el("button", {
            type: "button",
            textContent: "Remove",
            onclick: () => {
              if (rows.children.length > 1) row.remove();
            },
          }),
        );
        row.querySelector("input").required = true;
        rows.append(row);
      };
      v.channels.forEach(([f, t]) => add(megahertz(f), t));
      const squelch = num(v.squelch_db, `${name} squelch`, "0.5", 0.5, 60),
        gain = num(v.gain, `${name} gain`, "0.1", -20, 120);
      const ppm = num(v.ppm, `${name} ppm`, "0.1", -200, 200),
        any = el("input", {type: "checkbox", checked: v.report_without_tone});
      gain.placeholder = "auto";
      radios[name] = () => ({
        squelch_db: Number(squelch.value),
        gain: gain.value === "" ? null : Number(gain.value),
        ppm: Number(ppm.value),
        report_without_tone: any.checked,
        channels: [...rows.children].map((row) => {
          const [f, t] = row.querySelectorAll("input");
          return [Math.round(Number(f.value) * 1e6), Number(t.value)];
        }),
      });
      return el(
        "fieldset",
        {},
        el("legend", {textContent: `${name} (${driver})`}),
        rows,
        el("button", {type: "button", textContent: "Add a frequency", onclick: () => add()}),
        el(
          "div",
          {className: "channel"},
          el("label", {}, "Squelch in dB", squelch),
          driver !== "hackrf" && el("label", {}, "Gain in dB (empty = auto)", gain),
          el("label", {}, "Correction in ppm", ppm),
        ),
        el("label", {className: "check"}, any, "Also report signals without the right tone"),
      );
    });
    // The settings that all SDRs share, and the reason.
    const longest = num(
      s.recording.max_s,
      "Longest recording in seconds (normally 300)",
      "1",
      1,
      36000,
    );
    const pre = num(s.recording.pre_s, "Seconds before a signal", "0.1", 0, 5);
    const reason = el("input", {
      maxLength: 300,
      minLength: 3,
      required: true,
      placeholder: "For example: jamming reported on the 2 m input",
    });
    const out = el("p", {className: "result"});
    out.setAttribute("role", "alert");
    const go = el("button", {textContent: "Send to the receiver"});
    box.replaceChildren(
      el("h3", {textContent: "Change the settings"}),
      ...parts,
      el(
        "div",
        {className: "channel"},
        el("label", {}, "Longest recording in seconds", longest),
        el("label", {}, "Seconds before a signal", pre),
      ),
      el(
        "label",
        {className: "reason"},
        "Reason, kept in the log with your name and network address",
        reason,
      ),
      out,
      el("p", {
        className: "small",
        textContent:
          "The radios stop for a few seconds while the receiver changes over. If they do not work with the new settings, it goes back by itself.",
      }),
      go,
    );
    // Collect everything in canonical form, and send it.
    box.onsubmit = async (e) => {
      e.preventDefault();
      out.className = "result";
      out.textContent = "";
      go.disabled = true;
      const settings = {
        sdrs: Object.fromEntries(Object.keys(s.sdrs).map((n) => [n, radios[n]()])),
        recording: {max_s: Number(longest.value), pre_s: Number(pre.value)},
      };
      try {
        await api(`/api/admin/device/${encodeURIComponent(site)}/settings`, {
          settings,
          base,
          reason: reason.value,
        });
        done();
      } catch (err) {
        out.className = "result bad";
        out.textContent = err.message;
      }
      go.disabled = false;
    };
  }
  // While a change is under way, go on from that one, and not from what the receiver still runs.
  const open = d.revisions.find((r) => OPEN_STATES.includes(r.state));
  fill(open ? open.settings : d.running.settings, d.base);
  box.fill = (s) => {
    fill(s, d.base);
    box.scrollIntoView({behavior: "smooth", block: "start"});
  };
  return box;
}

// ---- what happened ----

/**
 * Makes a section that can be opened.
 *
 * @param {string} name Tells the sections apart when the window is drawn again.
 * @param {string} title
 * @param {...Node} content
 */
function part(name, title, ...content) {
  const x = el("details", {}, el("summary", {textContent: title}), ...content);
  x.dataset.part = name;
  return x;
}

/**
 * Draws all changes that were ever ordered, with buttons that put their settings into the form.
 */
function revisions(d, form) {
  return part(
    "revisions",
    `Revisions (${d.revisions.length})`,
    ...(d.revisions.length
      ? d.revisions.map((r) =>
          el(
            "div",
            {className: "revision"},
            el("b", {textContent: `Revision ${r.rev}: ${STATE_TEXT[r.state]}`}),
            el("div", {textContent: r.summary}),
            el("div", {textContent: `Reason: ${r.reason}`}),
            el("div", {
              className: "small",
              textContent:
                `Ordered ${deviceTime(r.created)} by ${r.author}` +
                (r.ip ? ` from ${r.ip}` : "") +
                `. Sent: ${deviceTime(r.delivered)}. First check: ${deviceTime(r.applied)}. Confirmed: ${deviceTime(r.confirmed)}.` +
                (r.detail ? ` ${r.detail}.` : ""),
            }),
            el("div", {className: "small hash", textContent: `SHA-256 ${r.sha256}`}),
            form &&
              el("button", {
                type: "button",
                textContent: "Put these settings in the form",
                onclick: () => form.fill(r.settings),
              }),
            form &&
              el("button", {
                type: "button",
                textContent: "Put the settings before it in the form",
                onclick: () => form.fill(r.before),
              }),
          ),
        )
      : [el("p", {textContent: "No change was ever ordered from here."})]),
  );
}

/** Draws what happened to the device. */
function events(d) {
  return part(
    "events",
    `Events in 30 days (${d.events.length})`,
    el(
      "table",
      {},
      el(
        "tbody",
        {},
        ...d.events.map((e) =>
          el(
            "tr",
            {className: ["reboot", "offline"].includes(e.kind) ? "loud" : ""},
            el("td", {className: "num", textContent: deviceTime(e.time)}),
            el("td", {textContent: e.kind}),
            el("td", {textContent: e.detail}),
          ),
        ),
      ),
    ),
  );
}

/** Makes the links to the CSV files. */
function reports(site) {
  const link = (kind, text) =>
    el("a", {
      href: `/api/device/${encodeURIComponent(site)}/report.csv?kind=${kind}&days=30`,
      textContent: text,
    });
  return el(
    "p",
    {className: "small"},
    "Reports for 30 days (CSV): ",
    link("uptime", "uptime by day"),
    ", ",
    link("events", "events"),
    ", ",
    link("settings", "all revisions"),
  );
}
