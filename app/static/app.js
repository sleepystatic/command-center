// Small progressive enhancements. No inline scripts anywhere (CSP script-src 'self').
(function () {
  "use strict";
  // Confirm destructive POSTs: <form data-confirm="...">
  document.addEventListener("submit", function (e) {
    var msg = e.target.getAttribute && e.target.getAttribute("data-confirm");
    if (msg && !window.confirm(msg)) e.preventDefault();
  }, true);
  // Prevent double submits (slow Pi + phone taps).
  document.addEventListener("submit", function (e) {
    if (e.defaultPrevented) return;
    var b = e.target.querySelector("button[type=submit]");
    if (b) setTimeout(function () { b.disabled = true; }, 0);
  });
  // Copy buttons: <button data-copy="element-id">
  document.addEventListener("click", function (e) {
    var id = e.target.getAttribute && e.target.getAttribute("data-copy");
    if (!id) return;
    var el = document.getElementById(id);
    if (!el) return;
    el.select();
    if (navigator.clipboard) navigator.clipboard.writeText(el.value).catch(function () {});
    e.target.textContent = "Copied";
  });
})();
