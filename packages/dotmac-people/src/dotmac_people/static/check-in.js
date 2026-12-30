/* Where the company asks it: the position goes with a check in or out, read at
   that moment only. Refused or unavailable, the check goes without it. */
(function () {
  "use strict";
  var form = document.querySelector("form[data-ask-position]");
  if (!form || !navigator.geolocation) return;
  var sent = false;
  form.addEventListener("submit", function (event) {
    if (sent) return;
    event.preventDefault();
    var button = event.submitter;
    function go() {
      sent = true;
      form.requestSubmit(button);
    }
    navigator.geolocation.getCurrentPosition(
      function (found) {
        form.elements.latitude.value = found.coords.latitude;
        form.elements.longitude.value = found.coords.longitude;
        form.elements.accuracy.value = found.coords.accuracy;
        go();
      },
      go,
      { maximumAge: 0, timeout: 10000 }
    );
  });
})();
