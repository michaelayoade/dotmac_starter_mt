// Moves a one-time link's value from the address fragment into the form, so it
// is never sent in an address, and takes it out of the address bar and history.
(function () {
  "use strict";
  var field = document.getElementById("link");
  var value = window.location.hash.slice(1);
  if (!field || !value) return;
  field.value = value;
  window.history.replaceState(null, "", window.location.pathname + window.location.search);
})();
