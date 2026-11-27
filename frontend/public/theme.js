(function () {
  // Theme before first paint: no flash of the wrong theme.
  // Kept as an external file (not inline) so the TLS edge can enforce a
  // strict `script-src 'self'` Content-Security-Policy (Phase 60).
  var stored = localStorage.getItem("bl-theme");
  var theme =
    stored === "light" || stored === "dark"
      ? stored
      : window.matchMedia("(prefers-color-scheme: dark)").matches
        ? "dark"
        : "light";
  document.documentElement.dataset.theme = theme;
})();
