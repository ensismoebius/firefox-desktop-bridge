#!/usr/bin/env bash
# DESCRIPTION: Have Mozilla sign the bridge extension, so that Firefox keeps it, and offer it to Firefox
# USAGE: sign.sh          raise "version" in extension/manifest.json before signing again
#
# Unlisted: it does not show up in Mozilla's store. The keys come from the owner's account, at
# https://addons.mozilla.org/developers/addon/api/key/ ; they are asked for once, in a window, and
# stay in a private file outside this repository.
set -euo pipefail

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
keys=$HOME/.config/desktop-bridge/amo.env
out=$HOME/.local/share/desktop-bridge

if [ ! -s "$keys" ]; then
	answer=$(zenity --forms --title="Mozilla" --separator=$'\n' --width=420 \
		--text="addons.mozilla.org/developers/addon/api/key" \
		--add-entry="JWT issuer" --add-password="JWT secret")
	{ read -r issuer; read -r secret; } <<<"$answer"
	[ -n "$issuer" ] && [ -n "$secret" ] || { echo "no keys given" >&2; exit 1; }
	mkdir -p "${keys%/*}"
	(umask 077; printf 'WEB_EXT_API_KEY=%q\nWEB_EXT_API_SECRET=%q\n' "$issuer" "$secret" >"$keys")
fi
# In the environment, not in the command line, where any program could read them.
set -a; . "$keys"; set +a

mkdir -p "$out"
command npx --yes web-ext@10 lint --source-dir "$here/extension"
command npx --yes web-ext@10 sign --channel unlisted --source-dir "$here/extension" --artifacts-dir "$out"
xpi=$(ls -t "$out"/*.xpi | head -1)
echo "signed: $xpi"
firefox "$xpi"
