// Admin board: poll every 15s; beep + reload when a new order needs attention.
(function () {
  var root = document.getElementById("board");
  if (!root) return;
  function ago() {
    document.querySelectorAll("[data-since]").forEach(function (el) {
      var m = Math.max(0, Math.floor((Date.now() - Date.parse(el.dataset.since + "Z")) / 60000));
      el.textContent = m < 1 ? "just now" : m < 60 ? m + " min ago" : Math.floor(m / 60) + " h " + (m % 60) + " min ago";
    });
  }
  ago(); setInterval(ago, 30000);
  var last = { awaiting: +root.dataset.awaiting, paid: +root.dataset.paid };
  function beep() {
    try {
      var c = new (window.AudioContext || window.webkitAudioContext)();
      [660, 880, 660].forEach(function (f, i) {
        var o = c.createOscillator(), g = c.createGain();
        o.frequency.value = f; o.connect(g); g.connect(c.destination);
        g.gain.setValueAtTime(0.2, c.currentTime + i * 0.25);
        o.start(c.currentTime + i * 0.25); o.stop(c.currentTime + i * 0.25 + 0.2);
      });
    } catch (e) {}
  }
  setInterval(function () {
    fetch(root.dataset.url, { credentials: "same-origin", headers: { Accept: "application/json" } })
      .then(function (r) { if (r.status === 200 && (r.headers.get("content-type") || "").indexOf("json") > -1) return r.json(); location.reload(); })
      .then(function (d) {
        if (!d) return;
        if (d.awaiting > last.awaiting || d.paid > last.paid) { beep(); }
        if (d.awaiting !== last.awaiting || d.paid !== last.paid) { location.reload(); }
      }).catch(function () {});
  }, 15000);
})();
