/* Krevon On air (2026-12-10): the cover's colour for the backdrop, shared
   by the music channel (music.js) and radio channels (radio.html).
   KrevonOnAir.paintBackdrop(art) sets #np-bd's blurred cover and the
   --tint-glow colour on #stage. */
(function () {
  "use strict";
  // The cover's colour for On air's glow: an average weighted towards the
  // cover's colourful parts, its saturation and lightness held in a band so
  // it is never grey, neon, or too dark or light for white text over it.
  function coverTint(img) {
    try {
      var c = document.createElement("canvas"); c.width = c.height = 24;
      var x = c.getContext("2d"); x.drawImage(img, 0, 0, 24, 24);
      var d = x.getImageData(0, 0, 24, 24).data, r = 0, g = 0, b = 0, w = 0;
      for (var i = 0; i < d.length; i += 4) {
        var R = d[i] / 255, G = d[i + 1] / 255, B = d[i + 2] / 255;
        var mx = Math.max(R, G, B), mn = Math.min(R, G, B), l = (mx + mn) / 2;
        var sat = mx === mn ? 0 : (l > 0.5 ? (mx - mn) / (2 - mx - mn) : (mx - mn) / (mx + mn));
        if (l < 0.1 || l > 0.92) continue;
        var wt = 0.05 + sat * sat;
        r += R * wt; g += G * wt; b += B * wt; w += wt;
      }
      if (!w) return null;
      r /= w; g /= w; b /= w;
      var M = Math.max(r, g, b), m = Math.min(r, g, b), L = (M + m) / 2, H = 0, S = 0;
      if (M !== m) {
        var dd = M - m;
        S = L > 0.5 ? dd / (2 - M - m) : dd / (M + m);
        H = M === r ? (g - b) / dd + (g < b ? 6 : 0) : M === g ? (b - r) / dd + 2 : (r - g) / dd + 4;
        H *= 60;
      }
      S = Math.min(0.7, Math.max(0.32, S)); L = Math.min(0.66, Math.max(0.52, L));
      return "hsla(" + Math.round(H) + "," + Math.round(S * 100) + "%," + Math.round(L * 100) + "%,";
    } catch (e) { return null; }   // a cover from elsewhere the canvas can't read
  }
  var tintFor = null;
  function paintBackdrop(t) {
    var bd = document.querySelector("#np-bd .img"), stage = document.getElementById("stage");
    var art = t && t.art;
    if (art === tintFor) return;
    tintFor = art;
    bd.style.backgroundImage = art ? "url(\"" + String(art).replace(/"/g, "%22") + "\")" : "none";
    stage.style.removeProperty("--tint-glow");
    if (!art) return;
    var img = new Image();
    img.onload = function () {
      if (tintFor !== art) return;
      var h = coverTint(img);
      if (h) stage.style.setProperty("--tint-glow", h + "0.55)");
    };
    img.src = art;
  }

  // The next paint is done even for the same cover (a screen shown again).
  function forget() { tintFor = null; }
  window.KrevonOnAir = { coverTint: coverTint, paintBackdrop: paintBackdrop, forget: forget };
})();
