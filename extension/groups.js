"use strict";

// Firefox's own tab groups, one open at a time. Opening one folds the others: Firefox itself takes
// the tabs of a folded group out of the strip and of Ctrl+Tab, and brings them back with a click on
// the group's name. Nothing is hidden, so without the extension everything is still in reach.
const Groups = {
  here: new Map(),   // window → group of its last active tab

  async solo() { return (await browser.storage.local.get({ solo: false })).solo; },
  async setSolo(on) {
    await browser.storage.local.set({ solo: on });
    if (!on) return;
    for (const tab of await browser.tabs.query({ active: true })) await this.settle(tab.windowId, tab.groupId);
  },

  async list() {
    const [groups, tabs] = await Promise.all([browser.tabGroups.query({}), browser.tabs.query({})]);
    const count = new Map(), here = new Set();
    for (const t of tabs) {
      count.set(t.groupId, (count.get(t.groupId) ?? 0) + 1);
      if (t.active) here.add(t.groupId);
    }
    return groups.map(g => ({
      id: g.id, title: g.title ?? "", color: g.color, windowId: g.windowId,
      tabs: count.get(g.id) ?? 0, active: here.has(g.id),
    }));
  },

  // The tab in use belongs to this group: open it, fold the others. A tab outside groups folds nothing.
  async settle(windowId, groupId) {
    this.here.set(windowId, groupId);
    if (groupId === -1) return;
    let changed = false;
    for (const g of await browser.tabGroups.query({ windowId })) {
      if (this.here.get(windowId) !== groupId) return;   // changed again meanwhile: that one goes on
      const collapsed = g.id !== groupId;
      if (g.collapsed !== collapsed) { await browser.tabGroups.update(g.id, { collapsed }); changed = true; }
    }
    return changed;
  },

  async show(groupId) {
    const tabs = await browser.tabs.query({ groupId });
    const last = tabs.reduce((a, b) => (b.lastAccessed > a.lastAccessed ? b : a));
    if (!(await this.solo())) await browser.tabGroups.update(groupId, { collapsed: false });
    await this.go(last);
    return last.id;
  },

  // Fold and open first, go to the tab last: Firefox scrolls to a tab only when it is chosen, and
  // groups that fold after that would leave the strip somewhere else.
  async go({ id, windowId, groupId }) {
    if (groupId !== -1 && await this.solo() && await this.settle(windowId, groupId))
      await new Promise(done => setTimeout(done, 100));   // until it is drawn, it has nowhere to scroll to
    await browser.tabs.update(id, { active: true });
    tellGroups();
  },

  // One group with its tabs, asleep until used. Returns the addresses Firefox does not let us open.
  async load({ title, color, tabs }) {
    const ids = [], refused = [];
    for (const t of tabs) {
      try { ids.push((await browser.tabs.create({ url: t.url, title: t.title, active: false, discarded: true })).id); }
      catch { refused.push(t.url); }
    }
    if (ids.length) {
      const groupId = await browser.tabs.group({ tabIds: ids });
      await browser.tabGroups.update(groupId, { title, color, collapsed: true });
    }
    return { opened: ids.length, refused };
  },

  // What the daily copy keeps.
  async dump() {
    const [groups, tabs] = await Promise.all([browser.tabGroups.query({}), browser.tabs.query({})]);
    const brief = t => ({ title: t.title ?? "", url: t.url });
    return {
      groups: groups.map(g => ({ title: g.title ?? "", color: g.color, tabs: tabs.filter(t => t.groupId === g.id).map(brief) })),
      loose: tabs.filter(t => t.groupId === -1).map(brief),
    };
  },
};

// A tab reached some other way (address bar, a link from outside) opens its group.
const born = new Set();
browser.tabs.onActivated.addListener(async ({ tabId, windowId }) => {
  if (born.has(tabId)) return;
  const { groupId } = await browser.tabs.get(tabId);
  if (Groups.here.get(windowId) === groupId) return;
  Groups.here.set(windowId, groupId);
  tellGroups();
  if (await Groups.solo()) await Groups.settle(windowId, groupId);
});
browser.tabs.query({ active: true }).then(tabs => tabs.forEach(t => Groups.here.set(t.windowId, t.groupId)));

// A new tab in use joins the group in use. Tabs that Firefox restores are not in use, and stay as they were.
browser.tabs.onCreated.addListener(async ({ id, windowId, active, pinned }) => {
  if (!active || pinned) return;
  born.add(id);
  try {
    const groupId = Groups.here.get(windowId) ?? -1;
    if (groupId === -1 || !(await Groups.solo())) return;
    if ((await browser.tabs.get(id)).groupId === -1) await browser.tabs.group({ tabIds: id, groupId });
  } finally { born.delete(id); }
});

// Opened by a click on its name: go to the tab last used there.
browser.tabGroups.onUpdated.addListener(async ({ id, collapsed, windowId }) => {
  if (collapsed || Groups.here.get(windowId) === id || !(await Groups.solo())) return;
  const [tab] = await browser.tabs.query({ active: true, windowId });
  if (tab?.groupId !== id) await Groups.show(id);
  else await Groups.settle(windowId, id);   // the tab in use was moved into it while it was folded
});
