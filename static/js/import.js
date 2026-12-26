// Follows a running import, then reloads to show the result.
(function () {
  "use strict";
  const box = document.querySelector("[data-progress]");
  if (!box) return;
  const timer = setInterval(async () => {
    try {
      const data = await (await fetch("?progress=1")).json();
      if (!data.busy || data.stuck !== (box.dataset.stuck === "True")) {
        clearInterval(timer);
        window.location.reload();
        return;
      }
      box.querySelector(".meter span").style.width = data.percent + "%";
      box.querySelector("[data-done]").textContent = data.done.toLocaleString();
    } catch (error) { /* a missed check does not matter, the next one follows */ }
  }, 1500);
})();
