"use strict";

// One end of a cable: the shell asks through the host program, this answers. The list of
// commands is closed, nothing here runs code it is sent, and private windows never appear
// (the extension is not allowed in them).
const HOST = "desktop_bridge";
const PROTOCOL = 1;

// ── looks ────────────────────────────────────────────────────────────────────
// userChrome.css watches for one of these colours in a slot of the theme that draws nothing,
// and changes at once. The rest of the user's theme is left as it is.
const MARK = { classic: "rgb(1, 2, 3)", command: "rgb(1, 2, 4)" };
// Firefox's default theme has no colours to pass on, and a theme with none comes out white.
const PLAIN = { frame: "#1c1b22", tab_background_text: "#fbfbfe", toolbar: "#2b2a33", toolbar_text: "#fbfbfe" };

let look = null, coloured = false;

// The colours of the settings, over the user's theme. None gives the theme back.
async function setColours(colours) {
  const some = Object.keys(colours).length > 0;
  if (coloured) await browser.theme.reset();
  if (coloured && !some && look) await setLook(look);
  coloured = some;
  if (!some) return;
  const theme = await browser.theme.getCurrent();
  const own = Object.fromEntries(Object.entries(theme.colors ?? {}).filter(([, v]) => v !== null));
  await browser.theme.update({ colors: { ...(own.frame ? {} : PLAIN), ...own, ...colours, ...(look ? { tab_loading: MARK[look] } : {}) } });
}

async function setLook(wanted) {
  look = wanted;
  const theme = await browser.theme.getCurrent();
  if (theme.colors?.tab_loading === MARK[look]) return;
  const colors = Object.fromEntries(Object.entries(theme.colors ?? {}).filter(([, v]) => v !== null));
  const properties = Object.fromEntries(Object.entries(theme.properties ?? {}).filter(([, v]) => v !== null));
  await browser.theme.update({ ...(theme.images ? { images: theme.images } : {}), properties, colors: { ...(colors.frame ? {} : PLAIN), ...colors, tab_loading: MARK[look] } });
}

// ── tabs ─────────────────────────────────────────────────────────────────────
const where = async tabId => {
  const tab = await browser.tabs.get(tabId);
  return { tabId: tab.id, windowId: tab.windowId, title: tab.title ?? "" };
};

// Thousands of tabs, many of them copies: one entry per address, the most recent copy, visible
// ones first. `n` tells how many there are.
async function listTabs() {
  const seen = new Map();
  for (const t of await browser.tabs.query({})) {
    const old = seen.get(t.url);
    if (!old) seen.set(t.url, { t, n: 1 });
    else {
      old.n++;
      if (t.hidden !== old.t.hidden ? !t.hidden : t.lastAccessed > old.t.lastAccessed) old.t = t;
    }
  }
  return [...seen.values()]
    .sort((a, b) => b.t.lastAccessed - a.t.lastAccessed)
    .map(({ t, n }) => ({
      id: t.id, title: (t.title ?? "").slice(0, 200), url: t.url.slice(0, 400), group: t.groupId,
      hidden: t.hidden, active: t.active, audible: t.audible ?? false, n,
    }));
}

async function activate(tabId) {
  const tab = await browser.tabs.get(tabId);
  if (tab.hidden) await browser.tabs.show(tabId).catch(() => {});   // another extension may own it
  await Groups.go(tab);
  return where(tabId);
}

const COMMANDS = {
  "tabs.list": listTabs,
  "tabs.activate": ({ tabId }) => activate(tabId),
  "tabs.close": async ({ tabIds }) => { await browser.tabs.remove(tabIds); },
  "tabs.mute": async ({ tabId, muted }) => { await browser.tabs.update(tabId, { muted }); },
  "tabs.open": async ({ url, groupId }) => {
    const tab = await browser.tabs.create({ url });
    if (groupId !== undefined) await browser.tabs.group({ tabIds: tab.id, groupId });
    return where(tab.id);
  },
  "tabs.recent": async () => (await browser.sessions.getRecentlyClosed())
    .filter(s => s.tab)
    .map(s => ({ sessionId: s.tab.sessionId, title: s.tab.title ?? "", url: s.tab.url })),
  "tabs.restore": async ({ sessionId }) => where((await browser.sessions.restore(sessionId)).tab.id),
  "groups.list": () => Groups.list(),
  "groups.show": async ({ groupId }) => where(await Groups.show(groupId)),
  "groups.create": async ({ title, color }) => {
    const tab = await browser.tabs.create({ active: false });
    const groupId = await browser.tabs.group({ tabIds: tab.id });
    await browser.tabGroups.update(groupId, { title, ...(color ? { color } : {}) });
    return { groupId };
  },
  "groups.update": async ({ groupId, ...change }) => { await browser.tabGroups.update(groupId, change); },
  "groups.move": async ({ tabIds, groupId }) => { await browser.tabs.group({ tabIds, groupId }); },
  "groups.dump": () => Groups.dump(),
  "groups.load": group => Groups.load(group),
  "groups.solo": async ({ on }) => { await Groups.setSolo(on); },
  "look.set": async ({ look }) => { await setLook(look); },
  "window.current": async () => {
    const [tab] = await browser.tabs.query({ active: true, lastFocusedWindow: true });
    return tab ? where(tab.id) : null;
  },
  // For desktops that let nobody else bring a window to the front.
  "window.focus": async ({ windowId }) => { await browser.windows.update(windowId, { focused: true }); },
  // Two windows with the same title: the host asks for a mark, finds it and has it taken off.
  "window.mark": async ({ windowId, mark }) => { await browser.windows.update(windowId, { titlePreface: mark }); },
};

