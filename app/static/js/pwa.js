if ("serviceWorker" in navigator) {
  window.addEventListener("load", function () {
    navigator.serviceWorker.register("/sw.js", { scope: "/" });
  });
}

var deferred = null;
var bar = document.getElementById("install-bar");
var btn = document.getElementById("install-btn");
var text = document.getElementById("install-text");
var closeBtn = document.getElementById("install-close");

var standalone = navigator.standalone === true ||
  window.matchMedia("(display-mode: standalone)").matches;      // already installed
var ios = /iphone|ipad|ipod/i.test(navigator.userAgent) ||
  (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);

function dismissedRecently() {   // don't nag: hide for 7 days after "Not now"
  try { return Date.now() - Number(localStorage.getItem("installDismissed") || 0) < 7 * 864e5; }
  catch (e) { return false; }
}
function dismiss() {
  try { localStorage.setItem("installDismissed", String(Date.now())); } catch (e) {}
  bar.hidden = true;
}

if (bar && !standalone && !dismissedRecently()) {
  // iPhone / iPad: no install prompt exists, so show instructions
  if (ios) {
    text.textContent = "Install Chopora: tap the Share button, then \"Add to Home Screen\".";
    bar.hidden = false;
  }
  closeBtn.addEventListener("click", dismiss);
}

// Android / Chrome: browser says "this site can be installed"
window.addEventListener("beforeinstallprompt", function (e) {
  e.preventDefault();
  deferred = e;
  if (bar && !standalone && !dismissedRecently()) {
    btn.hidden = false;
    bar.hidden = false;
  }
});
if (btn) btn.addEventListener("click", function () {
  if (!deferred) return;
  deferred.prompt();
  deferred.userChoice.then(function () { deferred = null; bar.hidden = true; });
});
window.addEventListener("appinstalled", function () { if (bar) bar.hidden = true; });