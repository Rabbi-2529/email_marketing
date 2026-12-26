// Ticking rows and acting on them.
(function () {
  "use strict";
  const form = document.querySelector("[data-bulk]");
  const table = document.querySelector("table[data-table]");
  const all = table.querySelector("[data-pick-all]");
  const label = form.querySelector("[data-bulk-count]");
  const exportLink = document.querySelector("[data-export]");
  const filters = document.querySelector("[data-filters]");

  const picks = () => Array.from(table.querySelectorAll("[data-pick]"));
  function refresh() {
    const chosen = picks().filter((box) => box.checked);
    form.hidden = !chosen.length;
    label.textContent = chosen.length + " chosen";
    all.checked = chosen.length > 0 && chosen.length === picks().length;
    all.indeterminate = chosen.length > 0 && !all.checked;
  }
  all.addEventListener("change", () => {
    picks().forEach((box) => { box.checked = all.checked; });
    refresh();
  });
  table.addEventListener("change", refresh);
  window.jQuery(table).on("draw.dt", refresh);

  form.addEventListener("submit", (event) => {
    const action = form.elements.action.value;
    if (action === "delete" && !window.confirm("Delete the chosen contacts? This cannot be undone.")) {
      event.preventDefault();
      return;
    }
    form.querySelectorAll("[name=ids]").forEach((input) => input.remove());
    picks().filter((box) => box.checked).forEach((box) => {
      const input = document.createElement("input");
      input.type = "hidden"; input.name = "ids"; input.value = box.value;
      form.append(input);
    });
  });

  // The export holds whatever the filters show.
  function pointExport() {
    exportLink.href = exportLink.dataset.export + "?" + new URLSearchParams(new FormData(filters));
  }
  window.jQuery(filters).on("change", pointExport);
  pointExport();
})();
