"use strict";
// 2.4: the map page on phones. The panel becomes a sheet at the bottom edge that is pulled up over the
// map, its lists become tabs, and the buttons of the heading go into a menu. On computers nothing
// here changes the page. The same sizes are in style.css: change both together.

const SHEET = matchMedia("(max-width: 540px), (max-width: 760px) and (min-height: 501px)"),
  LYING = matchMedia("(min-width: 541px) and (max-height: 500px)"), // a phone on its side
  STEPS = ["closed", "half", "full"],
  TAP = 6; // a finger that moves less than this many pixels has tapped
let step = "closed";

/**
 * Computes the height of the sheet, without its handle.
 *
 * @param {string} name One of STEPS.
 * @returns {number} Pixels.
 */
function sheetHeight(name) {
  const room = document.querySelector("main").clientHeight - $("grip").offsetHeight;
  return Math.round({closed: 0, half: room * 0.5, full: room}[name]);
}

/**
 * Tells how much of the map the sheet covers, so that the map can show things above it.
 *
 * @returns {number} Pixels. 0 on computers.
 */
function covered() {
  // Behind the full sheet there is no useful map left: then the half one counts.
  return SHEET.matches ? sheetHeight(step === "full" ? "half" : step) : 0;
}

/**
 * Opens or closes the sheet.
 *
 * @param {string} name One of STEPS.
 */
function setSheet(name) {
  step = name;
  document.body.dataset.sheet = name;
  document.body.style.setProperty("--sheet", sheetHeight(name) + "px");
  if (SHEET.matches) $("grip").setAttribute("aria-expanded", String(name !== "closed"));
}

/** After a choice in the lists: makes sure that the map can be seen. */
function showMap() {
  if (SHEET.matches && step === "full") setSheet("half");
}

/** Writes the most important facts on the handle, where they are seen with the sheet closed. */
function summary() {
  const states = [...receivers.keys()].map(siteState),
    live = states.filter((x) => x === "live").length,
    online = states.filter((x) => x !== "off").length;
  $("now").textContent = live
    ? `${live} ${live === 1 ? "site receives" : "sites receive"} a signal`
    : "No signal now";
  $("now").classList.toggle("live", live > 0);
  $("online").textContent = `${online} of ${states.length} online`;
  $("tab-changes").hidden = $("changes").hidden;
  if ($("changes").hidden && document.body.dataset.tab === "changes") showTab("transmissions");
}

/**
 * Shows one of the lists.
 *
 * @param {string} name What follows "tab-" in the ID of its button.
 */
function showTab(name) {
  document.body.dataset.tab = name;
  for (const b of $("tabs").children)
    b.setAttribute("aria-pressed", String(b.id === "tab-" + name));
  $("panel").scrollTop = 0;
}

/**
 * Opens or closes the menu of the heading.
 *
 * @param {boolean} open
 */
function showMenu(open) {
  $("nav").classList.toggle("open", open);
  $("menu").setAttribute("aria-expanded", String(open));
}

/** Arranges the page for this size of screen: at the start, and when the phone is turned. */
function arrange() {
  const small = SHEET.matches || LYING.matches,
    grip = $("grip");
  // The footer needs room that a phone does not have. There it follows the lists.
  (small ? $("panel") : document.body).append($("copyright"));
  if (SHEET.matches) {
    grip.setAttribute("role", "button");
    grip.removeAttribute("aria-label"); // its words are read instead
    grip.removeAttribute("aria-valuenow");
    grip.removeAttribute("aria-orientation");
    grip.title = "Show or hide the lists";
  } else {
    grip.setAttribute("role", "separator");
    grip.setAttribute("aria-label", "Width of the panel");
    grip.setAttribute("aria-orientation", "vertical");
    grip.removeAttribute("aria-expanded");
    grip.title = "Drag to change the width. Double-click: normal width";
    setWidth(Number(kept("panel-width")) || PANEL_WIDTH, false);
  }
  showMenu(false);
  setSheet(step);
  if (map) map.invalidateSize({pan: false});
}

// ---- the handle ----
$("grip").addEventListener("pointerdown", (down) => {
  if (!SHEET.matches) return;
  const grip = $("grip"),
    from = $("panel").offsetHeight;
  let height = from,
    moved = false;
  grip.setPointerCapture(down.pointerId);
  const move = (e) => {
    if (Math.abs(e.clientY - down.clientY) > TAP) moved = true;
    if (!moved) return;
    document.body.classList.add("pulling");
    height = Math.max(0, Math.min(sheetHeight("full"), from + down.clientY - e.clientY));
    document.body.style.setProperty("--sheet", height + "px");
  };
  const end = (e) => {
    for (const [name, f] of [
      ["pointermove", move],
      ["pointerup", end],
      ["pointercancel", end],
    ])
      grip.removeEventListener(name, f);
    document.body.classList.remove("pulling");
    if (e.type === "pointercancel") setSheet(step);
    else if (!moved) setSheet(step === "closed" ? "half" : "closed");
    else {
      // A pull always leads at least one step on, also a short one. Otherwise the nearest step counts.
      const near = STEPS.reduce((a, b) =>
        Math.abs(sheetHeight(b) - height) < Math.abs(sheetHeight(a) - height) ? b : a,
      );
      const next = STEPS[STEPS.indexOf(step) + (height > from ? 1 : -1)] || step;
      setSheet(near === step && Math.abs(height - from) > 40 ? next : near);
    }
  };
  grip.addEventListener("pointermove", move);
  grip.addEventListener("pointerup", end);
  grip.addEventListener("pointercancel", end);
});
$("grip").addEventListener("keydown", (e) => {
  if (!SHEET.matches) return;
  const by = {ArrowUp: 1, ArrowDown: -1}[e.key];
  if (by) setSheet(STEPS[STEPS.indexOf(step) + by] || step);
  else if (e.key === "Enter" || e.key === " ") setSheet(step === "closed" ? "half" : "closed");
  else return;
  e.preventDefault();
});

// ---- the menu ----
$("menu").onclick = () => showMenu(!$("nav").classList.contains("open"));
document.addEventListener("click", (e) => {
  if (!e.target.closest("#nav, #menu")) showMenu(false);
});
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") showMenu(false);
});

// ---- start ----
for (const b of $("tabs").children)
  b.onclick = () => {
    showTab(b.id.slice(4));
    if (step === "closed") setSheet("half");
  };
SHEET.addEventListener("change", arrange);
LYING.addEventListener("change", arrange);
addEventListener("resize", () => setSheet(step)); // the address bar came or went
showTab("transmissions");
arrange();
