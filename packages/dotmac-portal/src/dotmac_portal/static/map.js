/* An address opens in the phone's own map. Apple devices take `maps:`, the
   others the `geo:` address the page already carries. No service is asked. */
(function () {
  "use strict";
  if (!/iPad|iPhone|iPod|Macintosh/.test(navigator.userAgent)) return;
  Array.prototype.forEach.call(
    document.querySelectorAll("a[data-place]"),
    function (link) {
      link.href = "maps:?q=" + encodeURIComponent(link.getAttribute("data-place"));
    }
  );
})();
