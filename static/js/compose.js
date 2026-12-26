(function () {
  "use strict";
  const form = document.querySelector("[data-compose]"), $ = window.jQuery;
  const find = (name) => form.querySelector("[data-" + name + "]");
  const field = (name) => form.elements[name];
  const value = (name) => { const on = form.querySelector("[name=" + name + "]:checked"); return on ? on.value : ""; };

  // ---- The tabs show what each way needs. What was written stays.
  function show() {
    form.querySelectorAll("[data-for]").forEach((box) => { box.hidden = !box.dataset.for.split(" ").includes(value("way")); });
    find("later").hidden = value("when") !== "later";
    find("column-chips").hidden = value("way") !== "dynamic";
    form.querySelectorAll("[data-own]").forEach((box) => { box.hidden = Boolean(field("template").value); });
    find("chosen").hidden = !field("template").value;
  }
  form.addEventListener("change", show);

  // ---- Counting typed addresses
  const typed = field("emails"), count = find("typed-count"), help = count.textContent;
  const addresses = () => typed.value.split(/[\n,;]+/).filter((line) => line.trim()).length;
  typed.addEventListener("input", () => { const n = addresses(); count.textContent = n ? n.toLocaleString() + (n === 1 ? " address" : " addresses") : help; });

  // ---- The editor
  const area = find("rich"), content = field("content");
  area.innerHTML = clean(content.value);
  const insert = window.Panel.rich(area, find("tools"), (html) => { content.value = html; });
  function clean(html) { // after an error the text comes back; nothing in it may run
    const page = new DOMParser().parseFromString(html, "text/html");
    page.body.querySelectorAll("*").forEach((node) => {
      if (!/^(P|BR|STRONG|B|EM|I|U|A|UL|OL|LI|DIV|SPAN)$/.test(node.tagName)) { node.remove(); return; }
      Array.from(node.attributes).forEach((one) => { if (one.name !== "href" || !/^(https?|mailto|tel):/i.test(one.value)) node.removeAttribute(one.name); });
    });
    return page.body.innerHTML;
  }
  form.addEventListener("click", (event) => {
    const chip = event.target.closest("[data-insert]");
    if (chip) insert("{{" + chip.dataset.insert + "}}");
  });

  // ---- Windows
  const windowOf = (name) => form.querySelector('[data-dialog="' + name + '"]');
  form.addEventListener("click", (event) => {
    const open = event.target.closest("[data-open]");
    if (open) windowOf(open.dataset.open).showModal();
    if (event.target.closest("[data-close]")) event.target.closest("dialog").close();
    const pick = event.target.closest("[data-template]");
    if (pick) {
      field("template").value = pick.dataset.template;
      find("chosen-name").textContent = pick.dataset.name;
      find("chosen-frame").src = pick.dataset.show;
      if (pick.dataset.subject) field("subject").value = pick.dataset.subject;
      windowOf("templates").close();
      show();
    }
    if (event.target.closest("[data-write]")) { field("template").value = ""; show(); area.focus(); }
  });

  // ---- A file: read its columns at once
  const file = field("file"), note = find("file-note"), pick = find("column-pick"), chips = find("column-chips");
  let rows = 0;
  async function readFile() {
    find("column-field").hidden = true;
    chips.replaceChildren();
    field("column").value = "";
    rows = 0;
    if (!file.files.length) { note.textContent = ""; return; }
    note.className = "field-help";
    note.textContent = Panel.say("Reading the file");
    const body = new FormData();
    body.append("file", file.files[0]);
    body.append("csrfmiddlewaretoken", field("csrfmiddlewaretoken").value);
    try {
      const answer = await fetch(form.dataset.columnsUrl, { method: "POST", body });
      const data = await answer.json();
      if (!answer.ok) throw new Error(data.error);
      rows = data.rows;
      note.textContent = Panel.say(rows === 1 ? "{n} row found" : "{n} rows found", { n: rows.toLocaleString() });
      pick.replaceChildren(...data.columns.map((one, i) => new Option(one.title + (one.sample ? " (" + one.sample + ")" : ""), i, false, i === data.email)));
      if (data.email === null) pick.prepend(new Option(Panel.say("Choose"), "", true, true));
      field("column").value = data.email === null ? "" : data.email;
      find("column-field").hidden = false;
      $(pick).select2({ width: "100%", minimumResultsForSearch: 8 }).off("change.compose").on("change.compose", () => { field("column").value = pick.value; });
      chips.replaceChildren(...data.columns.filter((one) => one.key).map((one) => {
        const chip = document.createElement("button");
        chip.type = "button";
        chip.className = "chip chip-own";
        chip.dataset.insert = one.key;
        chip.textContent = one.title;
        return chip;
      }));
    } catch (error) {
      note.className = "field-error";
      note.textContent = error.message || Panel.say("The file could not be read.");
    }
  }
  file.addEventListener("change", readFile);

  // ---- What is wrong is shown under its field
  function mark(errors) {
    form.querySelectorAll("[data-error]").forEach((box) => box.remove());
    find("done").hidden = true;
    Object.entries(errors || {}).forEach(([name, text]) => {
      const input = name === "__all__" ? null : form.querySelector('[name="' + name + '"]');
      const box = document.createElement("div");
      box.dataset.error = name;
      box.setAttribute("role", "alert");
      box.textContent = text;
      const place = input && input.closest(".field");
      box.className = place ? "field-error" : "message message-error";
      if (place) place.append(box); else form.querySelector(".compose > .card").prepend(box);
    });
    const first = form.querySelector("[data-error]");
    if (first) first.scrollIntoView({ block: "center", behavior: "smooth" });
  }
  async function post(only) {
    const body = new FormData(form);
    if (only) body.append("only", only);
    const answer = await fetch(window.location.href, { method: "POST", body, headers: { "X-Requested-With": "fetch" } });
    return answer.json();
  }

  form.querySelectorAll("[data-only]").forEach((button) => button.addEventListener("click", async () => {
    button.disabled = true;
    mark();
    try {
      const data = await post(button.dataset.only);
      if (data.errors) { mark(data.errors); return; }
      if (data.html) {
        find("preview-subject").textContent = data.subject;
        find("preview-frame").srcdoc = data.html;
        windowOf("preview").showModal();
      } else {
        find("done").textContent = data.text;
        find("done").hidden = false;
      }
    } catch (error) {
      window.alert(Panel.say("That did not work. Check your connection and try again."));
    } finally { button.disabled = false; }
  }));

  // ---- Sending: ask once, then never twice
  let sending = false;
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (sending) return;
    const way = value("way"), n = way === "typed" ? addresses() : rows;
    const who = way === "group" ? Panel.say("the chosen groups") : way === "employee" ? Panel.say("the chosen employees")
      : n ? Panel.say(n === 1 ? "up to {n} person" : "up to {n} people", { n: n.toLocaleString() }) : Panel.say("these people");
    const text = value("when") === "later" ? Panel.say("Schedule this email for {who}?", { who }) : Panel.say("Send this email to {who} now?", { who });
    if (!window.confirm(text)) return;
    busy(true);
    try {
      const data = await post();
      if (data.go) { window.location.href = data.go; return; }
      mark(data.errors);
    } catch (error) {
      window.alert(Panel.say("We could not tell if it was sent. Look under Campaign before you try again."));
    }
    busy(false);
  });
  function busy(on) { sending = on; find("send").classList.toggle("is-busy", on); }
  window.addEventListener("pageshow", () => busy(false));
  show();
  if (typed.value) typed.dispatchEvent(new Event("input"));
  if (file.files.length) readFile();
})();
