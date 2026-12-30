// The link's value is after "#", which no server is sent. Put it into the form.
(function () {
  "use strict";
  var field = document.querySelector("[data-link-token]");
  if (!field) return;
  field.value = window.location.hash.slice(1);
  if (field.value) field.form.querySelector("button").disabled = false;
})();
