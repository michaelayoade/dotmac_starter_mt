/* Where the company asks it: the place goes with what the person does, read at
   that moment only, with how accurate it is. Refused in the browser or not
   available, it is sent without a place. */
(function () {
  "use strict";
  if (!navigator.geolocation) return;
  Array.prototype.forEach.call(
    document.querySelectorAll("form[data-ask-place]"),
    function (form) {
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
    }
  );
})();
