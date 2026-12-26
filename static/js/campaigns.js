(function () {
  "use strict";
  // The lists and segments only matter when not everyone gets it.
  const who = document.querySelector("[data-who]");
  if (who) {
    const chosen = ["lists", "segments"].map((name) => document.querySelector("[name=" + name + "]").closest(".field"));
    const show = () => chosen.forEach((field) => { field.hidden = who.value === "everyone"; });
    window.jQuery(who).on("change", show);
    show();
  }
  // Follow a campaign while it is being sent.
  const box = document.querySelector("[data-campaign]");
  if (!box || box.dataset.campaign === "paused") return;
  const note = document.querySelector("[data-note]");
  const timer = setInterval(async () => {
    try {
      const data = await (await fetch("?progress=1")).json();
      if (data.status !== box.dataset.campaign || data.note !== (note ? note.textContent : "")) {
        clearInterval(timer);
        window.location.reload();
        return;
      }
      box.querySelector(".meter span").style.width = data.percent + "%";
      const done = box.querySelector("[data-done]");
      if (done) done.textContent = data.done.toLocaleString();
    } catch (error) { /* a missed check does not matter, the next one follows */ }
  }, 2000);
})();
