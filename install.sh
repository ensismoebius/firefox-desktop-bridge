#!/usr/bin/env bash
# DESCRIPTION: Prepare this computer for the Desktop Bridge extension (no root, works from any folder)
# USAGE: install.sh [--group-box] [--remove]
#
# Tells Firefox where the host program is and puts fxctl in ~/.local/bin. --group-box also keeps the names of
# the tab groups in a box at the top of the vertical tabs, in the profile in use. Keep this folder where it is.
set -euo pipefail

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
command=$HOME/.local/bin/fxctl
box=desktop-bridge-groups.css

want_box='' remove=''
for word in "$@"; do
	case $word in
	--group-box) want_box=1 ;;
	--remove) remove=1 ;;
	*) sed -n '2,3s/^# //p' "${BASH_SOURCE[0]}" >&2; exit 2 ;;
	esac
done

# Firefox looks in ~/.mozilla; LibreWolf in its own folder.
hosts=("$HOME/.mozilla/native-messaging-hosts")
[ -d "$HOME/.librewolf" ] && hosts+=("$HOME/.librewolf/native-messaging-hosts")

# The folder of the profile that Firefox opens by itself.
profile() {
	python3 - <<'PY'
import configparser, pathlib
for root in (".mozilla/firefox", ".config/mozilla/firefox", ".librewolf"):
    root = pathlib.Path.home() / root
    ini = configparser.ConfigParser(interpolation=None)
    if not ini.read(root / "profiles.ini"):
        continue
    parts = [ini[s] for s in ini.sections()]
    found = [p["Default"] for p in parts if p.name.startswith("Install") and "Default" in p]
    found += [p["Path"] for p in parts if p.name.startswith("Profile") and p.get("Default") == "1" and "Path" in p]
    for path in found:
        if (root / path).is_dir():
            print(root / path)
            raise SystemExit
PY
}

if [ -n "$remove" ]; then
	for dir in "${hosts[@]}"; do rm -f "$dir/desktop_bridge.json"; done
	[ "$(readlink "$command")" = "$here/host/fxctl" ] && rm -f "$command"
	p=$(profile)
	if [ -n "$p" ] && [ -f "$p/chrome/$box" ]; then
		rm -f "$p/chrome/$box"
		sed -i "/@import url(\"$box\");/d" "$p/chrome/userChrome.css"
	fi
	echo "Removed. The extension itself is removed in about:addons; your settings stay in ~/.config/desktop-bridge."
	exit 0
fi

python3 -c 'import tomllib' 2>/dev/null || { echo "Python 3.11 or later is needed." >&2; exit 1; }
if [ ! -d "$HOME/.mozilla" ] && { [ -d "$HOME/.var/app/org.mozilla.firefox" ] || [ -d "$HOME/snap/firefox" ]; }; then
	echo "Warning: Firefox from Flatpak or Snap runs shut in, and may not be able to start the host program." >&2
fi

for dir in "${hosts[@]}"; do
	mkdir -p "$dir"
	HERE=$here python3 - >"$dir/desktop_bridge.json" <<'PY'
import json, os
print(json.dumps({
    "name": "desktop_bridge",
    "description": "Tabs, groups and look of Firefox for the desktop",
    "path": os.environ["HERE"] + "/host/firefox_bridge.py",
    "type": "stdio",
    "allowed_extensions": ["desktop-bridge@dotfiles"],
}, indent=2))
PY
	echo "Host registered in $dir/desktop_bridge.json"
done

if [ ! -e "$command" ] || [ -L "$command" ]; then
	mkdir -p "${command%/*}"
	ln -sfn "$here/host/fxctl" "$command"
	echo "fxctl is in ${command%/*}"
fi

if [ -n "$want_box" ]; then
	p=$(profile)
	[ -n "$p" ] || { echo "No Firefox profile found: open Firefox once." >&2; exit 1; }
	mkdir -p "$p/chrome"
	css=$p/chrome/userChrome.css
	if grep -qs 'The box of the tab groups' "$css"; then
		echo "The look in $css has the box already."
	else
		cp "$here/group-box.css" "$p/chrome/$box"
		touch "$css"
		# An @import only counts at the start.
		grep -qF "@import url(\"$box\");" "$css" || { printf '@import url("%s");\n' "$box" | cat - "$css" >"$css.new"; mv "$css.new" "$css"; }
		echo "Group box in $p/chrome/$box"
	fi
	pref='user_pref("toolkit.legacyUserProfileCustomizations.stylesheets", true);'
	grep -qsF "$pref" "$p/user.js" "$p/prefs.js" || { echo "$pref" >>"$p/user.js"; echo "Firefox will read userChrome.css (a line in user.js)."; }
	echo "Restart Firefox, with vertical tabs on."
fi
