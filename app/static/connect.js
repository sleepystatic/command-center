// Teller Connect setup. Loaded only on /finance/connect (the only page with a widened CSP).
(function () {
  "use strict";
  var host = document.getElementById("teller");
  var btn = document.getElementById("teller-open");
  var status = document.getElementById("teller-status");
  if (!host || !btn) return;

  function say(t) { status.textContent = t; }

  function complete(enrollment) {
    say("Verifying and syncing…");
    btn.disabled = true;
    fetch(host.dataset.complete, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRFToken": host.dataset.csrf },
      body: JSON.stringify({
        accessToken: enrollment.accessToken,
        enrollmentId: enrollment.enrollment && enrollment.enrollment.id,
        institution: enrollment.enrollment && enrollment.enrollment.institution && enrollment.enrollment.institution.name,
        userId: enrollment.user && enrollment.user.id,
        signatures: enrollment.signatures || []
      })
    }).then(function (r) { return r.json().then(function (j) { return { ok: r.ok, j: j }; }); })
      .then(function (res) {
        if (res.ok && res.j.redirect) { window.location.assign(res.j.redirect); }
        else { say("Could not save the connection (" + (res.j.code || res.j.error || "error") + ")."); btn.disabled = false; }
      })
      .catch(function () { say("Network error. Try again."); btn.disabled = false; });
  }

  function init() {
    if (typeof window.TellerConnect === "undefined") { say("Teller Connect failed to load."); return; }
    var opts = {
      applicationId: host.dataset.appId,
      environment: host.dataset.env,
      products: ["transactions", "balance"],
      nonce: host.dataset.nonce,
      onSuccess: complete,
      onExit: function () { say("Closed."); }
    };
    if (host.dataset.enrollmentId) opts.enrollmentId = host.dataset.enrollmentId;
    var tc = window.TellerConnect.setup(opts);
    btn.disabled = false;
    btn.addEventListener("click", function () { tc.open(); });
  }

  if (document.readyState === "complete") init(); else window.addEventListener("load", init);
})();
