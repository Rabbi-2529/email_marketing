(function () {
  "use strict";
  // A small text editor: bold, italic, lists, links. Panel.rich(area, tools, set) calls set(html)
  // after every change and returns a function that puts text where the cursor was.
  function button(text, name, action, title) {
    const made = document.createElement("button");
    made.type = "button";
    made.className = name;
    made.textContent = text;
    made.setAttribute("aria-label", title);
    made.title = title;
    made.addEventListener("click", action);
    made.addEventListener("mousedown", (event) => event.preventDefault()); // keeps the selection
    return made;
  }
  window.Panel.rich = function (area, tools, set) {
    let last = null;
    const run = (command, argument) => { area.focus(); document.execCommand(command, false, argument); set(area.innerHTML); };
    [["B", "bold", "Bold"], ["I", "italic", "Italic"], ["•", "insertUnorderedList", "List"], ["1.", "insertOrderedList", "Numbered list"]].forEach(([text, command, title]) => {
      tools.append(button(text, "tool tool-" + command, () => run(command), title));
    });
    tools.append(button("Link", "tool", () => {
      const chosen = window.getSelection().toString();
      const link = window.prompt(chosen ? "Where should “" + chosen + "” go?" : "Select some words first, then choose Link.", "https://");
      if (chosen && link) run("createLink", link);
    }, "Link"));
    area.addEventListener("focus", () => document.execCommand("defaultParagraphSeparator", false, "p"));
    area.addEventListener("input", () => set(area.innerHTML));
    area.addEventListener("paste", (event) => { // words only, not the look of the page they came from
      event.preventDefault();
      document.execCommand("insertText", false, event.clipboardData.getData("text/plain"));
    });
    area.addEventListener("drop", (event) => event.preventDefault());
    area.addEventListener("blur", () => { const s = window.getSelection(); if (s.rangeCount && area.contains(s.anchorNode)) last = s.getRangeAt(0).cloneRange(); });
    return (text) => {
      area.focus();
      if (last) { const s = window.getSelection(); s.removeAllRanges(); s.addRange(last); }
      document.execCommand("insertText", false, text);
      set(area.innerHTML);
    };
  };
})();
