(function () {
  "use strict";

  // Sidebar drawer on small screens.
  const button = document.querySelector("[data-nav-toggle]");
  const shade = document.querySelector("[data-nav-shade]");
  function setNav(open) {
    document.body.classList.toggle("nav-open", open);
    button.setAttribute("aria-expanded", String(open));
    shade.hidden = !open;
  }
  if (button) {
    button.addEventListener("click", () => setNav(!document.body.classList.contains("nav-open")));
    shade.addEventListener("click", () => setNav(false));
  }

  // The user menu closes on Escape or a click elsewhere.
  const menus = document.querySelectorAll("details.user-menu");
  document.addEventListener("click", (event) => {
    menus.forEach((menu) => { if (!menu.contains(event.target)) menu.open = false; });
  });
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    menus.forEach((menu) => { menu.open = false; });
    if (document.body.classList.contains("nav-open")) { setNav(false); button.focus(); }
  });

  // Light and dark. The choice is saved to the person's profile.
  const themeButton = document.querySelector("[data-theme-url]");
  const root = document.documentElement;
  const deviceDark = window.matchMedia("(prefers-color-scheme: dark)");
  function isDark() {
    return root.dataset.theme === "dark" || (root.dataset.theme === "system" && deviceDark.matches);
  }
  function markTheme() { root.classList.toggle("is-dark", isDark()); }
  markTheme();
  deviceDark.addEventListener("change", markTheme);
  if (themeButton) {
    themeButton.addEventListener("click", () => {
      root.dataset.theme = isDark() ? "light" : "dark";
      markTheme();
      fetch(themeButton.dataset.themeUrl, {
        method: "POST",
        headers: { "X-CSRFToken": themeButton.dataset.csrf },
        body: new URLSearchParams({ theme: root.dataset.theme }),
      });
    });
  }

  if (!window.jQuery) return;
  const $ = window.jQuery;

  if ($.fn.select2) {
    $("select[data-select]").select2({ width: "100%", minimumResultsForSearch: 8 });
  }

  // <table data-table> loads its rows from the page's own address.
  if ($.fn.DataTable) {
    $.fn.dataTable.ext.errMode = "none";
    $("table[data-table]").each(function () {
      const table = this;
      const heads = Array.from(table.querySelectorAll("th"));
      $(table)
        .on("dt-error.dt", () => {
          const note = document.querySelector("[data-table-error]");
          if (note) note.hidden = false;
        })
        .DataTable({
          serverSide: true,
          processing: true,
          ajax: { url: window.location.pathname },
          order: [],
          pageLength: 25,
          searchDelay: 300,
          columns: heads.map((th) => ({ orderable: th.hasAttribute("data-sort") })),
          language: {
            search: "Search",
            lengthMenu: "Show _MENU_",
            info: "_START_ to _END_ of _TOTAL_",
            infoEmpty: "Nothing to show",
            infoFiltered: "(from _MAX_)",
            emptyTable: table.dataset.empty || "Nothing here yet.",
            zeroRecords: "No match. Try a shorter search.",
            processing: "Loading",
          },
        });
    });
  }
})();
