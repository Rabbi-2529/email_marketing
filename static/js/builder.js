// The email builder. Django draws the email; this file only edits the list of blocks.
(function () {
  "use strict";
  const $ = window.jQuery;
  const setup = JSON.parse(document.getElementById("builder-setup").textContent);
  const root = document.querySelector("[data-builder]");
  const find = (name, scope) => (scope || document).querySelector("[data-" + name + "]");
  const list = find("blocks"), frame = find("frame"), state = find("state"), errorBox = find("error");
  const library = find("library"), testWindow = find("test");
  const design = setup.design;
  let revision = setup.revision;
  let changes = 0, savedAt = 0, turn = 0, timer, dark = false, open = null, libraryFor = null;

  function make(tag, className, text) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text !== undefined) element.textContent = text;
    return element;
  }
  function button(text, className, action, label) {
    const element = make("button", className, text);
    element.type = "button";
    if (label) { element.setAttribute("aria-label", label); element.title = label; }
    element.addEventListener("click", action);
    return element;
  }
  const newId = () => Array.from(crypto.getRandomValues(new Uint8Array(6)), (n) => n.toString(16).padStart(2, "0")).join("");
  const clone = (value) => JSON.parse(JSON.stringify(value));

  async function send(url, body) {
    const form = body instanceof FormData;
    const response = await fetch(url, {
      method: "POST", body: form ? body : JSON.stringify(body),
      headers: { "X-CSRFToken": root.dataset.csrf, ...(form ? {} : { "Content-Type": "application/json" }) },
    });
    let data;
    try { data = await response.json(); } catch (error) { data = {}; }
    if (!response.ok) throw new Error(data.error || "That did not work. Reload the page and try again.");
    return data;
  }
  const current = () => ({
    design, dark,
    name: root.querySelector("[name=name]").value,
    kind: root.querySelector("[name=kind]").value,
    subject: root.querySelector("[name=subject]").value,
    preheader: root.querySelector("[name=preheader]").value,
  });

  // ---- Preview and saving ----
  function changed() {
    changes += 1;
    state.textContent = "Not saved yet";
    refresh();
  }
  function refresh(now) {
    clearTimeout(timer);
    timer = setTimeout(preview, now ? 0 : 300);
  }
  async function preview() {
    const mine = ++turn;
    try {
      const data = await send(setup.urls.preview, current());
      if (mine !== turn) return; // a newer change is already on its way
      const top = frame.contentWindow ? frame.contentWindow.scrollY : 0;
      frame.onload = () => {
        frame.contentWindow.scrollTo(0, top);
        frame.contentDocument.addEventListener("click", pickFromPreview);
        mark();
      };
      frame.srcdoc = data.html;
      find("subject").textContent = data.subject;
      showProblems(data.problems);
      errorBox.hidden = true;
    } catch (error) {
      if (mine === turn) fail(error);
    }
  }
  function fail(error) { errorBox.textContent = error.message; errorBox.hidden = false; }

  function showProblems(problems) {
    const items = find("problem-list");
    items.replaceChildren(...problems.map((problem) => {
      const item = make("li");
      if (problem.block) item.append(button(problem.text, "link-button", () => openBlock(problem.block, true)));
      else item.textContent = problem.text;
      return item;
    }));
    find("problems").hidden = !problems.length;
  }

  async function save() {
    const at = changes;
    state.textContent = "Saving";
    try {
      const data = await send(setup.urls.save, { ...current(), revision });
      revision = data.revision;
      savedAt = at;
      state.textContent = changes === savedAt ? "Saved" : "Not saved yet";
      errorBox.hidden = true;
    } catch (error) {
      state.textContent = "Not saved";
      fail(error);
    }
  }
  find("save").addEventListener("click", save);
  document.addEventListener("keydown", (event) => {
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") { event.preventDefault(); save(); }
  });
  window.addEventListener("beforeunload", (event) => { if (changes !== savedAt) event.preventDefault(); });

  // ---- Choosing a block, from either side ----
  function pickFromPreview(event) {
    event.preventDefault();
    const target = event.target.closest("[data-block]");
    if (target) openBlock(target.dataset.block, true);
  }
  function mark() {
    const page = frame.contentDocument;
    if (!page || !page.body) return;
    const line = getComputedStyle(root).getPropertyValue("--main");
    page.querySelectorAll("[data-block]").forEach((part) => {
      part.style.cursor = "pointer";
      part.style.outline = part.dataset.block === open ? "3px solid " + line : "";
      part.style.outlineOffset = "-3px";
    });
  }
  function openBlock(id, scroll) {
    open = id;
    list.querySelectorAll(".block").forEach((card) => {
      const isOpen = card.dataset.id === id;
      card.querySelector(".block-body").hidden = !isOpen;
      card.querySelector(".block-name").setAttribute("aria-expanded", isOpen);
      card.classList.toggle("open", isOpen);
      if (isOpen) {
        const body = card.querySelector(".block-body");
        if (!body.children.length) fillBody(body, design.blocks.find((block) => block.id === id));
        if (scroll) card.scrollIntoView({ block: "nearest", behavior: "smooth" });
      }
    });
    mark();
    const part = frame.contentDocument && frame.contentDocument.querySelector('[data-block="' + id + '"]');
    if (part && !scroll) part.scrollIntoView({ block: "center", behavior: "smooth" });
  }

  // ---- The list of blocks ----
  function hint(block) {
    const text = block.title || block.button || block.code || (block.text || "").replace(/<[^>]+>/g, " ") || block.alt || block.address || "";
    const box = document.createElement("textarea"); // turns &amp; back into &
    box.innerHTML = text;
    return box.value.trim().slice(0, 60);
  }
  function drawList() {
    list.replaceChildren(...design.blocks.map((block) => {
      const card = make("div", "card block");
      card.dataset.id = block.id;
      const fixed = block.type === "footer";
      if (fixed) card.classList.add("block-fixed");
      const head = make("div", "block-head");
      const handle = make("span", "block-handle", fixed ? "" : "⠿");
      handle.setAttribute("aria-hidden", "true");
      const name = button("", "block-name", () => openBlock(open === block.id ? null : block.id));
      name.append(make("strong", "", setup.blocks[block.type].label), make("span", "sub block-hint", hint(block)));
      head.append(handle, name);
      if (!fixed) {
        head.append(
          button("↑", "tool", () => move(block, -1), "Move up"),
          button("↓", "tool", () => move(block, 1), "Move down"),
          button("⧉", "tool", () => duplicate(block), "Copy"),
          button("✕", "tool", () => removeBlock(block), "Remove"),
        );
      }
      const body = make("div", "block-body");
      body.hidden = true;
      card.append(head, body);
      return card;
    }));
    if (open) openBlock(open, true);
  }
  const place = (block) => design.blocks.indexOf(block);
  function move(block, by) {
    const from = place(block), to = from + by;
    if (to < 0 || to >= design.blocks.length || design.blocks[to].type === "footer") return;
    design.blocks.splice(to, 0, design.blocks.splice(from, 1)[0]);
    drawList(); changed();
  }
  function duplicate(block) { insert({ ...clone(block), id: newId() }, place(block) + 1); }
  function removeBlock(block) {
    design.blocks.splice(place(block), 1);
    if (open === block.id) open = null;
    drawList(); changed();
  }
  function insert(block, at) {
    const end = design.blocks.findIndex((other) => other.type === "footer");
    const last = end < 0 ? design.blocks.length : end;
    design.blocks.splice(Math.min(at === undefined ? last : at, last), 0, block);
    open = block.id;
    drawList(); changed();
  }
  window.Sortable.create(list, {
    handle: ".block-handle", filter: ".block-fixed", preventOnFilter: false, animation: 150,
    onMove: (event) => !event.related.classList.contains("block-fixed"),
    onEnd() {
      const order = Array.from(list.children, (card) => card.dataset.id);
      design.blocks.sort((a, b) => order.indexOf(a.id) - order.indexOf(b.id));
      changed();
    },
  });

  // ---- Adding ----
  function drawKinds() {
    const box = find("kinds"), panel = find("add");
    box.replaceChildren(...Object.entries(setup.blocks).filter(([kind]) => kind !== "footer").map(([kind, block]) =>
      button(block.label, "btn btn-small", () => {
        panel.open = false;
        insert({ ...clone(setup.fresh[kind]), id: newId() });
      })));
    if (setup.saved.length) box.append(make("p", "block-saved-title", "Your saved blocks"));
    setup.saved.forEach((saved) => {
      const row = make("span", "block-saved");
      row.append(
        button(saved[1], "btn btn-small", () => { panel.open = false; insert({ ...clone(saved[2]), id: newId() }); }),
        button("✕", "tool", async () => {
          if (!window.confirm("Remove the saved block “" + saved[1] + "”? Emails that use it keep it.")) return;
          try { await send(setup.urls.blocks, { remove: saved[0] }); } catch (error) { fail(error); return; }
          setup.saved.splice(setup.saved.indexOf(saved), 1);
          drawKinds();
        }, "Remove saved block " + saved[1]),
      );
      box.append(row);
    });
  }

  // ---- The forms, drawn from what Django says each block has ----
  function style(scope) { window.Panel.styleSelects(scope); window.Panel.styleDates(scope); }

  function fillBody(body, block) {
    const label = setup.blocks[block.type].fields;
    label.forEach((spec) => body.append(drawField(spec, block)));
    if (block.type !== "footer") {
      const options = [["", "Everyone"], ...setup.segments.map(([id, name]) => [id, name])];
      if (block.segment !== null && !setup.segments.some(([id]) => id === block.segment)) options.push([block.segment, "A segment that was removed"]);
      body.append(selectField("Show this block to", options, block.segment === null ? "" : block.segment, (value) => {
        block.segment = value === "" ? null : Number(value); changed();
      }));
      body.append(button("Save this block for other emails", "btn btn-small", async () => {
        const name = window.prompt("Name for this block:");
        if (!name) return;
        try {
          const saved = await send(setup.urls.blocks, { name, block });
          setup.saved.push([saved.id, saved.name, saved.block]);
          drawKinds();
          state.textContent = "Block saved";
        } catch (error) { fail(error); }
      }));
    }
    style(body);
  }
  let counter = 0;
  function wrap(text, input, help) {
    const box = make("div", "field"), label = make("label", "", text);
    input.id = "bf-" + ++counter;
    label.htmlFor = input.id;
    box.append(label, input);
    if (help) box.append(make("div", "field-help", help));
    return box;
  }
  function selectField(text, options, value, action) {
    const select = make("select");
    select.setAttribute("data-select", "");
    options.forEach(([key, label]) => select.add(new Option(label, key, false, String(key) === String(value))));
    $(select).on("change", () => action(select.value));
    return wrap(text, select);
  }

  function drawField(spec, holder) {
    const set = (value) => {
      holder[spec.name] = value;
      const card = list.querySelector('.block[data-id="' + open + '"]');
      const block = design.blocks.find((other) => other.id === open);
      if (card && block) card.querySelector(".block-hint").textContent = hint(block);
      changed();
    };
    const value = holder[spec.name];
    if (spec.kind === "items") return drawItems(spec, holder);
    if (spec.kind === "choice") return selectField(spec.label, spec.choices, value, set);
    if (spec.kind === "rich") return drawRich(spec, value, set);
    if (spec.kind === "picture") return drawPicture(spec, value, set);
    if (spec.kind === "colour") return drawColour(spec, value, set);
    const input = make("input");
    input.type = spec.kind === "moment" ? "datetime-local" : "text";
    if (spec.kind === "link") { input.inputMode = "url"; input.placeholder = "https://"; }
    input.value = value || "";
    input.addEventListener(spec.kind === "moment" ? "change" : "input", () => set(input.value));
    const box = wrap(spec.label, input, spec.help);
    if (spec.kind === "line") box.append(detailPicker((text) => {
      input.setRangeText(text, input.selectionStart, input.selectionEnd, "end");
      input.dispatchEvent(new Event("input", { bubbles: true }));
      input.focus();
    }));
    return box;
  }
  function detailPicker(action) {
    const menu = make("details", "details-menu");
    menu.append(make("summary", "", "Add a personal detail"));
    const box = make("div", "block-kinds");
    Object.entries(setup.details).forEach(([key, label]) => box.append(button(label, "btn btn-small", () => {
      menu.open = false;
      action(key === "first_name" ? "{{first_name|friend}}" : "{{" + key + "}}");
    })));
    menu.append(box);
    return menu;
  }

  function drawRich(spec, value, set) {
    const box = make("div", "field"), label = make("div", "label", spec.label);
    const tools = make("div", "rich-tools"), area = make("div", "rich");
    label.id = "bf-" + ++counter;
    area.contentEditable = "true";
    area.setAttribute("role", "textbox");
    area.setAttribute("aria-multiline", "true");
    area.setAttribute("aria-labelledby", label.id);
    area.innerHTML = value || ""; // already cleaned by the server
    const run = (command, argument) => { area.focus(); document.execCommand(command, false, argument); set(area.innerHTML); };
    [["B", "bold", "Bold"], ["I", "italic", "Italic"], ["•", "insertUnorderedList", "List"], ["1.", "insertOrderedList", "Numbered list"]].forEach(([text, command, title]) => {
      const tool = button(text, "tool tool-" + command, () => run(command), title);
      tool.addEventListener("mousedown", (event) => event.preventDefault()); // keeps the selection
      tools.append(tool);
    });
    const linkTool = button("Link", "tool", () => {
      const chosen = window.getSelection().toString();
      const link = window.prompt(chosen ? "Where should “" + chosen + "” go?" : "Select some words first, then choose Link.", "https://");
      if (chosen && link) run("createLink", link);
    }, "Link");
    linkTool.addEventListener("mousedown", (event) => event.preventDefault());
    tools.append(linkTool);
    area.addEventListener("focus", () => document.execCommand("defaultParagraphSeparator", false, "p"));
    area.addEventListener("input", () => set(area.innerHTML));
    area.addEventListener("paste", (event) => { // words only, not the look of the page they came from
      event.preventDefault();
      document.execCommand("insertText", false, event.clipboardData.getData("text/plain"));
    });
    area.addEventListener("drop", (event) => event.preventDefault());
    let last = null;
    area.addEventListener("blur", () => { const s = window.getSelection(); if (s.rangeCount && area.contains(s.anchorNode)) last = s.getRangeAt(0).cloneRange(); });
    box.append(label, tools, area, detailPicker((text) => {
      area.focus();
      if (last) { const s = window.getSelection(); s.removeAllRanges(); s.addRange(last); }
      document.execCommand("insertText", false, text);
      set(area.innerHTML);
    }));
    return box;
  }

  function drawColour(spec, value, set) {
    const input = make("input");
    input.type = "color";
    const brand = getComputedStyle(root).getPropertyValue(spec.name === "back" ? "--page" : "--main").trim();
    input.value = value || brand;
    const box = wrap(spec.label, input);
    const clear = button("Use my brand colour", "link-button", () => { input.value = brand; clear.hidden = true; set(""); });
    clear.hidden = !value;
    input.addEventListener("input", () => { clear.hidden = false; set(input.value); });
    box.append(clear);
    return box;
  }

  function drawPicture(spec, value, set) {
    const box = make("div", "field"), row = make("div", "picture-field"), image = make("img");
    image.alt = "";
    const choose = button("", "btn btn-small", () => openLibrary((picture) => { set(picture.id); show(picture.id); }));
    const clear = button("Remove", "btn btn-small", () => { set(""); show(""); });
    function show(id) {
      image.hidden = clear.hidden = !id;
      if (id) image.src = setup.pictures[id] || "";
      choose.textContent = id ? "Change" : "Choose picture";
    }
    show(value);
    row.append(image, choose, clear);
    box.append(make("div", "label", spec.label), row);
    return box;
  }

  function drawItems(spec, holder) {
    const box = make("div", "items");
    function draw() {
      const items = holder[spec.name];
      const rows = items.map((item, index) => {
        const part = make("fieldset", "item");
        part.append(make("legend", "", (item.name || spec.label) + " (" + (index + 1) + ")"));
        spec.fields.forEach((field) => part.append(drawField(field, item)));
        const tools = make("div", "item-tools");
        if (index) tools.append(button("Move up", "btn btn-small", () => { items.splice(index - 1, 0, items.splice(index, 1)[0]); draw(); changed(); }));
        tools.append(button("Remove", "btn btn-small", () => { items.splice(index, 1); draw(); changed(); }));
        part.append(tools);
        return part;
      });
      box.replaceChildren(...rows);
      if (items.length < spec.most) box.append(button("Add another", "btn btn-small", () => {
        items.push(Object.fromEntries(spec.fields.map((field) => [field.name, field.start])));
        draw(); changed();
      }));
      style(box);
    }
    draw();
    return box;
  }

  // ---- Pictures ----
  let page = 1;
  function openLibrary(action) {
    libraryFor = action; page = 1;
    find("pictures").replaceChildren();
    find("library-error").textContent = "";
    library.showModal();
    loadPictures();
  }
  async function loadPictures() {
    try {
      const data = await (await fetch(setup.urls.pictures + "?page=" + page)).json();
      data.pictures.forEach((picture) => find("pictures").append(pictureButton(picture)));
      if (page === 1 && !data.pictures.length) find("pictures").append(make("p", "muted", "No pictures yet. Upload your first one."));
      find("more").hidden = !data.more;
    } catch (error) { find("library-error").textContent = "The pictures could not be loaded."; }
  }
  function pictureButton(picture) {
    const element = button("", "library-item", () => usePicture(picture), picture.name);
    const image = make("img");
    image.src = picture.url; image.alt = ""; image.loading = "lazy";
    element.append(image);
    return element;
  }
  function usePicture(picture) {
    setup.pictures[picture.id] = picture.url;
    libraryFor(picture);
    library.close();
  }
  find("more").addEventListener("click", () => { page += 1; loadPictures(); });
  find("upload").addEventListener("change", async (event) => {
    const file = event.target.files[0];
    if (!file) return;
    const body = new FormData();
    body.append("file", file);
    find("upload-label").textContent = "Uploading";
    try { usePicture({ ...(await send(setup.urls.pictures, body)), name: file.name }); }
    catch (error) { find("library-error").textContent = error.message; }
    find("upload-label").textContent = "Upload a picture";
    event.target.value = "";
  });
  document.querySelectorAll("[data-close]").forEach((element) => element.addEventListener("click", () => element.closest("dialog").close()));

  // ---- Test email ----
  find("open-test").addEventListener("click", () => testWindow.showModal());
  const testForm = find("test-form");
  if (testForm) testForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    const result = find("test-result"), submit = testForm.querySelector("button");
    submit.disabled = true;
    result.className = "muted"; result.textContent = "Sending";
    try {
      const data = await send(setup.urls.test, { ...current(), sender: Number(testForm.elements.sender.value), to: testForm.elements.to.value });
      result.className = "field-ok"; result.textContent = data.text;
    } catch (error) { result.className = "field-error"; result.textContent = error.message; }
    submit.disabled = false;
  });

  // ---- Preview controls ----
  document.querySelectorAll("[data-size]").forEach((element) => element.addEventListener("click", () => {
    document.querySelectorAll("[data-size]").forEach((other) => {
      other.classList.toggle("on", other === element);
      other.setAttribute("aria-pressed", other === element);
    });
    frame.classList.toggle("phone", element.dataset.size === "phone");
  }));
  find("dark").addEventListener("click", (event) => {
    dark = !dark;
    event.currentTarget.setAttribute("aria-pressed", dark);
    event.currentTarget.classList.toggle("btn-main", dark);
    refresh(true);
  });

  ["name", "subject", "preheader"].forEach((name) => root.querySelector("[name=" + name + "]").addEventListener("input", changed));
  root.querySelectorAll("input[data-details]").forEach((input) => input.parentElement.append(detailPicker((text) => {
    input.setRangeText(text, input.selectionStart, input.selectionEnd, "end");
    input.focus(); changed();
  })));
  $(root).find("[name=kind]").on("change", changed);
  setup.settings.forEach((spec) => find("look").append(drawField(spec, design.settings)));
  style(find("look"));
  drawKinds();
  drawList();
  refresh(true);
})();
