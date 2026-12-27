// Moving pictures that show how something is done. One plays by itself while it can be seen, and stays on one step when somebody clicks it or prefers less motion.
(function () {
  const say = window.Panel.say;
  const calm = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const PER_STEP = 3400;

  // Each picture keeps its own step. It gives back a way to begin again.
  function start(guide) {
    const stage = guide.querySelector("[data-guide-stage]");
    const hand = guide.querySelector("[data-guide-hand]");
    const play = guide.querySelector("[data-guide-play]");
    const steps = [...guide.querySelectorAll("[data-go]")];
    const typed = [...stage.querySelectorAll("[data-type]")].map((node) => ({
      node, step: Number(node.dataset.type), text: node.textContent,
    }));
    let step = 1, playing = !calm, seen = false, next = null, typing = null;

    function point(target) {
      const place = target.getBoundingClientRect(), frame = stage.getBoundingClientRect();
      const x = place.left - frame.left + Math.min(place.width / 2, 60);
      const y = place.top - frame.top + place.height * 0.6;
      hand.style.transform = `translate(${x}px, ${y}px)`;
    }

    function write(moving) {
      clearInterval(typing);
      typed.forEach((item) => {
        item.node.textContent = item.step < step || (item.step === step && !moving) ? item.text : "";
      });
      if (!moving) return;
      let shown = 0;
      typing = setInterval(() => {
        shown += 1;
        let left = false;
        typed.filter((item) => item.step === step).forEach((item) => {
          // Long values are pasted, so they appear in about a second whatever their length.
          const now = Math.ceil((item.text.length * shown) / 20);
          item.node.textContent = item.text.slice(0, now);
          left = left || now < item.text.length;
        });
        if (!left) clearInterval(typing);
      }, 50);
    }

    function show(number, moving) {
      step = number;
      stage.dataset.step = step;
      stage.querySelectorAll("[data-from]").forEach((part) => {
        part.hidden = step < Number(part.dataset.from) || step > Number(part.dataset.to);
      });
      steps.forEach((button) => {
        const current = Number(button.dataset.go) === step;
        button.classList.toggle("is-on", current);
        if (current) button.setAttribute("aria-current", "step");
        else button.removeAttribute("aria-current");
      });
      write(moving);
      const target = stage.querySelector(`[data-at="${step}"]`);
      stage.querySelectorAll(".is-at").forEach((node) => node.classList.remove("is-at"));
      hand.classList.toggle("is-away", !target);
      if (target) {
        point(target);
        target.classList.add("is-at");
      }
    }

    function run() {
      clearTimeout(next);
      if (!playing || !seen) return;
      next = setTimeout(() => {
        show(step === steps.length ? 1 : step + 1, true);
        run();
      }, PER_STEP);
    }

    function setPlaying(on) {
      playing = on;
      play.textContent = say(on ? "Pause" : "Play");
      run();
    }

    steps.forEach((button) => button.addEventListener("click", () => {
      setPlaying(false);
      show(Number(button.dataset.go), !calm);
    }));
    play.addEventListener("click", () => setPlaying(!playing));
    window.addEventListener("resize", () => show(step, false));
    new IntersectionObserver((entries) => {
      seen = entries[entries.length - 1].isIntersecting;
      if (seen) show(step, false);  // in a closed window nothing had a place yet
      run();
    }, { threshold: 0.2 }).observe(stage);

    play.hidden = false;
    show(1, false);
    setPlaying(playing);
    return () => { show(1, false); setPlaying(!calm); };
  }

  const guides = new Map([...document.querySelectorAll("[data-guide]")].map((guide) => [guide, start(guide)]));

  const box = document.querySelector("[data-guide-window]");
  if (!box) return;
  const ways = [...box.querySelectorAll("[name=guide-way]")];
  function choose() {
    const way = ways.find((one) => one.checked).value;
    guides.forEach((begin, guide) => {
      guide.hidden = guide.dataset.way !== way;
      if (!guide.hidden) begin();
    });
  }
  box.addEventListener("change", choose);
  document.querySelector("[data-guide-open]").addEventListener("click", () => {
    const now = document.querySelector("[name=way]:checked");
    ways.forEach((one) => { one.checked = one.value === now.value; });
    box.showModal();
    choose();
  });
  box.querySelector("[data-guide-close]").addEventListener("click", () => box.close());
})();
