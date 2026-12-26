(function () {
  "use strict";
  // Each trigger needs other fields. The rest is hidden.
  const trigger = document.querySelector("[data-trigger]");
  const show = () => {
    document.querySelectorAll("[data-when]").forEach((input) => {
      input.closest(".field").hidden = !input.dataset.when.split(" ").includes(trigger.value);
    });
    document.querySelectorAll("[data-when-box]").forEach((box) => { box.hidden = box.dataset.whenBox !== trigger.value; });
  };
  window.jQuery(trigger).on("change", show);
  show();
})();
