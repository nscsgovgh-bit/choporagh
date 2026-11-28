// "Use my location" button on checkout: fills hidden GPS fields (optional extra for the rider).
(function () {
  var btn = document.getElementById("geo-btn");
  if (!btn || !navigator.geolocation) { if (btn) btn.hidden = true; return; }
  var msg = document.getElementById("geo-msg");
  btn.addEventListener("click", function () {
    msg.textContent = "Finding you...";
    navigator.geolocation.getCurrentPosition(function (p) {
      document.getElementById("lat").value = p.coords.latitude.toFixed(6);
      document.getElementById("lng").value = p.coords.longitude.toFixed(6);
      msg.textContent = "Location added. Still write your area and landmark above.";
    }, function () { msg.textContent = "Could not get location. Please type it in."; },
    { enableHighAccuracy: true, timeout: 12000 });
  });
})();
