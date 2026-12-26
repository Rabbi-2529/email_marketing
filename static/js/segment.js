// Building segment rules, with a live count of who matches.
(function () {
  "use strict";
  const $ = window.jQuery;
  const setup = JSON.parse(document.getElementById("segment-setup").textContent);
  const form = document.querySelector("[data-segment]");
  const list = form.querySelector("[data-rules]");
  const result = form.querySelector("[data-count]");
  const kinds = Object.fromEntries(setup.fields.map((field) => [field.name, field.kind]));
  let timer;
  let latest = 0;

  function select(options, value, label) {
    const element = document.createElement("select");
    element.setAttribute("data-select", "");
    element.setAttribute("aria-label", label);
    options.forEach(([key, text]) => element.add(new Option(text, key, false, String(key) === String(value))));
    return element;
  }

  function valueInput(rule) {
    const kind = kinds[rule.field];
    if (setup.noValue.includes(rule.op)) return null;
    if (kind === "group") {
      return select([["", "Choose"], ...setup.groups[rule.field]], rule.value, "Which one");
    }
    const input = document.createElement("input");
    const isDate = (kind === "date" || kind === "added") && rule.op !== "last_days";
    input.type = isDate ? "date" : rule.op === "last_days" || kind === "number" ? "number" : "text";
    if (input.type === "number") input.step = "any";
    input.value = rule.value === undefined ? "" : rule.value;
    input.setAttribute("aria-label", "Value");
    return input;
  }

  // Redraws one row. Each choice decides what the next box can hold.
  function draw(row, rule) {
    $(row).find("select").each(function () { if ($(this).data("select2")) $(this).select2("destroy"); });
    row.replaceChildren();
    row.rule = rule;
    const ops = setup.ops[kinds[rule.field]];
    if (!(rule.op in ops)) rule.op = Object.keys(ops)[0];

    const cells = [
      select(setup.fields.map((field) => [field.name, field.label]), rule.field, "Field"),
      select(Object.entries(ops), rule.op, "Compare"),
      valueInput(rule),
    ].map((element) => {
      const cell = document.createElement("div");
      cell.className = "field";
      if (element) cell.append(element);
      row.append(cell);
      return element;
    });
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "btn";
    remove.textContent = "Remove";
    remove.addEventListener("click", () => { row.remove(); changed(); });
    row.append(remove);

    window.Panel.styleSelects(row);
    window.Panel.styleDates(row);
    $(cells[0]).on("change", () => { draw(row, { field: cells[0].value }); changed(); });
    $(cells[1]).on("change", () => { draw(row, { ...rule, op: cells[1].value, value: kinds[rule.field] === "text" ? rule.value : "" }); changed(); });
    if (cells[2]) $(cells[2]).on("input change", () => { rule.value = cells[2].value; changed(); });
  }

  function add(rule) {
    const row = document.createElement("div");
    row.className = "rule";
    list.append(row);
    draw(row, rule);
  }

  function rules() { return Array.from(list.children).map((row) => row.rule); }

  function changed() {
    form.elements.rules.value = JSON.stringify(rules());
    clearTimeout(timer);
    timer = setTimeout(count, 350);
  }

  async function count() {
    const turn = ++latest;
    const query = new URLSearchParams({
      rules: form.elements.rules.value,
      match: form.elements.match_all.value === "True" ? "all" : "any",
    });
    let text;
    try {
      const data = await (await fetch(form.dataset.countUrl + "?" + query)).json();
      text = data.error || data.count.toLocaleString() + " match now, " + data.sendable.toLocaleString() + " can be emailed.";
    } catch (error) {
      text = "The count could not load. You can still save.";
    }
    if (turn === latest) result.textContent = text;
  }

  form.querySelector("[data-add-rule]").addEventListener("click", () => { add({ field: "email" }); changed(); });
  $(form.elements.match_all).on("change", changed);
  (Array.isArray(setup.rules) ? setup.rules : [])
    .filter((rule) => rule && rule.field in kinds)
    .forEach((rule) => add({ ...rule }));
  if (!list.children.length) add({ field: "list" });
  changed();
})();
