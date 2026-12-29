"use strict";
/**
 * Returns the element with this ID. Shared by all pages.
 *
 * @param {string} id
 * @returns {HTMLElement}
 */
const $ = (id) => document.getElementById(id);

/**
 * Builds an element. Text is always set as text, never as HTML.
 *
 * @param {string} tag Such as "div".
 * @param {object} props Properties and attributes. Names that start with "on" are events.
 * @param {...(Node|string|null|false)} children What goes into it. Nothing is made of null and
 *     false.
 * @returns {HTMLElement}
 */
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

/**
 * Talks to the server. Goes to the login when the session is over, and asks for the password when
 * a change needs it.
 *
 * @param {string} path Address, such as "/api/state".
 * @param {object} [body] What to send. Without it, the request is a GET.
 * @returns {Promise<object>} The answer.
 * @throws {Error} With a text for people, if the server refuses.
 */
async function api(path, body) {
  const r = await fetch(
    path,
    body === undefined
      ? {}
      : {
          method: "POST",
          headers: {"Content-Type": "application/json"},
          body: JSON.stringify(body),
        },
  );
  if (r.status === 401 && !path.startsWith("/login")) {
    location.href = "/";
    throw new Error("Please log in.");
  }
  const text = await r.text();
  let data = null;
  try {
    data = JSON.parse(text);
  } catch {
    /* a plain message */
  }
  if (r.status === 403 && data && data.verify) {
    // users, sites and settings: is it really you?
    await verify(data.app !== false);
    return api(path, body);
  }
  if (!r.ok) throw new Error((data && data.error) || text || "The server did not answer.");
  return data;
}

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
        textContent: "Changes to users, sites and settings need this once every 15 minutes.",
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

/**
 * "RINO W2DQ - Repeater Input ..." becomes the name plate and the words after it.
 *
 * @param {string} title The title from server.conf.
 * @param {string} [page] Name of this page, instead of the words.
 */
function setTitle(title, page) {
  const [mark, ...rest] = title.split(" - ");
  $("mark").textContent = mark;
  if ($("title")) $("title").textContent = page || rest.join(" - ");
  document.title = page ? `${page} - ${mark}` : title;
}

/**
 * Runs a form's action. Shows the result under the form, and prevents double clicks.
 *
 * @param {HTMLFormElement} form
 * @param {function(HTMLFormElement): Promise<string|void>} action Returns the text to show, or
 *     throws.
 */
function onSubmit(form, action) {
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const out = form.querySelector(".result"),
      button = form.querySelector("button[type=submit], button:not([type])");
    out.className = "result";
    out.textContent = "";
    button.disabled = true;
    try {
      const done = await action(form);
      if (done) {
        out.className = "result good";
        out.textContent = done;
      }
    } catch (err) {
      out.className = "result bad";
      out.textContent = err.message;
    }
    button.disabled = false;
  });
}

// The button is on every page that has a user.
if ($("logout"))
  $("logout").onclick = async () => {
    await api("/logout", {});
    location.href = "/";
  };
