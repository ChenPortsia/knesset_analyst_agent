// The data's scope under the chat's input on the start screen (from /pages/scope.json).
// Fetched once the chat shows (the login page loads this script too, before the login).
(() => {
  let text = null, asking = false;
  setInterval(() => {
    const input = document.querySelector("#chat-input");
    const empty = !document.querySelector(".message-content");  // no messages yet
    let note = document.getElementById("scope-note");
    if (!input) return;
    if (!text && !asking) {
      asking = true;
      fetch("/pages/scope.json", { credentials: "same-origin" })
        .then((r) => (r.ok ? r.json() : null))
        .then((d) => { text = d && d.text; })
        .finally(() => { asking = false; });
      return;
    }
    if (!text || !empty) { if (note && !empty) note.remove(); return; }
    if (!note) {
      note = document.createElement("div");
      note.id = "scope-note";
      note.dir = "rtl";
      note.style.cssText = "font-size:13px;opacity:.75;text-align:center;margin:12px auto 0;max-width:720px";
      const box = input.closest("form") || input.parentElement.parentElement;
      box.insertAdjacentElement("afterend", note);
    }
    note.textContent = text;
  }, 800);
})();
