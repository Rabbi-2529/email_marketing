// Shows unsaved branding choices on the whole page.
(function () {
  "use strict";
  const form = document.querySelector("[data-branding]");
  const own = form.querySelector("[data-own-colours]");
  const swatches = form.querySelectorAll("[data-own-swatches] span");
  const problem = form.querySelector("[data-preview-error]");
  const style = document.getElementById("theme");
  const names = ["palette", "side", "main", "soft", "page", "font", "corners"];
  const startName = document.querySelector("[data-sample-name]").textContent;
  let timer;
  let latest = 0;

  function showOwn() {
    own.hidden = form.elements.palette.value !== "custom";
    ["side", "main", "soft"].forEach((name, i) => {
      swatches[i].style.background = form.elements[name].value;
    });
  }

  function loadFont(url) {
    if (!url || document.querySelector('link[href="' + url + '"]')) return;
    const link = document.createElement("link");
    link.rel = "stylesheet";
    link.href = url;
    document.head.append(link);
  }

  async function preview() {
    const turn = ++latest;
    const query = new URLSearchParams(names.map((name) => [name, form.elements[name].value]));
    try {
      const response = await fetch(form.dataset.previewUrl + "?" + query);
      const data = await response.json();
      if (turn !== latest) return; // a newer choice is already on its way
      problem.textContent = (data.errors || []).join(" ");
      if (data.css) {
        loadFont(data.font_url);
        style.textContent = data.css;
      }
    } catch (error) {
      if (turn === latest) problem.textContent = "The preview could not load. You can still save.";
    }
  }

  function changed() {
    showOwn();
    clearTimeout(timer);
    timer = setTimeout(preview, 120);
  }

  names.forEach((name) => {
    const field = form.elements[name];
    if (field instanceof RadioNodeList) field.forEach((radio) => radio.addEventListener("change", changed));
    else if (field.type === "color") field.addEventListener("input", changed);
    else window.jQuery ? window.jQuery(field).on("change", changed) : field.addEventListener("change", changed);
  });

  form.elements.display_name.addEventListener("input", (event) => {
    const name = event.target.value.trim() || startName;
    document.querySelectorAll("[data-sample-name], [data-brand-name]").forEach((el) => { el.textContent = name; });
    const letter = document.querySelector("[data-brand-letter]");
    if (letter) letter.textContent = name.charAt(0);
  });

  showOwn();
  if (form.querySelector(".field-error:not(:empty)")) preview();
})();
