(function () {
  var el = document.getElementById("timer");
  if (!el) return;
  var end = Date.parse(el.dataset.deadline + "Z");
  function tick() {
    var s = Math.max(0, Math.floor((end - Date.now()) / 1000));
    el.textContent = Math.floor(s / 60) + ":" + String(s % 60).padStart(2, "0");
    if (s === 0) { el.textContent = "Time is up - if you already paid, submit your Transaction ID below."; clearInterval(t); }
  }
  var t = setInterval(tick, 1000); tick();
})();
