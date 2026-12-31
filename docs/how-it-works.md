# How it works

```
fxctl, your bar ── unix socket ── host/firefox_bridge.py ── stdio ── the extension
```

Firefox starts the host program (native messaging) and stops it when it closes. Everything stays on this computer.

## The socket

`$XDG_RUNTIME_DIR/firefox-bridge/<pid>.sock`; the link `current` points at the Firefox that started last. Each
line is one JSON object:

| Who | Line |
|---|---|
| You ask | `{"id": 1, "cmd": "tabs.activate", "args": {"tabId": 7}}` |
| It answers | `{"type": "reply", "id": 1, "ok": true, "result": …}`, or `"ok": false` and `"error"` |
| It tells, by itself | `{"type": "event", "name": "groups", "data": …}` |

Events are `groups`, `sharing` (tabs in a call) and `downloads`, each repeated to whoever connects, and `sent`
(what a menu entry did). To see them: `fxctl watch`.

Commands are a closed list, `COMMANDS` in `host/firefox_bridge.py`, and `extension/background.js` checks it again;
a new one goes in both. Try them with `fxctl --json tabs.list`. Private windows never appear.

A program that sends `bridge.shows` with `{"events": ["sent"]}` takes over telling the user what a menu entry
did. Without one, the host sends a notification or opens the image.

## What a page can and cannot do

The extension sends which menu entry was used, never a command. The host runs your line with `sh -c`, and what came
from the page goes only in variables (`$url`, `$title`, `$text`), never inside the line. Only files that Firefox
itself reported as downloads can be shown in their folder.

## The group box and the script beside Firefox

The box is only CSS, for up to 40 groups; more stay in the list. Firefox looks for the place of a drop by height and
never finds a name in the box, and no extension reaches that. So `autoconfig/tab-groups.cfg` names what is
under the pointer just before Firefox handles the drop, and holds the hover that opens a group's list for as long as
you chose. It runs with Firefox's own powers in every profile and relies on its internals, so an update may
break it. Without it, everything but the dragging and that wait still works.

## Tests

```bash
python3 -m unittest discover -s tests
npx web-ext lint --source-dir extension
```

Bringing the window forward was tried in real sessions of niri, Sway, i3, X11 and Hyprland. KDE and GNOME were not.
