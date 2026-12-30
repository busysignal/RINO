"use strict";

// The main page (what this is, and the login), /forgot and /reset.
// One page for four addresses: which of its parts are shown?
const front = !["/forgot", "/reset"].includes(location.pathname);
$("about").hidden = !front;
$("card").classList.toggle("wide", front);
/**
 * Shows one of the forms and hides the others.
 *
 * @param {string} id
 */
function show(id) {
  for (const f of document.querySelectorAll("form")) f.hidden = f.id !== id;
  document.querySelector(`#${id} input`).focus();
}
// What comes behind the # never reaches the server by itself: the secret of a password link, the key
// of the map link (#map=KEY), or the note that the user was logged out (#idle).
const hash = location.hash.slice(1);
const token = front ? "" : hash;
if (hash) history.replaceState(null, "", location.pathname); // keep the secret out of the history
show({"/forgot": "forgot", "/reset": "reset"}[location.pathname] || "login");

// Title and text of this server.
api("/login/info")
  .then((i) => {
    setTitle(i.brand);
    $("forgotlink").hidden = !i.email;
    $("trustbox").hidden = !i.trust_days;
    $("trusttext").textContent =
      `Ask for no code in this browser for ${i.trust_days} days. Only on your own device.`;
    if (i.about)
      $("abouttext").replaceChildren(...i.about.split("\n").map((p) => el("p", {textContent: p})));
  })
  .catch(() => {});

if (front && hash === "idle")
  $("note").textContent = "You were logged out, because nothing was clicked or typed for a while.";
if (front && hash.startsWith("map="))
  api("/login/map", {key: hash.slice(4)})
    .then((r) => {
      location.replace(r.next);
    })
    .catch((e) => {
      $("note").textContent = e.message;
    });

// ---- the forms ----
onSubmit($("login"), async (f) => {
  const r = await api("/login", {user: f.user.value, password: f.password.value});
  f.password.value = "";
  if (r.next === "mfa") show("mfa");
  else location.href = r.next;
});
// The shared password, without a user name.
$("useshared").onclick = () => show("shared");
onSubmit($("shared"), async (f) => {
  const password = f.password.value;
  f.password.value = "";
  location.href = (await api("/login/shared", {password})).next;
});
// The second step, for users with an authenticator app.
onSubmit($("mfa"), async (f) => {
  const code = f.code.value;
  f.code.value = "";
  f.code.focus();
  location.href = (await api("/login/mfa", {code, trust: $("trust").checked})).next;
});
// Links by email: asking for one, and choosing a new password with it.
onSubmit($("forgot"), async (f) => {
  await api("/forgot", {who: f.who.value});
  return "If that account has an email address, a link is on its way. It works for 30 minutes.";
});
onSubmit($("reset"), async (f) => {
  if (!token) throw new Error("Open the link from the email again.");
  if (f.new1.value !== f.new2.value) throw new Error("The two passwords are not the same.");
  await api("/reset", {token, password: f.new1.value});
  f.reset();
  return "Saved. You can now log in with the new password.";
});
