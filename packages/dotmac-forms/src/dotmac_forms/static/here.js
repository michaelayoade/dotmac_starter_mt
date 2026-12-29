/* The point on the map, only when the visitor ticks it and the browser is
   allowed to say. Without that the form goes without one. */
(function () {
  "use strict";
  var row = document.querySelector("[data-here]");
  var box = document.querySelector("[data-here-ask]");
  if (!row || !box || !navigator.geolocation) return;
  var form = box.form;
  var latitude = form.elements["here.latitude"];
  var longitude = form.elements["here.longitude"];
  row.hidden = false;
  box.addEventListener("change", function () {
    latitude.value = longitude.value = "";
    if (!box.checked) return;
    navigator.geolocation.getCurrentPosition(
      function (found) {
        latitude.value = found.coords.latitude;
        longitude.value = found.coords.longitude;
      },
      function () {
        box.checked = false;
      },
      { maximumAge: 0, timeout: 10000 }
    );
  });
})();
