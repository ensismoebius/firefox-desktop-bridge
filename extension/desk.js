"use strict";

// What the desktop shows while it happens in the browser: calls, downloads, and things sent to it.

// ── calls ────────────────────────────────────────────────────────────────────
const sharing = new Map();   // tab → what it uses now
const inUse = s => s && (s.camera || s.microphone || s.screen);
async function tellSharing() {
  tell("sharing", !(await option("calls")) ? [] : [...sharing].map(([tabId, t]) => ({ tabId, title: t.title, camera: !!t.camera, microphone: !!t.microphone, screen: !!t.screen })));
}
function noteSharing(tab) {
  if (inUse(tab.sharingState)) sharing.set(tab.id, { ...tab.sharingState, title: tab.title ?? "" });
  else if (!sharing.delete(tab.id)) return;
  tellSharing();
}
browser.tabs.onUpdated.addListener((id, change, tab) => noteSharing(tab), { properties: ["sharingState"] });
browser.tabs.onRemoved.addListener(id => { if (sharing.delete(id)) tellSharing(); });

// ── downloads ────────────────────────────────────────────────────────────────
// Firefox tells when one starts and ends, not how far it is: that is asked each second, only meanwhile.
let since = Date.now(), watching = null;
const item = d => ({
  id: d.id, path: d.filename, received: d.bytesReceived, total: d.totalBytes,
  state: d.state === "in_progress" && d.paused ? "paused" : d.state,
});
async function tellDownloads() {
  if (!(await option("downloads"))) { clearTimeout(watching); tell("downloads", []); return; }
  const all = await browser.downloads.search({ startedAfter: new Date(since).toISOString() });
  const shown = all.filter(d => !d.incognito).map(item);
  tell("downloads", shown);
  clearTimeout(watching);
  watching = shown.some(d => d.state === "in_progress") ? setTimeout(tellDownloads, 1000) : null;
}
for (const on of ["onCreated", "onChanged", "onErased"]) browser.downloads[on].addListener(tellDownloads);

// ── send to ──────────────────────────────────────────────────────────────────
// The entries come from the host's settings, which keep the commands: from here goes only which one it was.
const Menu = {
  entries: [],
  last: Promise.resolve([]),   // one at a time, or two would mix their entries

  build(entries = this.entries) {
    return this.last = this.last.then(() => this.make(entries), () => this.make(entries));
  },

  async make(entries) {
    this.entries = entries;
    await browser.menus.removeAll();
    if (!entries.length || !(await option("menu"))) return [];
    const lang = browser.i18n.getUILanguage(), refused = [];
    const add = made => new Promise(done => {
      const wrong = error => { browser.menus.remove(made.id).catch(() => {}); done(error); };
      try { browser.menus.create(made, () => browser.runtime.lastError ? wrong(browser.runtime.lastError.message) : done()); } catch (e) { wrong(e.message); }
    });
    await add({ id: "send", title: browser.i18n.getMessage("send"), contexts: [...new Set(entries.flatMap(e => e.where))] });
    for (const { id, title, where, sites } of entries) {
      const name = title[lang] ?? title[lang.split("-")[0]] ?? title.en ?? Object.values(title)[0];
      // On a link, the sites are about where it goes; elsewhere, about the page.
      const link = where.filter(w => w === "link"), rest = where.filter(w => w !== "link");
      const wrong = [
        link.length && await add({ id: `link ${id}`, parentId: "send", title: name, contexts: link, ...(sites.length ? { targetUrlPatterns: sites } : {}) }),
        rest.length && await add({ id: `page ${id}`, parentId: "send", title: name, contexts: rest, ...(sites.length ? { documentUrlPatterns: sites } : {}) }),
      ].filter(Boolean);
      if (wrong.length) refused.push(`menu ${id}: ${wrong[0]}`);
    }
    return refused;
  },
};
browser.menus.onClicked.addListener((info, tab) => {
  tell("send", {
    to: String(info.menuItemId).replace(/^(link|page) /, ""),
    url: info.linkUrl ?? info.srcUrl ?? info.pageUrl ?? tab.url,
    title: info.linkUrl ? info.linkText ?? "" : info.srcUrl ? "" : tab.title ?? "",
    text: info.selectionText ?? "",
  });
});

// All that is going on, for a host that has just connected.
async function tellDesk() {
  for (const tab of await browser.tabs.query({})) if (inUse(tab.sharingState)) sharing.set(tab.id, { ...tab.sharingState, title: tab.title ?? "" });
  tellSharing();
  tellDownloads();
}
