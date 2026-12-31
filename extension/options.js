"use strict";

for (const e of document.querySelectorAll("[data-t]")) e.textContent = browser.i18n.getMessage(e.dataset.t);

const form = document.getElementById("options");
const DEFAULTS = { solo: false, calls: true, downloads: true, menu: true, groupList: true, groupListAfter: 1 };   // as OPTIONS in background.js
async function read() {
  for (const [name, value] of Object.entries(await browser.storage.local.get(DEFAULTS))) {
    const field = form.elements[name];
    if (field) field[field.type === "checkbox" ? "checked" : "value"] = value;
  }
  form.elements.groupListAfter.disabled = !form.elements.groupList.checked;
}
form.addEventListener("submit", e => e.preventDefault());
form.addEventListener("change", ({ target: f }) => {
  if (!f.reportValidity() || f.value === "") return;
  browser.storage.local.set({ [f.name]: f.type === "checkbox" ? f.checked : f.valueAsNumber });
});
browser.storage.onChanged.addListener(read);
read();

const show = (id, text) => { document.getElementById(id).textContent = text; };
async function status(ask = "status") {
  const s = await browser.runtime.sendMessage({ ask });
  document.getElementById("away").hidden = !!s;
  document.getElementById("here").hidden = !s;
  document.getElementById("noscript").hidden = !s || s.script;
  if (!s) return;
  show("windows", s.windows === "none" ? browser.i18n.getMessage("windowsNone") : s.windows);
  show("copies", s.copies ?? browser.i18n.getMessage("noCopies"));
  show("file", s.settings);
  document.getElementById("wrong").hidden = !s.problems.length;
  document.getElementById("problems").replaceChildren(...s.problems.map(p => Object.assign(document.createElement("li"), { textContent: p })));
}
document.getElementById("open").addEventListener("click", () => status("configure"));
// The file is edited in another window: look again on coming back.
window.addEventListener("focus", () => status());
status();
