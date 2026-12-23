(function () {
  "use strict";

  var body = document.body;
  var toggle = document.getElementById("menu-toggle");
  var backdrop = document.getElementById("sidebar-backdrop");
  var sidebar = document.getElementById("sidebar");

  function setNav(open) {
    body.classList.toggle("nav-open", open);
    if (toggle) toggle.setAttribute("aria-expanded", open ? "true" : "false");
  }

  if (toggle) {
    toggle.addEventListener("click", function () {
      setNav(!body.classList.contains("nav-open"));
    });
  }
  if (backdrop) backdrop.addEventListener("click", function () { setNav(false); });
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape") setNav(false);
  });
  if (sidebar) {
    sidebar.addEventListener("click", function (event) {
      var target = event.target;
      if (target && target.closest && target.closest(".nav-link")) setNav(false);
    });
  }

  var filter = document.getElementById("nav-filter");
  var empty = document.getElementById("nav-empty");
  if (filter) {
    filter.addEventListener("input", function () {
      var query = filter.value.trim().toLowerCase();
      var groups = document.querySelectorAll(".nav-group");
      var found = 0;
      groups.forEach(function (group) {
        var visible = 0;
        group.querySelectorAll(".nav-link").forEach(function (link) {
          var text = (link.textContent || "").toLowerCase();
          var match = !query || text.indexOf(query) !== -1;
          link.classList.toggle("is-hidden", !match);
          if (match) visible++;
        });
        group.classList.toggle("is-hidden", visible === 0);
        found += visible;
      });
      if (empty) empty.classList.toggle("is-visible", found === 0);
    });
  }
})();
