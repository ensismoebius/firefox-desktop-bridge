<img src="extension/icon.svg" width="96" align="right" alt="">

# Desktop Bridge for Firefox

Joins Firefox to your desktop: tab groups in a box that never scrolls away, a list to find any tab, calls and
downloads in your bar, and a menu that runs commands of yours.

![Firefox with the groups in a box above the tabs](pictures/groups.png)

It works with niri, Hyprland, Sway, i3 and X11 (and is prepared for KDE and GNOME), and with the bar and the
list program that you already have. It talks only to a program on this computer, sends nothing anywhere, and never sees private windows.
(The tabs in the pictures are invented. Most show it on the author's desktop, whose bar, launcher and theme are not
included; the Waybar one is what you get with the example.)

- [Setting it up](#setting-it-up)
- [Using it](#using-it)
- [Making it yours](#making-it-yours)
- [When something does not work](#when-something-does-not-work)
- [Going back](#going-back)
- [How it works](docs/how-it-works.md), to connect a program of yours
- Licence: [MIT](LICENSE)

## Setting it up

You need Linux, Firefox 142 or later and Python 3.11 or later. Firefox from Flatpak or Snap runs shut in, and
may not be able to start the program that the extension talks to.

1. **Download it to a folder where it will stay**, and run:

   ```bash
   git clone https://github.com/ensismoebius/firefox-desktop-bridge
   cd firefox-desktop-bridge
   ./install.sh --group-box
   ```

   It tells Firefox where the program is, puts `fxctl` in `~/.local/bin` and adds the group box to your
   profile. Leave `--group-box` out if you do not want the box. No password.

2. **Turn on vertical tabs**, which the box needs: Firefox's Settings → Browser layout → Vertical tabs.

3. **Optional: the script beside Firefox.**

   ```bash
   ./autoconfig/install.sh
   ```

   With it you can drop tabs on the names in the box, and choose how long a group's list waits. It asks for
   the password, because it puts two files in Firefox's own folder, and they run with the browser's powers.
   Without it, move tabs between groups with the right-click menu.

4. **Install the extension.** Open the `.xpi` of the
   [latest release](https://github.com/ensismoebius/firefox-desktop-bridge/releases/latest) with Firefox and accept.
   Mozilla signed it, but it is not in their store.

   To sign one yourself, create an account at [addons.mozilla.org](https://addons.mozilla.org), generate keys at
   [its API page](https://addons.mozilla.org/developers/addon/api/key/) and run `./sign.sh` (it needs Node.js): it asks for the keys
   once, in a window, waits for Mozilla (minutes, sometimes longer) and opens the signed file. Mozilla signs
   each version once, so raise `version` in `extension/manifest.json` after a change. Only the owner of the
   extension's id can sign it: from another account, change the id in `manifest.json` and in `install.sh`.

5. **Restart Firefox** and look at the options: `about:addons` → Desktop Bridge → Preferences. There you turn
   on **one group at a time**.

To check: `fxctl status` says what is connected, and what is wrong in your settings.

**Coming from Simple Tab Groups?** Your groups can be converted, with a rehearsal first and a way back. See
[Coming from Simple Tab Groups](docs/simple-tab-groups.md).

## Using it

### Groups

![The sidebar folded, open, and with a tab being dropped on a group](pictures/sidebar.png)

Folded, the sidebar shows the first letter of each group; open, the names. The group in use has its full
colour. In the third picture a tab is being dropped on "Home".

| To | Do |
|---|---|
| See what is in a group | Rest the pointer on its name for a second. The wait is yours to choose, or no list at all |
| Change group | Click its name. The others fold, and you land on the tab you last used there |
| Create a group | Right-click a tab → Add Tab to Group → New Group (without any group yet, Add Tab to New Group) |
| Open a tab in the group | Just open it: a new tab joins the group in use |
| Move a tab to another group | Drag it onto the name, or right-click the tab → Add Tab to Group |
| Reorder the groups | Drag a name onto another: it takes its place |
| Rename, recolour or close a group | Right-click its name |

The groups are Firefox's own, so they stay if you remove the extension. Once a day they are copied to
`~/Backups/firefox-groups`, one file for each day of the month. To bring back a whole copy, or one group of
it, beside what is open:

```bash
fxctl restore ~/Backups/firefox-groups/day-05.json "Recipes"
```

### Finding a tab

![The launcher listing the tabs that match "neural"](pictures/launcher.png)

`fxctl pick` opens a list of groups and tabs, from the last used, in fuzzel, rofi, wofi, tofi, bemenu or dmenu.
Give it a key: [examples/keys.md](examples/keys.md). Copies of the same page are one row.

The picture shows the author's launcher, which talks to the [socket](docs/how-it-works.md) by itself.

### Calls and downloads

![The bar with a download at 41% and the red camera of a call](pictures/bar.png)

- **Call** (camera): some tab is using the camera, the microphone or the screen. Click to go to it.
- **Download** (arrow): how much is done. Click to show the file in its folder.

To have them in yours, see [Your bar](#your-bar). To hold notifications back during a call, see
[When something happens](#when-something-happens).

### Send to the desktop

![The right-click menu, and the QR code of a page](pictures/send.png)

Right-click a page, a link, some selected text, an image or a tab. These come with it, and you can
[change them](#your-menu):

- **Today's notes** adds a line, with the selected text and the address, to today's file in `~/Notes`.
- **QR code** shows the address for a phone to read.
- **Clone in the terminal** clones the repository into `~/Repos`. Only on GitHub, GitLab, Codeberg and
  Bitbucket.

## Making it yours

What belongs to Firefox is in the extension's options:

![The options page](pictures/options.png)

What belongs to the desktop is in `~/.config/desktop-bridge/config.toml`. `fxctl config` creates and opens it,
and a change counts as soon as you save. Without the file everything has a default, all explained in
[host/defaults.toml](host/defaults.toml). More ideas are in [examples/config.toml](examples/config.toml).

### Your menu

Each `[[menu]]` is one entry of "Send to the desktop", and `run` is a line of shell:

```toml
[[menu]]
title = "&Watch in mpv"
where = ["page", "link", "tab"]          # also: selection, image
sites = ["*://*.youtube.com/*"]          # optional
run = 'exec mpv -- "$url"'               # also: $title, $text
show = "nothing"                         # or "text", "image": what to do with what it prints
```

Yours replace the ones that come with it; copy from `defaults.toml` those you want to keep. Always write
`"$url"`, `"$title"` and `"$text"` between double quotes: they come from the page.

### When something happens

```toml
[on]
call_start = 'makoctl mode -a do-not-disturb'
call_end = 'makoctl mode -r do-not-disturb'
download_end = 'notify-send "Downloaded" "$(basename "$file")"'
```

### Your bar

![Waybar with the group in use, a call and a download](pictures/waybar.png)

For **Waybar**, copy the modules in [examples/waybar.jsonc](examples/waybar.jsonc): the group in use, calls and
downloads. For any other bar, `fxctl watch` prints a line of JSON each time something changes, and
`fxctl go call`, `fxctl go download` and `fxctl pick` do what a click should. A program can also talk to the
[socket](docs/how-it-works.md) directly.

### Your desktop

It finds out by itself which one it is, to bring Firefox's window to the front:

| Desktop | Needs |
|---|---|
| niri, Hyprland, Sway, i3 | nothing |
| X11, any window manager | `xdotool` |
| KDE on Wayland | `kdotool` (not tried yet) |
| GNOME on Wayland | nothing, but GNOME decides: it may only say that the window is ready (not tried yet) |
| Another | a command of yours, in `windows` |

```toml
[desktop]
windows = 'my-focus-command "$title"'
picker = "rofi -dmenu -i"
reveal = 'thunar "$(dirname "$file")"'
```

### Your colours

```toml
[theme]
colors = { frame = "#2e3440", toolbar = "#3b4252", toolbar_text = "#eceff4" }
file = "~/.cache/matugen/firefox.json"     # or a file with them, read again when it changes
```

The names are [Firefox's](https://developer.mozilla.org/docs/Mozilla/Add-ons/WebExtensions/manifest.json/theme#colors).
The group box takes three more, on `:root` in `userChrome.css`: `--cp-box`, `--cp-chip` and `--cp-ink`.

### Your language

The extension speaks English and Portuguese. For another, copy `extension/_locales/en` to the folder of your
language and translate the `message` texts. The titles of your menu can have one text for each language:
`title = { en = "&Read later", pt-BR = "&Ler depois" }`.

## When something does not work

| What happens | What to look at |
|---|---|
| `fxctl` says Firefox is closed, but it is not | Is the extension on, in `about:addons`? Run `install.sh` again (also if you moved this folder) and restart Firefox |
| An entry is missing from the menu, or a setting has no effect | `fxctl status`, or the options page, says what is wrong in the file |
| The tab changes but the window does not come forward | `fxctl status`: is `windows` your desktop? If it says `none`, see [Your desktop](#your-desktop) |
| The groups are in the list, not in a box | Vertical tabs, at least one group, and a restart after `install.sh --group-box` |
| Opening a group does not fold the others | "One group at a time", in the options |
| The box fades while a tab is dragged, or the wait of the list does nothing | The script beside Firefox is missing or old: `autoconfig/install.sh`, then restart. Until then do not drop tabs on the first line of the box, where Firefox may pin them |
| Dragging broke after a Firefox update | Use the right-click menu, and `autoconfig/install.sh --remove` until it is fixed |
| Tabs disappear or change group by themselves | Another extension that hides tabs is on, such as Simple Tab Groups. Keep only one |

## Going back

- **The extension**: remove it in `about:addons`. The groups stay.
- **The program, `fxctl` and the box**: `install.sh --remove`.
- **The script**: `autoconfig/install.sh --remove`.

Restart Firefox afterwards. Your settings and copies stay in `~/.config/desktop-bridge` and
`~/Backups/firefox-groups`.
