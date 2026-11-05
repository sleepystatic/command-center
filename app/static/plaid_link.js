// Plaid Link setup. Loaded only on /finance/connect (the only page with a widened CSP).
(function () {
  "use strict";
  var host = document.getElementById("plaid");
  var btn = document.getElementById("plaid-open");
  var status = document.getElementById("plaid-status");
  if (!host || !btn) return;

  function say(t) { status.textContent = t; }

  function complete(publicToken, metadata) {
    say("Saving and syncing…");
    btn.disabled = true;
    fetch(host.dataset.complete, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRFToken": host.dataset.csrf },
      body: JSON.stringify({
        publicToken: publicToken,
        enrollmentId: host.dataset.enrollmentId || "",
        institution: metadata && metadata.institution && metadata.institution.name
      })
    }).then(function (r) { return r.json().then(function (j) { return { ok: r.ok, j: j }; }); })
      .then(function (res) {
        if (res.ok && res.j.redirect) { window.location.assign(res.j.redirect); }
        else { say("Could not save the connection (" + (res.j.code || res.j.error || "error") + ")."); btn.disabled = false; }
      })
      .catch(function () { say("Network error. Try again."); btn.disabled = false; });
  }

  function init() {
    if (typeof window.Plaid === "undefined") { say("Plaid failed to load."); return; }
    var handler = window.Plaid.create({
      token: host.dataset.linkToken,
      onSuccess: complete,
      onExit: function (err) { say(err && err.error_code ? "Closed (" + err.error_code + ")." : "Closed."); }
    });
    btn.disabled = false;
    btn.addEventListener("click", function () { handler.open(); });
  }

  if (document.readyState === "complete") init(); else window.addEventListener("load", init);
})();
