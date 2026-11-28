document.addEventListener("click", function (e) {
  var b = e.target.closest("[data-copy]");
  if (!b) return;
  var text = b.getAttribute("data-copy");
  var label = b.querySelector(".copy-label");
  function done(msg) {
    if (!label) return;
    var old = label.dataset.old || label.textContent;
    label.dataset.old = old;
    label.textContent = msg;
    setTimeout(function () { label.textContent = old; }, 1800);
  }
  function fallback() {
    var t = document.createElement("textarea");
    t.value = text; t.setAttribute("readonly", ""); t.className = "copy-tmp";
    document.body.appendChild(t); t.select();
    try { document.execCommand("copy"); done("Copied!"); } catch (err) { done("Press and hold to copy"); }
    document.body.removeChild(t);
  }
  if (navigator.clipboard && window.isSecureContext) {
    navigator.clipboard.writeText(text).then(function () { done("Copied!"); }, fallback);
  } else { fallback(); }
});