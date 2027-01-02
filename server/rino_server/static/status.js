"use strict";
// 3.4.1: keeps the status page of the server up to date, without closing its menu. Visitors without
// a login, in a lab, have no script: their browser loads the page again by itself.

/** Loads the page in the background and takes its content. */
async function renew() {
  try {
    const r = await fetch("/status");
    // The session is over, or the server asks for something else first.
    if (r.redirected) location.href = r.url;
    if (!r.ok || r.redirected) return;
    const fresh = new DOMParser().parseFromString(await r.text(), "text/html");
    document.querySelector(".content").replaceWith(fresh.querySelector(".content"));
  } catch {
    /* no connection: the page shows when it is from */
  }
}
setInterval(renew, 10000);
