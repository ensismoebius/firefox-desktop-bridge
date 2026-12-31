#!/usr/bin/env bash
# DESCRIPTION: The actions that the "Send to the desktop" menu brings (see defaults.toml)
# USAGE: send-to.sh note|qr|clone URL [TITLE] [TEXT]     prints what is shown afterwards
set -euo pipefail

to=$1 url=$2 title=${3:-} text=${4:-}
line() { tr '\n\r\t' '   ' <<<"$1" | sed 's/  */ /g; s/^ //; s/ $//'; }

case $to in
note)
	# The same list as the launcher's notes: one line each.
	file=$HOME/Notes/$(date +%F).md
	mkdir -p "$HOME/Notes"
	[ -f "$file" ] || printf '# %s\n\n' "$(date +%F)" >"$file"
	note=$(line "$text"); name=$(line "$title")
	printf -- '- **%s** %s%s%s\n' "$(date +%H:%M)" "${note:+“$note” — }" "${name:+$name — }" "$url" >>"$file"
	echo "${note:-${name:-$url}}"
	;;
qr)
	command -v qrencode >/dev/null || { echo "qrencode is not installed"; exit 1; }
	image=${XDG_RUNTIME_DIR:?}/firefox-bridge/qr.svg
	qrencode -t SVG -o "$image" -- "$url"
	echo "$image"
	;;
clone)
	# host/owner/repository, whatever page of it was open.
	[[ $url =~ ^https://(github\.com|gitlab\.com|codeberg\.org|bitbucket\.org)/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+) ]] || exit 1
	repo=https://${BASH_REMATCH[1]}/${BASH_REMATCH[2]}/${BASH_REMATCH[3]%.git}.git
	mkdir -p "$HOME/Repos" && cd "$HOME/Repos"
	# The first terminal there is; it stays open to show how it went.
	# shellcheck disable=SC2016  # $1 is for the inner shell
	stay='git clone -- "$1"; printf "\n[Enter] "; read -r _'
	for terminal in kitty foot "alacritty -e" "wezterm start --" "ghostty -e" "konsole -e" "gnome-terminal --" \
		xdg-terminal-exec "xterm -e"; do
		read -ra words <<<"$terminal"
		command -v "${words[0]}" >/dev/null || continue
		setsid -f "${words[@]}" sh -c "$stay" sh "$repo" >/dev/null 2>&1
		exit 0
	done
	exit 1
	;;
*) exit 2 ;;
esac
