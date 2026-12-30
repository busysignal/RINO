"use strict";
// Shared by all pages that need a login: the check before changes, logging out, logging out by
// itself after a time without activity (2.2), and the menu and tables on phones (2.4).

/**
 * Asks for the password again, and for a code if the user has an authenticator app. Resolves when
 * the server has accepted them.
 *
 * @param {boolean} app Whether the user has an authenticator app.
 * @returns {Promise<void>}
 */
function verify(app) {
  return new Promise((resolve, reject) => {
    const pass = el("input", {
      type: "password",
      id: "vp",
      autocomplete: "current-password",
      required: true,
    });
    const code = el("input", {
      id: "vc",
      inputMode: "numeric",
      autocomplete: "one-time-code",
      autocapitalize: "none",
      required: app,
    });
    const out = el("p", {className: "result"}),
      ok = el("button", {textContent: "Confirm"});
    out.setAttribute("role", "alert");
    let done = false;
    const form = el(
      "form",
      {
        onsubmit: async (e) => {
          e.preventDefault();
          ok.disabled = true;
          try {
            await api("/api/account/verify", {current: pass.value, code: code.value});
            done = true;
            box.close();
          } catch (err) {
            out.className = "result bad";
            out.textContent = err.message;
            code.value = "";
          }
          ok.disabled = false;
        },
      },
      el("label", {htmlFor: "vp", textContent: "Your password"}),
      pass,
      app && el("label", {htmlFor: "vc", textContent: "New code from your authenticator app"}),
      app && code,
      out,
      el(
        "div",
        {className: "row"},
        ok,
        el("button", {type: "button", textContent: "Cancel", onclick: () => box.close()}),
      ),
    );
    const box = el(
      "dialog",
      {},
      el("h2", {textContent: "Confirm that it is you"}),
      el("p", {
        textContent: app
          ? "Important changes need a new code from your authenticator app, once after each login."
          : "Changes to users, sites and settings need this from time to time.",
      }),
      form,
    );
    box.addEventListener("close", () => {
      box.remove();
      if (done) resolve();
      else reject(new Error("Not confirmed, so nothing was changed."));
    });
    document.body.append(box);
    box.showModal();
  });
}

// ---- logging out ----

// Every tab writes down when its user last did something, so that one busy tab keeps all of them.
const ACTIVE_KEY = "rino-active";
const TELL_S = 30; // the server hears of activity at most this often
const WARN_S = 60; // the question comes this long before the end
let logoutMinutes = 0; // from the server; 0 = never
let lastActive = Date.now(),
  lastTold = 0,
  warning = null;

/**
 * Ends the session and goes to the main page.
 *
 * @param {boolean} idle Whether this happens by itself, because nobody did anything.
 */
async function leave(idle) {
  try {
    await api("/logout" + (idle ? "?idle=1" : ""), {});
  } finally {
    location.href = idle ? "/#idle" : "/";
  }
}

/** Notes that the user did something, and tells the server now and then. */
function active() {
  lastActive = Date.now();
  try {
    localStorage.setItem(ACTIVE_KEY, String(lastActive));
  } catch {
    /* a private window: then this tab counts for itself */
  }
  if (warning) warning.close();
  if (lastActive - lastTold < TELL_S * 1000) return;
  lastTold = lastActive;
  api("/api/active", {})
    .then((a) => {
      logoutMinutes = a.logout_minutes;
    })
    .catch(() => {});
}

/** Every second: is it time to ask, or to log out? */
function watchTime() {
  if (!logoutMinutes) return;
  try {
    lastActive = Math.max(lastActive, Number(localStorage.getItem(ACTIVE_KEY)) || 0);
  } catch {
    /* see above */
  }
  const left = Math.ceil(logoutMinutes * 60 - (Date.now() - lastActive) / 1000);
  if (left <= 0) {
    logoutMinutes = 0;
    leave(true);
  } else if (left <= Math.min(WARN_S, logoutMinutes * 30)) {
    if (!warning) askToStay();
    warning.querySelector("b").textContent = `${left} seconds`;
  } else if (warning) warning.close(); // another tab was used
}

/** Shows the question. Any click or key press answers it. */
function askToStay() {
  const box = el(
    "dialog",
    {},
    el("h2", {textContent: "Are you still there?"}),
    el(
      "p",
      {},
      "You will be logged out in ",
      el("b", {}),
      ", because nothing was clicked or typed.",
    ),
    el(
      "div",
      {className: "row"},
      el("button", {textContent: "Stay logged in", onclick: active}),
      el("button", {textContent: "Log out now", onclick: () => leave(false)}),
    ),
  );
  box.addEventListener("cancel", active); // the Escape key
  box.addEventListener("close", () => {
    box.remove();
    warning = null;
  });
  document.body.append(box);
  box.showModal();
  warning = box;
}

$("logout").onclick = () => leave(false);
for (const kind of ["pointerdown", "keydown", "wheel", "touchstart"])
  addEventListener(
    kind,
    (e) => {
      if (!warning || !warning.contains(e.target)) active(); // the question has its own buttons
    },
    {passive: true, capture: true},
  );
setInterval(watchTime, 1000);
active();

// ---- 2.4: the menu, where the buttons of the heading are on phones ----

/**
 * Opens or closes the menu of the heading.
 *
 * @param {boolean} open
 */
function showMenu(open) {
  $("nav").classList.toggle("open", open);
  $("menu").setAttribute("aria-expanded", String(open));
}

$("menu").onclick = () => showMenu(!$("nav").classList.contains("open"));
document.addEventListener("click", (e) => {
  if (!e.target.closest("#nav, #menu")) showMenu(false);
});
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") showMenu(false);
});

/**
 * 2.6: adds links to pages that only some users have. The server names them.
 *
 * @param {{path: string, name: string}[]} [pages]
 */
function addPages(pages) {
  for (const p of pages || [])
    if (location.pathname !== p.path && !$("nav").querySelector(`a[href="${p.path}"]`))
      $("nav").prepend(el("a", {className: "button", href: p.path, textContent: p.name}));
}

// ---- 2.4: tables on phones ----

/**
 * Writes the heading of its column into every cell of a table. On a phone, style.css shows each row
 * as an entry of its own, with these words before the values.
 *
 * @param {HTMLTableElement} table
 */
function nameCells(table) {
  const heads = [...table.querySelectorAll("thead th")].map((th) => th.textContent);
  for (const row of table.querySelectorAll("tbody tr"))
    if (row.children.length === heads.length)
      [...row.children].forEach((td, i) => {
        td.dataset.label = heads[i];
      });
}
for (const table of document.querySelectorAll(".scroll table"))
  new MutationObserver(() => nameCells(table)).observe(table, {childList: true});