// ── what the user chose, in the options page and in the host's settings ─────────
const OPTIONS = { solo: false, calls: true, downloads: true, menu: true, groupList: true, groupListAfter: 1 };
const option = async name => (await browser.storage.local.get({ [name]: OPTIONS[name] }))[name];
browser.storage.onChanged.addListener(async (change, area) => {
  if (area !== "local") return;
  if (change.solo?.newValue && !change.solo.oldValue) await Groups.setSolo(true);
  if (change.calls) tellSharing();
  if (change.downloads) tellDownloads();
  if (change.menu) await Menu.build();
  if (change.groupList || change.groupListAfter) await tellWindow();
});

// The list of a folded group's tabs belongs to Firefox's window, out of an extension's reach: the host
// leaves this for the script beside Firefox (autoconfig/).
async function tellWindow() {
  tell("window", { groupList: await option("groupList") ? Math.round(1000 * await option("groupListAfter")) : null });
}

async function useSettings({ menu, colors }) {
  const refused = await Menu.build(menu);
  try { await setColours(colors); } catch (e) { refused.push(`[theme] ${e?.message ?? e}`); }
  tell("refused", refused);
}

// The options page asks the host through here.
const asked = new Map();
let nextAsk = 1;
browser.runtime.onMessage.addListener(({ ask }) => {
  if (!port) return Promise.resolve(null);
  const id = nextAsk++;
  return new Promise(done => {
    asked.set(id, done);
    setTimeout(() => { if (asked.delete(id)) done(null); }, 2000);
    port.postMessage({ type: "ask", id, what: ask });
  });
});

// ── the cable ────────────────────────────────────────────────────────────────
let port = null, wait = 1000, connectedAt = 0;
function tell(name, data) { port?.postMessage({ type: "event", name, data }); }

async function answer({ id, cmd, args }) {
  try {
    if (!Object.hasOwn(COMMANDS, cmd)) throw new Error(`unknown command: ${cmd}`);
    port?.postMessage({ type: "reply", id, ok: true, result: (await COMMANDS[cmd](args ?? {})) ?? null });
  } catch (e) {
    port?.postMessage({ type: "reply", id, ok: false, error: String(e?.message ?? e) });
  }
}

function retry(error) {
  console.warn("desktop bridge: no host", error?.message ?? "");
  wait = Date.now() - connectedAt > 60000 ? 1000 : Math.min(wait * 2, 60000);
  setTimeout(connect, wait);
}

function connect() {
  if (port) return;
  connectedAt = Date.now();
  try { port = browser.runtime.connectNative(HOST); } catch (e) { retry(e); return; }
  port.onMessage.addListener(m => {
    if (m.type === "request") answer(m);
    else if (m.type === "settings") useSettings(m.data);
    else if (m.type === "answer") { asked.get(m.id)?.(m.result); asked.delete(m.id); }
  });
  port.onDisconnect.addListener(p => { port = null; retry(p.error); });
  port.postMessage({ type: "hello", protocol: PROTOCOL, info: { version: browser.runtime.getManifest().version } });
  tellGroups();
  tellDesk();
  tellWindow();
}

let telling = null;
function tellGroups() {
  clearTimeout(telling);
  telling = setTimeout(async () => tell("groups", await Groups.list()), 300);
}
for (const on of ["onCreated", "onUpdated", "onRemoved", "onMoved"]) browser.tabGroups[on].addListener(tellGroups);

// A crash of the last window's mark must not outlive it.
browser.windows.getAll().then(ws => ws.forEach(w => browser.windows.update(w.id, { titlePreface: "" })));
// Firefox runs this page only when something it listens to happens; opening the browser is one.
browser.runtime.onStartup.addListener(connect);
browser.runtime.onInstalled.addListener(connect);
connect();
