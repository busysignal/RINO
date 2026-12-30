"use strict";
// 2.6: the Signal Analysis page, for Super Admins and Super Users.

const MARKS = {"": "", ok: "Known OK", interference: "Possible interference"};
const COLORS = ["var(--accent)", "var(--listening)", "#ffffff", "#ffd166"]; // up to four curves
let state = null, // the last answer of the server
  rows = []; // recordings on the page, newest first
const ticked = new Map(); // ID -> recording, also of those that a filter hides
const open = new Set(); // IDs whose details are shown

/** Writes a moment in this browser's time. @param {number} t Unix seconds. @returns {string} */
const when = (t) =>
  new Date(t * 1000).toLocaleString([], {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
/** Writes a frequency. @param {number} hz @returns {string} */
const mhz = (hz) => (hz / 1e6).toFixed(4) + " MHz";
/** Writes bytes as gigabytes. @param {number} n @returns {string} */
const gb = (n) => (n / 1e9).toFixed(1) + " GB";
/** Writes a number, or a dash. @param {?number} v @param {number} n Digits. @param {string} u */
const num = (v, n, u) => (v === null || v === undefined ? "-" : v.toFixed(n) + u);
/** Says how many there are. @param {number} n @param {string} word @returns {string} */
const many = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;

/**
 * Shows the result of an action.
 *
 * @param {string} id Of the line for it.
 * @param {string} text
 * @param {boolean} good
 */
function say(id, text, good) {
  $(id).className = "result " + (good ? "good" : "bad");
  $(id).textContent = text;
}

/**
 * Makes a button that does something on the server and then loads the page again.
 *
 * @param {string} text On the button.
 * @param {string} result ID of the line for the result.
 * @param {function(): Promise<?string>} action Returns the text to show, or null if it was cancelled.
 * @returns {HTMLElement}
 */
function act(text, result, action) {
  return el("button", {
    type: "button",
    textContent: text,
    onclick: async (e) => {
      const b = e.currentTarget;
      b.disabled = true;
      try {
        const done = await action();
        if (done) {
          say(result, done, true);
          await load();
        }
      } catch (err) {
        say(result, err.message, false);
      }
      b.disabled = false;
    },
  });
}

/**
 * Asks for a text in a dialog.
 *
 * @param {string} title
 * @param {{name: string, label: string, value: string, options: ?string[][]}[]} fields With options:
 *     a list of [value, text] to choose from.
 * @param {string} hint What it means.
 * @returns {Promise<?object>} The values, or null if it was cancelled.
 */
function askFor(title, fields, hint) {
  return new Promise((resolve) => {
    let answer = null;
    const form = el(
      "form",
      {
        onsubmit: (e) => {
          e.preventDefault();
          answer = Object.fromEntries(fields.map((f) => [f.name, form.elements[f.name].value]));
          box.close();
        },
      },
      ...fields.flatMap((f) => [
        el("label", {htmlFor: "ask-" + f.name, textContent: f.label}),
        f.options
          ? el(
              "select",
              {id: "ask-" + f.name, name: f.name},
              ...f.options.map(([value, text]) =>
                el("option", {value, textContent: text, selected: value === f.value}),
              ),
            )
          : el("input", {
              id: "ask-" + f.name,
              name: f.name,
              value: f.value,
              maxLength: f.most || 60,
            }),
      ]),
      el(
        "div",
        {className: "row"},
        el("button", {textContent: "Save"}),
        el("button", {type: "button", textContent: "Cancel", onclick: () => box.close()}),
      ),
    );
    const box = el(
      "dialog",
      {},
      el("h2", {textContent: title}),
      el("p", {textContent: hint}),
      form,
    );
    box.addEventListener("close", () => {
      box.remove();
      resolve(answer);
    });
    document.body.append(box);
    box.showModal();
  });
}

// ---- the key-up as a picture ----

/**
 * Draws how the frequency settles after the key-up, for one or more recordings.
 *
 * @param {{name: string, curve: number[]}[]} list At most four.
 * @returns {HTMLElement}
 */
function curves(list) {
  const W = 640,
    H = 220,
    L = 58,
    B = 30,
    N = 60; // milliseconds that are shown: later on there is only the voice
  const top = Math.max(500, ...list.flatMap((c) => c.curve.slice(0, N).map(Math.abs))) * 1.08;
  const x = (ms) => L + (ms / N) * (W - L - 8),
    y = (hz) => 8 + ((top - hz) / (2 * top)) * (H - B - 8);
  const svg = (tag, props, ...kids) => {
    const e = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [k, v] of Object.entries(props)) e.setAttribute(k, v);
    e.append(...kids);
    return e;
  };
  const step = [200, 500, 1000, 2000, 5000].find((s) => top / s <= 3) || 10000;
  const lines = [];
  for (let hz = -Math.floor(top / step) * step; hz <= top; hz += step)
    lines.push(
      svg("line", {
        x1: L,
        x2: W - 8,
        y1: y(hz),
        y2: y(hz),
        stroke: "var(--line)",
        "stroke-width": hz ? 0.5 : 1.5,
      }),
      svg("text", {x: L - 6, y: y(hz) + 4, "text-anchor": "end"}, String(hz)),
    );
  for (let ms = 0; ms <= N; ms += 10)
    lines.push(svg("text", {x: x(ms), y: H - 10, "text-anchor": "middle"}, String(ms)));
  const names = list.map((c) => c.name).join(", ");
  return el(
    "figure",
    {className: "curves"},
    svg(
      "svg",
      {
        viewBox: `0 0 ${W} ${H}`,
        role: "img",
        "aria-label": `Frequency in the first ${N} milliseconds after the key-up: ${names}`,
      },
      ...lines,
      ...list.map((c, i) =>
        svg("polyline", {
          points: c.curve
            .slice(0, N)
            .map((v, ms) => `${x(ms + 0.5).toFixed(1)},${y(v).toFixed(1)}`)
            .join(" "),
          fill: "none",
          stroke: COLORS[i],
          "stroke-width": 2.5,
        }),
      ),
    ),
    el(
      "figcaption",
      {},
      "Frequency in Hz against its final value, in the first 60 ms after the key-up. ",
      ...(list.length > 1
        ? list.map((c, i) =>
            el("span", {className: "key"}, el("i", {style: `background:${COLORS[i]}`}), c.name),
          )
        : []),
    ),
  );
}

/**
 * Lists the measured values of a recording.
 *
 * @param {object} r The recording.
 * @returns {string[][]} [name, value]
 */
function values(r) {
  const p = r.print || {},
    k = p.keyup || {};
  return [
    [
      "Carrier error",
      `${num(p.offset_hz, 0, " Hz")} (${num(p.offset_hz && (p.offset_hz / r.frequency) * 1e6, 2, " ppm")})`,
    ],
    ["Drift", num(p.drift_hz, 1, " Hz")],
    ["CTCSS tone", num(p.tone_hz, 3, " Hz")],
    ["Tone deviation", num(p.tone_dev_hz, 0, " Hz")],
    ["Voice deviation", num(p.voice_dev_hz, 0, " Hz")],
    [
      "Steady oscillations",
      (p.lines || []).map(([f, d]) => `${f} Hz (${d.toFixed(0)})`).join(", ") || "none found",
    ],
    ["Power rises in", num(k.rise_ms, 1, " ms")],
    ["Settled after", num(k.settle_ms, 0, " ms")],
    ["Largest swing", num(k.peak_hz, 0, " Hz")],
  ];
}

// ---- recordings ----

/**
 * Says what happened to the files of a recording.
 *
 * @param {object} r The recording.
 * @returns {string}
 */
function files(r) {
  const iq = {
    stored: `IQ ${(r.iq_bytes / 1e6).toFixed(1)} MB`,
    deleted: "IQ deleted",
    held: "IQ not uploaded: daily limit of the site",
    missing: "IQ missing",
  }[r.iq_state];
  const up = {stored: "key-up", deleted: "key-up deleted"}[r.keyup_state];
  return [iq || "no IQ yet", up || "no key-up", r.archived && "in the archive"]
    .filter(Boolean)
    .join(", ");
}

/**
 * 3.0: lists all fingerprints that a recording ever had, in place of the button.
 *
 * @param {object} r The recording.
 * @param {HTMLElement} at The button.
 */
async function earlier(r, at) {
  const found = await api(`/api/analysis/prints/${encodeURIComponent(r.id)}`);
  at.replaceWith(
    el(
      "ul",
      {},
      ...found.prints.map((p) =>
        el(
          "li",
          {},
          `Version ${p.n}, method ${p.v}, ${p.came ? when(p.came) : "before 3.0"}` +
            `${p.software ? ", " + p.software : ""}${p.used ? ", in use " : " "}`,
          !p.used &&
            el("button", {
              type: "button",
              textContent: "Use this one",
              onclick: async (e) => {
                try {
                  await api("/api/analysis/prints", {id: r.id, n: p.n});
                  location.reload();
                } catch (err) {
                  e.target.replaceWith(err.message);
                }
              },
            }),
        ),
      ),
    ),
  );
}

/**
 * Makes the row with the details of a recording.
 *
 * @param {object} r The recording.
 * @returns {HTMLElement}
 */
function details(r) {
  const p = r.print;
  return el(
    "tr",
    {className: "edit"},
    el(
      "td",
      {colSpan: 8},
      el(
        "div",
        {className: "facts"},
        el(
          "dl",
          {},
          ...[
            ["GUID", r.guid],
            ["Receiver", `${r.site_id} ${r.sdr}, ${r.site_name || ""}`],
            ["Files", files(r)],
            ["Signal", num(r.snr_avg_db, 0, " dB above the noise")],
            ...(p ? values(r) : [["Fingerprint", "not here yet"]]),
            ...(r.versions > 1 ? [["Fingerprint versions", r.versions]] : []),
            ...(r.outdated
              ? [
                  [
                    "Please check",
                    "The fingerprint has changed since this recording was put with its transmitter.",
                  ],
                ]
              : []),
          ].flatMap(([k, v]) => [el("dt", {textContent: k}), el("dd", {textContent: v})]),
        ),
        el(
          "div",
          {},
          r.iq_state === "stored" &&
            el("audio", {
              controls: true,
              preload: "none",
              src: `/api/reception/${encodeURIComponent(r.id)}/audio.wav`,
            }),
          p && p.keyup && curves([{name: r.site_id, curve: p.keyup.curve}]),
          (r.iq_state === "stored" || r.keyup_state === "stored" || p) &&
            el("a", {
              href: `/api/analysis/recording/${encodeURIComponent(r.id)}`,
              download: "",
              textContent: "Download IQ, key-up and fingerprint",
            }),
          r.versions > 1 &&
            el("button", {
              type: "button",
              textContent: "Earlier fingerprints",
              onclick: (e) => earlier(r, e.target).catch(console.error),
            }),
        ),
      ),
    ),
  );
}

/** Draws the table of recordings, and the bar with what can be done with the ticked ones. */
function draw() {
  const head = ["", "When", "Site", "Frequency", "Measured", "Transmitter", "Mark", ""];
  $("recordings").replaceChildren(
    el("thead", {}, el("tr", {}, ...head.map((t) => el("th", {textContent: t})))),
    el(
      "tbody",
      {},
      ...rows.flatMap((r) => {
        const p = r.print || {};
        return [
          el(
            "tr",
            {className: ticked.has(r.id) ? "on" : ""},
            el(
              "td",
              {},
              el("input", {
                type: "checkbox",
                checked: ticked.has(r.id),
                "aria-label": `${r.site_id}, ${when(r.start)}`,
                onchange: (e) => {
                  if (e.target.checked) ticked.set(r.id, r);
                  else ticked.delete(r.id);
                  draw();
                },
              }),
            ),
            el(
              "td",
              {},
              when(r.start),
              el("div", {className: "small", textContent: num(r.duration, 1, " s")}),
            ),
            el("td", {textContent: r.site_id}),
            el("td", {textContent: mhz(r.frequency)}),
            el(
              "td",
              {},
              r.print
                ? `${num((p.offset_hz / r.frequency) * 1e6, 2, " ppm")}, ${num(p.tone_hz, 2, " Hz")}`
                : "waits for the receiver",
              p.keyup && el("div", {className: "small", textContent: "with key-up"}),
            ),
            el(
              "td",
              {},
              r.transmitter && el("b", {textContent: r.transmitter}),
              r.transmitter_name && el("div", {textContent: r.transmitter_name}),
            ),
            el(
              "td",
              {},
              el("span", {
                className: r.mark === "interference" ? "warn" : "",
                textContent: MARKS[r.mark],
              }),
              r.test_radio && el("div", {textContent: "Test radio: " + r.test_radio}),
            ),
            el(
              "td",
              {},
              el("button", {
                type: "button",
                textContent: open.has(r.id) ? "Close" : "Open",
                "aria-expanded": String(open.has(r.id)),
                onclick: () => {
                  if (!open.delete(r.id)) open.add(r.id);
                  draw();
                },
              }),
            ),
          ),
          open.has(r.id) ? details(r) : "",
        ];
      }),
      rows.length ? "" : el("tr", {}, el("td", {colSpan: 8, textContent: "No recording fits."})),
    ),
  );
  const n = ticked.size;
  $("ticked").textContent = n
    ? many(n, "recording") + " ticked"
    : "Tick recordings to work with them";
  for (const b of $("bar").querySelectorAll("button")) b.disabled = !n;
  $("notsame").disabled = n < 2 && ![...ticked.values()].some((r) => r.transmitter);
  $("compare").disabled = n < 2 || n > 4;
}

/** Reads the filters. @returns {object} */
function filters() {
  const day = (id, plus) => {
    if (!$(id).value) return "";
    const [y, m, d] = $(id).value.split("-").map(Number);
    return new Date(y, m - 1, d + plus).getTime() / 1000;
  };
  return {
    from: day("ffrom", 0),
    to: day("fto", 1),
    frequency: $("ffrequency").value,
    site: $("fsite").value,
    mark: $("fmark").value,
    transmitter: $("ftransmitter").value,
  };
}

/**
 * Fills a list to choose from, and keeps what was chosen.
 *
 * @param {string} id
 * @param {string} all Text for no choice.
 * @param {string[][]} options [value, text]
 */
function fill(id, all, options) {
  const old = $(id).value;
  $(id).replaceChildren(
    el("option", {value: "", textContent: all}),
    ...options.map(([value, textContent]) => el("option", {value, textContent})),
  );
  $(id).value = options.some(([v]) => String(v) === old) ? old : "";
}

/** Loads recordings and transmitters, and draws them. @param {boolean} [older] Add to the list. */
async function load(older) {
  const q = Object.entries({...filters(), before: older === true ? rows.at(-1).start : ""}).filter(
    ([, v]) => v !== "",
  );
  state = await api("/api/analysis?" + new URLSearchParams(q));
  setTitle(state.brand, "Signal Analysis");
  $("who").textContent = state.user;
  $("admin").hidden = !state.admin;
  rows = older === true ? rows.concat(state.recordings) : state.recordings;
  for (const r of rows) if (ticked.has(r.id)) ticked.set(r.id, r);
  $("more").hidden = !state.more;
  if (older !== true) {
    $("count").textContent =
      many(state.count, "recording") +
      (state.waiting ? `. ${many(state.waiting, "fingerprint")} not here yet` : "") +
      ". Recordings from before version 2.5 have no GUID and are not listed.";
    fill(
      "ffrequency",
      "All",
      state.frequencies.map((f) => [f, mhz(f)]),
    );
    fill(
      "fsite",
      "All",
      state.sites.map((s) => [s, s]),
    );
    fill(
      "ftransmitter",
      "All",
      state.transmitters.map((x) => [x.code, x.code + (x.name ? ": " + x.name : "")]),
    );
  }
  draw();
  drawTransmitters();
  drawImports();
  const s = state.storage;
  $("space").textContent =
    `Recordings use ${gb(s.used)} of ${gb(s.budget)}, of which ${gb(s.protected)} are marked as possible interference. ` +
    `When the space is used up, the oldest go to the archive (${gb(s.archive)} of ${gb(s.archive_budget)}) and are deleted there after ${s.archive_days} days. ` +
    "Recordings marked as possible interference go last. GUIDs, fingerprints and marks stay.";
  loadGroups();
}

// ---- suggestions ----

/** Loads the suggested groups, and draws them. */
async function loadGroups() {
  let g;
  try {
    g = await api("/api/analysis/groups");
  } catch (e) {
    say("groupresult", e.message, false);
    return;
  }
  $("noticebox").hidden = !g.notices.length;
  $("noticelist").replaceChildren(
    ...g.notices.map((n) =>
      el(
        "li",
        {},
        el("b", {textContent: n.transmitter + (n.name ? ` (${n.name})` : "")}),
        `: ${when(n.start)}, ${mhz(n.frequency)}, heard by ${n.sites.join(", ")}. Score ${Math.round(n.score * 100)} of 100.`,
      ),
    ),
  );
  $("groups").replaceChildren(
    ...(g.groups.length ? g.groups.map(group) : [el("p", {textContent: "No suggestions now."})]),
    g.more_groups
      ? el("p", {textContent: `${g.more_groups} more groups follow after these.`})
      : "",
  );
  const sdrs = Object.entries(g.sdrs);
  $("sdrs").textContent = sdrs.length
    ? "Frequency error of each SDR, worked out from transmissions that several sites heard, and taken into account: " +
      sdrs.map(([n, e]) => `${n} ${e.ppm > 0 ? "+" : ""}${e.ppm.toFixed(2)} ppm`).join(", ") +
      "."
    : "";
}

/**
 * Draws one suggested group.
 *
 * @param {object} g From the server.
 * @returns {HTMLElement}
 */
function group(g) {
  const ids = g.transmissions.flatMap((t) => t.ids);
  const words = g.why.map((w) =>
    el("li", {
      className: w.weight < 0 ? "against" : "",
      textContent: `${w.name}: ${w.weight > 1 ? "fits well" : w.weight > 0 ? "fits" : w.weight > -2 ? "differs a little" : "differs"}`,
    }),
  );
  return el(
    "div",
    {className: "group"},
    el("h3", {
      textContent: g.transmitter
        ? `${many(g.transmissions.length, "transmission")} like ${g.transmitter}${g.name ? ` (${g.name})` : ""}`
        : `${many(g.transmissions.length, "transmission")} from one possible new transmitter`,
    }),
    el("p", {}, el("b", {textContent: `Score ${Math.round(g.score * 100)} of 100`})),
    el("ul", {className: "why"}, ...words),
    el(
      "details",
      {},
      el("summary", {textContent: "Show the transmissions"}),
      el(
        "ul",
        {},
        ...g.transmissions.map((t) =>
          el("li", {
            textContent:
              `${when(t.start)}, ${mhz(t.frequency)}, ${num(t.duration, 1, " s")}, ${t.sites.join(", ")}` +
              (t.marks.length ? `. ${t.marks.map((m) => MARKS[m]).join(", ")}` : ""),
          }),
        ),
      ),
    ),
    el(
      "div",
      {className: "row"},
      act(
        g.transmitter ? "Yes, add them" : "Yes, the same transmitter",
        "groupresult",
        async () => {
          const r = await api("/api/analysis/transmitter", {
            action: g.transmitter ? "add" : "create",
            code: g.transmitter,
            ids,
          });
          return `${many(ids.length, "recording")} put into ${r.code}.`;
        },
      ),
      act("No", "groupresult", async () => {
        await api("/api/analysis/transmitter", {action: "separate", code: g.transmitter, ids});
        return "This is not suggested again.";
      }),
      el("button", {
        type: "button",
        textContent: "Look at them one by one",
        onclick: async () => {
          for (const id of ["ffrom", "fto", "ffrequency", "fsite", "fmark", "ftransmitter"])
            $(id).value = "";
          await load();
          ticked.clear();
          for (const r of rows) if (ids.includes(r.id)) ticked.set(r.id, r);
          draw();
          $("recordingbox").scrollIntoView();
        },
      }),
    ),
  );
}

/** Draws the table of transmitters. */
function drawTransmitters() {
  const head = ["ID", "Name", "Heard", "Frequencies", "Marks", ""];
  $("transmitters").replaceChildren(
    el("thead", {}, el("tr", {}, ...head.map((t) => el("th", {textContent: t})))),
    el(
      "tbody",
      {},
      ...(state.transmitters.length
        ? state.transmitters.map((x) =>
            el(
              "tr",
              {},
              el("td", {}, el("b", {textContent: x.code})),
              el(
                "td",
                {},
                x.name || "-",
                x.note && el("div", {className: "small", textContent: x.note}),
              ),
              el(
                "td",
                {},
                `${many(x.transmissions, "transmission")}, ${many(x.sites, "site")}`,
                el("div", {
                  className: "small",
                  textContent: `${when(x.first)} to ${when(x.last)}`,
                }),
              ),
              el("td", {
                textContent: x.frequencies
                  .split(",")
                  .map((f) => mhz(Number(f)))
                  .join(", "),
              }),
              el("td", {
                textContent:
                  [
                    x.interference && `${x.interference} possible interference`,
                    x.ok && `${x.ok} known OK`,
                  ]
                    .filter(Boolean)
                    .join(", ") || "none",
              }),
              el(
                "td",
                {className: "buttons"},
                el("button", {
                  type: "button",
                  textContent: "Recordings",
                  onclick: async () => {
                    for (const id of ["ffrom", "fto", "ffrequency", "fsite", "fmark"])
                      $(id).value = "";
                    $("ftransmitter").value = x.code;
                    await load();
                    $("recordingbox").scrollIntoView();
                  },
                }),
                act("Name", "txresult", async () => {
                  const a = await askFor(
                    x.code,
                    [
                      {name: "name", label: "Name or callsign", value: x.name},
                      {name: "note", label: "Note", value: x.note, most: 1000},
                    ],
                    "Only Super Admins and Super Users see it. A name is possible after at least two different transmissions were matched. A match is not proof of who transmitted.",
                  );
                  if (!a) return null;
                  await api("/api/analysis/transmitter", {action: "describe", code: x.code, ...a});
                  return "Saved.";
                }),
                state.transmitters.length > 1 &&
                  act("Merge", "txresult", async () => {
                    const others = state.transmitters.filter((o) => o.code !== x.code);
                    const a = await askFor(
                      `Merge ${x.code}`,
                      [
                        {
                          name: "into",
                          label: "Put all its recordings into",
                          value: others[0].code,
                          options: others.map((o) => [
                            o.code,
                            o.code + (o.name ? ": " + o.name : ""),
                          ]),
                        },
                      ],
                      `${x.code} then ends. Its name is not kept.`,
                    );
                    if (!a) return null;
                    await api("/api/analysis/transmitter", {action: "merge", code: x.code, ...a});
                    return `${x.code} went into ${a.into}.`;
                  }),
              ),
            ),
          )
        : [
            el(
              "tr",
              {},
              el("td", {
                colSpan: 6,
                textContent:
                  "None yet. Confirm a suggestion, or tick recordings below and choose Same transmitter.",
              }),
            ),
          ]),
    ),
  );
}

// ---- what can be done with ticked recordings ----

/**
 * Connects a button of the bar with an action.
 *
 * @param {string} id
 * @param {function(string[]): Promise<?string>} action Gets the IDs. Returns the text to show, or null.
 */
function bar(id, action) {
  $(id).onclick = async () => {
    try {
      const done = await action([...ticked.keys()]);
      if (!done) return;
      ticked.clear();
      await load();
      say("recresult", done, true);
    } catch (e) {
      say("recresult", e.message, false);
    }
  };
}
for (const [id, mark] of [
  ["markok", "ok"],
  ["markbad", "interference"],
  ["marknone", ""],
])
  bar(id, async (ids) => {
    await api("/api/analysis/mark", {ids, mark});
    return `${many(ids.length, "recording")}: ${MARKS[mark] || "mark removed"}. No other recording was changed.`;
  });
bar("test", async (ids) => {
  const a = await askFor(
    "Test radio",
    [{name: "test_radio", label: "Which radio, such as Radio A", value: "", most: 40}],
    "For test transmissions with a known radio. It shows later how often the matching is right. Empty removes the label.",
  );
  if (!a) return null;
  await api("/api/analysis/mark", {ids, ...a});
  return a.test_radio ? `Labeled as ${a.test_radio}.` : "Label removed.";
});
bar("same", async (ids) => {
  const codes = [...new Set([...ticked.values()].map((r) => r.transmitter).filter(Boolean))];
  let code = codes[0];
  if (state.transmitters.length) {
    const a = await askFor(
      "The same transmitter",
      [
        {
          name: "code",
          label: "Put them into",
          value: code || "",
          options: [
            ["", "A new transmitter"],
            ...state.transmitters.map((x) => [x.code, x.code + (x.name ? ": " + x.name : "")]),
          ],
        },
      ],
      "Recordings that belong to another transmitter move.",
    );
    if (!a) return null;
    code = a.code;
  }
  const r = await api("/api/analysis/transmitter", {action: code ? "add" : "create", code, ids});
  return `${many(ids.length, "recording")} put into ${r.code}.`;
});
bar("notsame", async (ids) => {
  const inside = [...ticked.values()].filter((r) => r.transmitter).map((r) => r.id);
  if (inside.length) await api("/api/analysis/transmitter", {action: "remove", ids: inside});
  else await api("/api/analysis/transmitter", {action: "separate", ids});
  return inside.length
    ? `${many(inside.length, "recording")} taken out of the transmitter.`
    : "They are not suggested together again.";
});
$("untick").onclick = () => {
  ticked.clear();
  $("comparison").replaceChildren();
  draw();
};
$("compare").onclick = () => {
  const list = [...ticked.values()].slice(0, 4);
  const name = (r) => `${r.site_id}, ${when(r.start)}`;
  const up = list.filter((r) => r.print && r.print.keyup);
  const all = list.map(values);
  $("comparison").replaceChildren(
    el(
      "div",
      {className: "group"},
      el("h3", {textContent: "Comparison"}),
      up.length
        ? curves(up.map((r) => ({name: name(r), curve: r.print.keyup.curve})))
        : el("p", {textContent: "None of them has a key-up."}),
      el(
        "div",
        {className: "wide"},
        el(
          "table",
          {},
          el("tr", {}, el("th", {}), ...list.map((r) => el("th", {textContent: name(r)}))),
          ...all[0].map(([k], i) =>
            el(
              "tr",
              {},
              el("th", {textContent: k}),
              ...all.map((v) => el("td", {textContent: v[i][1]})),
            ),
          ),
        ),
      ),
      el("p", {
        className: "hint",
        textContent:
          "The carrier error still contains the error of each SDR. Compare it only within one site, or see the suggestions above.",
      }),
    ),
  );
};

// ---- export and results ----

onSubmit($("export"), async () => {
  const chosen = $("ewhat").value === "ticked";
  if ((chosen || $("eiq").value === "ticked") && !ticked.size && chosen)
    throw new Error("No recording is ticked.");
  const r = await api("/api/analysis/export", {
    filters: chosen ? {} : filters(),
    ids: chosen ? [...ticked.keys()] : null,
    iq: $("eiq").value,
    iq_ids: [...ticked.keys()],
    part_mb: Number($("esize").value),
  });
  $("exportfiles").replaceChildren(
    ...r.files.map((f, i) =>
      el(
        "li",
        {},
        el("a", {
          href: f.url,
          download: "",
          textContent: `Download file ${i + 1} of ${r.files.length} (${(f.bytes / 1e6).toFixed(1)} MB)`,
        }),
      ),
    ),
  );
  return (
    `${many(r.recordings, "recording")}, ${r.with_iq} with the IQ of the whole signal. The files can be downloaded for one hour.` +
    (r.limited ? " Only the newest 5000 fit into one export." : "")
  );
});
onSubmit($("import"), async (f) => {
  const file = $("ifile").files[0];
  let body;
  try {
    body = JSON.parse(await file.text());
  } catch {
    throw new Error("This is not a results file.");
  }
  const r = await api("/api/analysis/import", body);
  f.reset();
  await load();
  return `${many(r.groups, "group")} found. Nothing is changed until you accept them below.`;
});

/** Draws the results files with their groups. */
function drawImports() {
  const decide = (id, g, action) => async () => {
    const r = await api("/api/analysis/decide", {id, group: g, action});
    return (
      `${many(r.count, "group")} done.` +
      (r.problems.length ? " Left open: " + r.problems.join(" ") : "")
    );
  };
  $("imports").replaceChildren(
    ...state.imports.map((m) => {
      const left = m.body.groups.filter((_, i) => !m.decided[i]).length;
      return el(
        "details",
        {open: left > 0, className: "group"},
        el("summary", {
          textContent: `${m.body.name}, uploaded ${when(m.time)} by ${m.by}: ${left ? many(left, "group") + " to decide" : "all decided"}`,
        }),
        m.body.note && el("p", {textContent: m.body.note}),
        el(
          "div",
          {className: "row"},
          left ? act("Accept all", "importresult", decide(m.id, "all", "accept")) : "",
          Object.keys(m.decided).length
            ? act("Take all decisions back", "importresult", decide(m.id, "all", "undo"))
            : "",
        ),
        el(
          "ul",
          {className: "results"},
          ...m.body.groups.map((g, i) => {
            const d = m.decided[i];
            return el(
              "li",
              {},
              el("b", {textContent: g.name}),
              `: ${many(g.members.length, "recording")}` +
                (g.unknown ? ` (${g.unknown} not on this server)` : "") +
                (g.transmitter ? `, for ${g.transmitter}` : "") +
                (g.score === null ? "" : `, score ${Math.round(g.score * 100)} of 100`),
              g.why && el("div", {className: "small", textContent: g.why}),
              el(
                "div",
                {className: "row"},
                ...(d
                  ? [
                      el("span", {
                        textContent:
                          d.state === "accepted"
                            ? `Accepted as ${d.transmitter} by ${d.by}`
                            : `Rejected by ${d.by}`,
                      }),
                      act("Take back", "importresult", decide(m.id, i, "undo")),
                    ]
                  : [
                      act("Accept", "importresult", decide(m.id, i, "accept")),
                      act("Reject", "importresult", decide(m.id, i, "reject")),
                    ]),
              ),
            );
          }),
        ),
      );
    }),
  );
}

// ---- start ----
$("filters").addEventListener("submit", (e) => e.preventDefault());
$("filters").addEventListener("change", () =>
  load().catch((e) => say("recresult", e.message, false)),
);
$("more").onclick = () => load(true).catch((e) => say("recresult", e.message, false));
$("refresh").onclick = () => load().catch((e) => say("groupresult", e.message, false));
load().catch((e) => say("recresult", e.message, false));
