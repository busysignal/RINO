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
 * @param {string} path Address, that the page knows.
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
          headers: {"Content-Type": "application/json", "X-RINO": "1"},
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
  if (!r.ok) {
    const e = new Error((data && data.error) || text || "The server did not answer.");
    e.data = data; // 3.0: what else the server said
    throw e;
  }
  return data;
}

/**
 * Fills in the heading: the mark on orange, what it stands for, the name of this deployment, and
 * the name of the page.
 *
 * @param {{mark: string, title: string, name: string}} brand From brand() in config.py.
 * @param {string} [page] Name of this page. The map and the main page have none.
 */
function setTitle(brand, page) {
  $("mark").textContent = brand.mark;
  $("title").textContent = brand.title;
  $("server").textContent = brand.name;
  if ($("page")) $("page").textContent = page || "";
  document.title = [page, `${brand.mark} ${brand.name}`.trim(), page ? "" : brand.title]
    .filter(Boolean)
    .join(" - ");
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
