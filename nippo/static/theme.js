// /review theme, loaded in <head> so the stylesheet is chosen before the first paint.
// "radar" (review.css) is the default; "sketch" (review-sketch.css) is the alternative. The choice lives in localStorage.
(function () {
  "use strict";
  var KEY = "rv-theme";
  var link = document.getElementById("rv-theme");
  function current() {
    try { return localStorage.getItem(KEY) === "sketch" ? "sketch" : "radar"; } catch (e) { return "radar"; }
  }
  if (link && current() === "sketch") link.href = link.getAttribute("data-sketch");
  document.documentElement.setAttribute("data-theme", current());
  document.addEventListener("DOMContentLoaded", function () {
    var b = document.getElementById("theme-toggle");
    if (!b || !link) return;
    var other = current() === "sketch" ? "radar" : "sketch";
    b.textContent = other === "sketch" ? "◐ Sketch" : "◐ Radar";
    b.title = "Đổi giao diện sang " + (other === "sketch" ? "Sketch (giấy, mono)" : "Radar (sáng, gọn)");
    b.hidden = false;
    b.addEventListener("click", function () {
      try { localStorage.setItem(KEY, other); } catch (e) { return; }
      location.reload();  // the graph is drawn with the theme's font, so redraw the page rather than swap in place
    });
  });
})();
