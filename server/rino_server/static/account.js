"use strict";
// The Account page: password, email, and authenticator app.
async function load() {
  const a = await api("/api/account");
  setTitle(a.brand, "Account");
  $("me").textContent =
    `You are logged in as ${a.user} (${{admin: "Super Admin", superuser: "Super User"}[a.role] || "Read only"}).`;
  $("enroll").hidden = a.stage !== "enroll";
  $("mfastate").textContent = a.mfa
    ? `On. You are asked for a code at each login. Recovery codes left: ${a.codes_left}.` +
      (a.mfa_required ? " It is required for your account." : "")
    : "Off. With an app on your phone, a stolen password alone is not enough to log in as you.";
  $("mfastart").hidden = a.mfa;
  $("mfaconfirm").hidden = true;
  $("mfacodes").hidden = !a.mfa;
  $("trusted").hidden = !a.trusted;
  $("trustedtext").textContent =
    `${a.trusted} ${a.trusted === 1 ? "browser needs" : "browsers need"} no code when you log in, because you chose that there.`;
  $("mfaoff").hidden = !a.mfa || a.mfa_required;
  // With the app turned on, changes need a new code as well as the password.
  for (const box of document.querySelectorAll(".needcode")) {
    box.hidden = !a.mfa;
    box.querySelector("input").required = a.mfa;
  }
  $("em").value = a.email;
  $("mailstate").textContent = a.mail
    ? "Used to reset your password, and to tell you about changes to your account."
    : "Email is turned off on this server at the moment, so it cannot be used to reset your password.";
}

/**
 * Draws a QR code. The secret never leaves this page for that.
 *
 * @param {string} text
 */
function drawQr(text) {
  const q = qrcode(0, "M"),
    c = $("qr"),
    g = c.getContext("2d"),
    px = 5,
    edge = 4;
  q.addData(text);
  q.make();
  const n = q.getModuleCount();
  c.width = c.height = (n + 2 * edge) * px;
  g.fillStyle = "#fff";
  g.fillRect(0, 0, c.width, c.height);
  g.fillStyle = "#000";
  for (let y = 0; y < n; y++)
    for (let x = 0; x < n; x++)
      if (q.isDark(y, x)) g.fillRect((x + edge) * px, (y + edge) * px, px, px);
}

/**
 * Shows new recovery codes. The server cannot show them a second time.
 *
 * @param {string[]} codes
 */
async function showCodes(codes) {
  $("codelist").textContent = codes.join("\n");
  await load();
  $("codes").hidden = false;
  $("codes").scrollIntoView({block: "center"});
}
$("codesdone").onclick = () => {
  $("codelist").textContent = "";
  $("codes").hidden = true;
  // 3.4.1: with the app set up, more pages are open: load the menu again.
  if (!document.querySelector('#nav a[href="/map"]')) location.reload();
};

// ---- authenticator app: start, first code, new recovery codes, off ----
onSubmit($("mfastart"), async (f) => {
  const r = await api("/api/account/mfa-start", {current: f.current.value});
  f.reset();
  f.hidden = true;
  $("secret").textContent = r.secret.match(/.{4}/g).join(" ");
  drawQr(r.uri);
  $("mfaconfirm").hidden = false;
  $("mc").focus();
});
onSubmit($("mfaconfirm"), async (f) => {
  const r = await api("/api/account/mfa-confirm", {code: f.code.value});
  f.reset();
  $("secret").textContent = "";
  await showCodes(r.codes);
});
onSubmit($("mfacodes"), async (f) => {
  const r = await api("/api/account/mfa-codes", {current: f.current.value, code: f.code.value});
  f.reset();
  await showCodes(r.codes);
});
onSubmit($("trusted"), async () => {
  await api("/api/account/trust-end", {});
  await load();
});
onSubmit($("mfaoff"), async (f) => {
  await api("/api/account/mfa-off", {current: f.current.value, code: f.code.value});
  f.reset();
  await load();
});
// ---- password and email ----
onSubmit($("password"), async (f) => {
  if (f.new1.value !== f.new2.value) throw new Error("The two new passwords are not the same.");
  await api("/api/account/password", {
    current: f.current.value,
    password: f.new1.value,
    code: f.code.value,
  });
  f.reset();
  return "Password changed. You were logged out everywhere else.";
});
onSubmit($("email"), async (f) => {
  await api("/api/account/email", {
    current: f.elements.current.value,
    email: f.elements.email.value,
    code: f.elements.code.value,
  });
  f.elements.code.value = "";
  f.elements.current.value = "";
  return "Saved.";
});
load().catch((e) => {
  $("me").textContent = e.message;
});
