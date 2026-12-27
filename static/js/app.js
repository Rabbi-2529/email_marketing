(function () {
  "use strict";

  // say("{n} rows found", { n: 3 }) in the language of the page.
  const words = JSON.parse((document.getElementById("words") || { textContent: "{}" }).textContent);
  function say(text, values) {
    return (words[text] || text).replace(/\{(\w+)\}/g, (all, name) => (values && name in values ? values[name] : all));
  }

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

  function styleSelects(scope) {
    $(scope).find("select[data-select]").each(function () {
      const dialog = this.closest("dialog"); // an open dialog covers a list drawn outside it
      $(this).select2({
        width: "100%", minimumResultsForSearch: 8, placeholder: this.dataset.placeholder,
        dropdownParent: dialog ? $(dialog) : $(document.body),
      });
    });
  }
  if ($.fn.select2) styleSelects(document);

  // Every date field gets the themed picker. The form still sends 2026-12-31.
  function styleDates(scope) {
    if (!window.flatpickr) return;
    scope.querySelectorAll("input[type=date], input[type=datetime-local]").forEach((input) => {
      // Read the label first: the picker hides this input, and a hidden one has no labels.
      const label = input.labels[0] ? input.labels[0].textContent : "Date";
      const withTime = input.type === "datetime-local";
      window.flatpickr(input, {
        altInput: true, altFormat: withTime ? "j M Y, h:i K" : "j M Y",
        dateFormat: withTime ? "Y-m-d\\TH:i" : "Y-m-d", enableTime: withTime,
        allowInput: false, animate: false, disableMobile: true, monthSelectorType: "static",
        onReady(dates, text, picker) {
          picker.altInput.setAttribute("aria-label", label);
          // Backspace or Delete empties an optional date.
          picker.altInput.addEventListener("keydown", (event) => {
            if (event.key === "Backspace" || event.key === "Delete") picker.clear();
          });
        },
      });
    });
  }
  styleDates(document);
  window.Panel = { styleSelects, styleDates, say };

  // <button data-copy="text"> copies that text.
  document.addEventListener("click", async (event) => {
    const button = event.target.closest("[data-copy]");
    if (!button) return;
    const label = button.textContent;
    try {
      await navigator.clipboard.writeText(button.dataset.copy);
      button.textContent = say("Copied");
    } catch (error) {
      button.textContent = say("Select and copy");
    }
    setTimeout(() => { button.textContent = label; }, 1500);
  });

  // <input type="password" data-show> gets a button that shows what was typed.
  document.querySelectorAll("input[data-show]").forEach((input) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "btn btn-small field-show";
    button.textContent = say("Show");
    button.addEventListener("click", () => {
      const hidden = input.type === "password";
      input.type = hidden ? "text" : "password";
      button.textContent = say(hidden ? "Hide" : "Show");
    });
    input.after(button);
  });

  // <form data-confirm="Question?"> asks before it is sent.
  document.addEventListener("submit", (event) => {
    const question = event.target.dataset.confirm;
    if (question && !window.confirm(question)) event.preventDefault();
  });

  // <table data-table> loads its rows from the page's own address.
  if ($.fn.DataTable) {
    $.fn.dataTable.ext.errMode = "none";
    $("table[data-table]").each(function () {
      const table = this;
      const filters = document.querySelector("[data-filters]");
      const heads = Array.from(table.querySelectorAll("th"));
      $(table)
        .on("dt-error.dt", () => {
          const note = document.querySelector("[data-table-error]");
          if (note) note.hidden = false;
        })
        .on("init.dt", () => {
          // The rows-per-page box gets the same look as every other dropdown.
          $(table).closest(".dt-container").find(".dt-length select").select2({ minimumResultsForSearch: Infinity });
        })
        .DataTable({
          serverSide: true,
          processing: true,
          ajax: {
            url: window.location.pathname,
            data: (query) => {
              if (filters) new FormData(filters).forEach((value, name) => { query[name] = value; });
            },
          },
          order: [],
          pageLength: 25,
          searchDelay: 300,
          columns: heads.map((th) => ({ orderable: th.hasAttribute("data-sort") })),
          language: {
            search: "",
            searchPlaceholder: table.dataset.search || say("Search"),
            lengthMenu: say("{menu} per page", { menu: "_MENU_" }),
            info: say("{start} to {end} of {total}", { start: "_START_", end: "_END_", total: "_TOTAL_" }),
            infoEmpty: say("Nothing to show"),
            infoFiltered: "(from _MAX_)",
            emptyTable: table.dataset.empty || say("Nothing here yet."),
            zeroRecords: say("No match. Try a shorter search."),
            processing: say("Loading"),
          },
        });
      if (filters) {
        $(filters).on("change", () => $(table).DataTable().draw());
        // The totals above a list also choose what it shows.
        const picks = Array.from(document.querySelectorAll("[data-pick-filter]"));
        const mark = () => picks.forEach((one) => one.setAttribute("aria-pressed", String(filters.elements[one.dataset.pickFilter].value === one.dataset.value)));
        picks.forEach((one) => one.addEventListener("click", () => $(filters.elements[one.dataset.pickFilter]).val(one.dataset.value).trigger("change")));
        $(filters).on("change", mark);
        mark();
        filters.addEventListener("submit", (event) => event.preventDefault());
      }
    });
  }
})();
