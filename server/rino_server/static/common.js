"use strict";
// Shared by all pages.
const $ = (id) => document.getElementById(id);

// Builds an element. Text is always set as text, never as HTML.
function el(tag, props = {}, ...children) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (k in e) e[k] = v;
    else e.setAttribute(k, v);
  }
  e.append(...children.filter((c) => c !== null && c !== undefined && c !== false));
  return e;
}

async function api(path, body) {
  const r = await fetch(path, body === undefined ? {} : {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)});
  if (r.status === 401 && !path.startsWith("/login")) { location.href = "/"; throw new Error("Please log in."); }
  const text = await r.text();
  let data = null;
  try { data = JSON.parse(text); } catch { /* a plain message */ }
  if (r.status === 403 && data && data.verify) {      // users, sites and settings: is it really you?
    await verify(data.app !== false);
    return api(path, body);
  }
  if (!r.ok) throw new Error((data && data.error) || text || "The server did not answer.");
  return data;
}

// Asks for the password again, and for a code if the user has an authenticator app. Resolves when the server has accepted them.
function verify(app) {
  return new Promise((resolve, reject) => {
    const pass = el("input", {type: "password", id: "vp", autocomplete: "current-password", required: true});
    const code = el("input", {id: "vc", inputMode: "numeric", autocomplete: "one-time-code", autocapitalize: "none", required: app});
    const out = el("p", {className: "result"}), ok = el("button", {textContent: "Confirm"});
    out.setAttribute("role", "alert");
    let done = false;
    const form = el("form", {onsubmit: async (e) => {
      e.preventDefault();
      ok.disabled = true;
      try {
        await api("/api/account/verify", {current: pass.value, code: code.value});
        done = true;
        box.close();
      } catch (err) { out.className = "result bad"; out.textContent = err.message; code.value = ""; }
      ok.disabled = false;
    }}, el("label", {htmlFor: "vp", textContent: "Your password"}), pass,
      app && el("label", {htmlFor: "vc", textContent: "New code from your authenticator app"}), app && code, out,
      el("div", {className: "row"}, ok, el("button", {type: "button", textContent: "Cancel", onclick: () => box.close()})));
    const box = el("dialog", {}, el("h2", {textContent: "Confirm that it is you"}),
      el("p", {textContent: "Changes to users, sites and settings need this once every 15 minutes."}), form);
    box.addEventListener("close", () => { box.remove(); if (done) resolve(); else reject(new Error("Not confirmed, so nothing was changed.")); });
    document.body.append(box);
    box.showModal();
  });
}

// "RINO W2DQ - Repeater Input ..." becomes the name plate and the words after it.
function setTitle(title, page) {
  const [mark, ...rest] = title.split(" - ");
  $("mark").textContent = mark;
  if ($("title")) $("title").textContent = page || rest.join(" - ");
  document.title = page ? `${page} - ${mark}` : title;
}

// Runs a form's action. Shows the result under the form, and prevents double clicks.
function onSubmit(form, action) {
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const out = form.querySelector(".result"), button = form.querySelector("button[type=submit], button:not([type])");
    out.className = "result"; out.textContent = "";
    button.disabled = true;
    try {
      const done = await action(form);
      if (done) { out.className = "result good"; out.textContent = done; }
    } catch (err) {
      out.className = "result bad"; out.textContent = err.message;
    }
    button.disabled = false;
  });
}

if ($("logout")) $("logout").onclick = async () => { await api("/logout", {}); location.href = "/"; };
