"""Finding Firefox's windows and bringing one to the front, in each kind of desktop. Stdlib only."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from collections.abc import Callable
from typing import Any

BROWSERS = ("firefox", "librewolf", "waterfox", "floorp", "zen", "navigator")
# "Title — Mozilla Firefox", "Title — Firefox Nightly", "Title — LibreWolf"
_SUFFIX = re.compile(r" [—-] (?:Mozilla )?(?:Firefox|LibreWolf|Waterfox|Floorp|Zen)[^—]*$", re.IGNORECASE)

Window = dict[str, Any]   # {"id": …, "title": …}


def _run(*argv: str) -> str:
    try:
        p = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=1.5, check=False)
        return p.stdout if p.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _json(*argv: str) -> Any:
    try:
        return json.loads(_run(*argv) or "null")
    except json.JSONDecodeError:
        return None


def is_browser(app: Any) -> bool:
    name = str(app or "").lower()
    return any(b in name for b in BROWSERS)


def same_title(window: str, tab: str) -> bool:
    return bool(tab) and (window == tab or _SUFFIX.sub("", window) == tab)


def _niri() -> list[Window]:
    return [{"id": w.get("id"), "title": w.get("title")} for w in _json("niri", "msg", "-j", "windows") or []
            if is_browser(w.get("app_id"))]


def _hyprland() -> list[Window]:
    return [{"id": w.get("address"), "title": w.get("title")} for w in _json("hyprctl", "-j", "clients") or []
            if is_browser(w.get("class"))]


def _hyprland_go(address: Any) -> str:
    # Newer Hyprlands take commands in Lua, and refuse the old form.
    out = _run("hyprctl", "dispatch", f'hl.dsp.focus({{ window = "address:{address}" }})')
    return out if out.strip() == "ok" else _run("hyprctl", "dispatch", "focuswindow", f"address:{address}")


def _tree(program: str) -> list[Window]:
    found: list[Window] = []
    todo = [_json(program, "-t", "get_tree") or {}]
    while todo:
        node = todo.pop()
        todo += (node.get("nodes") or []) + (node.get("floating_nodes") or [])
        app = node.get("app_id") or (node.get("window_properties") or {}).get("class")
        if is_browser(app):
            found.append({"id": node.get("id"), "title": node.get("name")})
    return found


def _xdotool(program: str) -> list[Window]:
    ids = {i for b in BROWSERS[:5] for i in _run(program, "search", "--class", b).split()}
    return [{"id": i, "title": t} for i in sorted(ids) if (t := _run(program, "getwindowname", i).strip())]


# name → (is it this desktop?, its windows, go to one)
DESKTOPS: dict[str, tuple[Callable[[], Any], Callable[[], list[Window]], Callable[[Any], str]]] = {
    "niri": (lambda: os.environ.get("NIRI_SOCKET"), _niri,
             lambda i: _run("niri", "msg", "action", "focus-window", "--id", str(i))),
    "hyprland": (lambda: os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"), _hyprland, _hyprland_go),
    "sway": (lambda: os.environ.get("SWAYSOCK"), lambda: _tree("swaymsg"),
             lambda i: _run("swaymsg", f"[con_id={i}] focus")),
    "i3": (lambda: os.environ.get("I3SOCK") or "i3" in _names(), lambda: _tree("i3-msg"),
           lambda i: _run("i3-msg", f"[con_id={i}] focus")),
    "kde": (lambda: "kde" in _names() and shutil.which("kdotool"), lambda: _xdotool("kdotool"),
            lambda i: _run("kdotool", "windowactivate", str(i))),
    "x11": (lambda: os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY") and shutil.which("xdotool"),
            lambda: _xdotool("xdotool"), lambda i: _run("xdotool", "windowactivate", str(i))),
}


def _names() -> list[str]:
    return os.environ.get("XDG_CURRENT_DESKTOP", "").lower().split(":")


def resolve(wanted: str) -> str:
    """"auto" becomes the name of this desktop, or "none"; a command stays as it is."""
    if wanted != "auto":
        return wanted
    return next((name for name, (here, _, _) in DESKTOPS.items() if here()), "none")
