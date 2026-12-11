/* SonicAgent Voice Studio: operator sign-in to check and reveal SONIC_API_KEY.
   Sign-in gives a short session: an HttpOnly cookie on the direct hf.space page,
   and the same token kept in this script's memory (never in storage) for the
   Hugging Face page, which shows the Space in a cross-site iframe where cookies
   are dropped. The Admin button is always shown; without SONIC_ADMIN_PASSWORD it
   explains how the owner turns sign-in on. */

(function () {
  "use strict";
  function $(id) { return document.getElementById(id); }
  var dlg = $("adminDialog"), openBtn = $("adminOpenBtn");
  if (!dlg || !openBtn) return;
  var form = $("adminLoginForm"), panel = $("adminPanel"), pwd = $("adminPassword"), off = $("adminOff");
  var keyField = $("adminKeyValue"), state = $("adminKeyState"), problems = $("adminKeyProblems");
  var revealBtn = $("adminRevealBtn"), copyBtn = $("adminCopyBtn"), useBtn = $("adminUseBtn");
  var revealed = "";
  // Session token kept in memory only (never in storage): inside the Hugging
  // Face page this Space runs in a cross-site iframe where cookies are dropped.
  var session = "";

  function toast(text, isError) {
    var t = $("toast");
    if (!t) return;
    t.textContent = text;
    t.className = "toast show" + (isError ? " error" : "");
    setTimeout(function () { t.className = "toast"; }, 3500);
  }
  function call(method, path, body) {
    var opts = { method: method, credentials: "same-origin", cache: "no-store", headers: {} };
    if (session) opts.headers["X-Sonic-Admin-Session"] = session;
    if (body !== undefined) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    return fetch(path, opts);
  }
  async function detail(resp) {
    try { var j = await resp.json(); return j.detail || j.error || ("HTTP " + resp.status); }
    catch (e) { return "HTTP " + resp.status; }
  }
  function forget() {
    revealed = "";
    keyField.value = "";
    keyField.type = "password";
    revealBtn.textContent = "Reveal";
    copyBtn.disabled = true;
    useBtn.disabled = true;
  }
  function showStatus(st) {
    while (problems.firstChild) problems.removeChild(problems.firstChild);
    if (!st) { state.textContent = "Unknown"; return; }
    state.textContent = st.usable ? "Configured and usable (" + st.length + " characters)"
      : (st.configured ? "Configured but not usable" : "Not set");
    (st.problems || []).forEach(function (p) {
      var li = document.createElement("li");
      li.textContent = p;
      problems.appendChild(li);
    });
  }
  function signedIn(on, st) {
    off.hidden = true;
    form.hidden = on;
    panel.hidden = !on;
    if (on) showStatus(st); else forget();
  }
  async function refresh() {
    var r;
    try { r = await call("GET", "/admin/status"); } catch (e) { r = null; }
    if (!r || !r.ok) {
      // 404: sign-in is off (no SONIC_ADMIN_PASSWORD); show how to turn it on.
      forget();
      form.hidden = true;
      panel.hidden = true;
      off.hidden = false;
      return false;
    }
    var j = await r.json();
    signedIn(!!j.signed_in, j.api_key);
    return true;
  }

  openBtn.addEventListener("click", async function () {
    forget();
    await refresh();
    dlg.showModal();
    if (!form.hidden) pwd.focus();
  });
  $("adminCloseBtn").addEventListener("click", function () { forget(); dlg.close(); });
  dlg.addEventListener("close", forget);

  form.addEventListener("submit", async function (ev) {
    ev.preventDefault();
    var r = await call("POST", "/admin/login", { password: pwd.value });
    pwd.value = "";
    if (!r.ok) { toast(await detail(r), true); return; }
    try { session = (await r.json()).session || ""; } catch (e) { session = ""; }
    await refresh();
    if (form.hidden) toast("Signed in as admin");
    else toast("Signed in, but this browser did not keep the session. Open the Space at its hf.space address.", true);
  });
  revealBtn.addEventListener("click", async function () {
    if (revealed) { forget(); return; }
    var r = await call("POST", "/admin/api-key/reveal");
    if (r.status === 401) { session = ""; signedIn(false); toast("Session expired. Sign in again.", true); return; }
    if (!r.ok) { toast(await detail(r), true); return; }
    var j = await r.json();
    revealed = j.api_key || "";
    showStatus(j.status);
    keyField.value = revealed || "(not set)";
    keyField.type = "text";
    revealBtn.textContent = "Hide";
    copyBtn.disabled = !revealed;
    useBtn.disabled = !revealed;
  });
  copyBtn.addEventListener("click", async function () {
    try { await navigator.clipboard.writeText(revealed); toast("API key copied"); }
    catch (e) { keyField.select(); toast("Select and copy the key manually", true); }
  });
  useBtn.addEventListener("click", function () {
    var input = $("tokenInput"), tokenBtn = $("tokenModeBtn");
    if (tokenBtn && !tokenBtn.classList.contains("selected")) tokenBtn.click();
    if (input) {
      input.value = revealed;
      input.dispatchEvent(new Event("input", { bubbles: true }));
    }
    forget();
    dlg.close();
    toast("Key placed in the playground for this page only");
  });
  $("adminLogoutBtn").addEventListener("click", async function () {
    await call("POST", "/admin/logout");
    session = "";
    signedIn(false);
    toast("Signed out");
  });
  window.addEventListener("pagehide", forget);

})();
