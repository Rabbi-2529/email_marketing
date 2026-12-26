(function () {
  "use strict";
  const form = document.querySelector("[data-pay]");
  const show = () => {
    const on = form.querySelector("[name=way]:checked");
    form.querySelectorAll("[data-way]").forEach((box) => { box.hidden = !on || box.dataset.way !== on.value; });
  };
  form.addEventListener("change", show);
  show();
})();
