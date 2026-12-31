#!/usr/bin/env bash
# DESCRIPTION: Install the script beside Firefox: drops on the group box, and the wait of the groups' lists
# USAGE: install.sh [--remove]     needs the password; FIREFOX_DIR=/some/folder if Firefox is elsewhere
#
# The files belong to root. No package owns them, so an update of Firefox leaves them there.
set -euo pipefail

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
app=${FIREFOX_DIR:-}
for dir in /usr/lib/firefox /usr/lib64/firefox /usr/lib/firefox-esr /opt/firefox /usr/lib/librewolf /opt/librewolf; do
	[ -n "$app" ] || { [ -f "$dir/application.ini" ] && app=$dir; }
done
[ -n "$app" ] && [ -f "$app/application.ini" ] || { echo "Firefox was not found; say where it is with FIREFOX_DIR=…" >&2; exit 1; }
cfg=$app/tab-groups.cfg
pref=$app/defaults/pref/tab-groups.js

if [ "${1:-}" = --remove ]; then
	sudo rm -f "$cfg" "$pref"
	echo "Removed. Restart Firefox."
	exit 0
fi
if other=$(grep -rl general.config.filename "$app/defaults/pref" | grep -vxF "$pref"); then
	echo "Firefox already has a local configuration, left alone: $other" >&2
	exit 1
fi
if cmp -s "$here/tab-groups.cfg" "$cfg" && cmp -s "$here/defaults.js" "$pref"; then
	echo "Already installed."
	exit 0
fi
sudo install -Dm 644 "$here/tab-groups.cfg" "$cfg"
sudo install -Dm 644 "$here/defaults.js" "$pref"
echo "Installed in $app. Restart Firefox."
