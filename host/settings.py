"""The bridge's settings: defaults.toml, with the user's config.toml over it. Stdlib only."""

from __future__ import annotations

import json
import os
import re
import tomllib
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
DEFAULTS = HERE / "defaults.toml"
WHERE = ("page", "link", "selection", "image", "tab")
SHOW = ("text", "image", "nothing")
_COLOR = re.compile(r"#[0-9a-fA-F]{3,8}|(?:rgb|hsl)a?\([0-9.,%/ deg]+\)|transparent")

TEMPLATE = """\
# Desktop Bridge. Only what is written here differs from the defaults, which are explained in
# {defaults}
# It takes effect when you save. "fxctl status" says if something here is wrong.

# [desktop]
# windows = "auto"

# [on]
# call_start = "makoctl mode -a do-not-disturb"
# call_end   = "makoctl mode -r do-not-disturb"

# [[menu]]
# title = "&Watch in mpv"
# where = ["page", "link", "tab"]
# run = 'mpv -- "$url"'
# show = "nothing"
"""


def user_file() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "desktop-bridge" / "config.toml"


def create(path: Path) -> None:
    """A first config.toml, all comments. Never touches one that exists."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with open(path, "x", encoding="utf-8") as f:
            f.write(TEMPLATE.format(defaults=DEFAULTS))
    except FileExistsError:
        pass


def _menu(items: Any, errors: list[str]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not isinstance(items, list):
        errors.append("menu: write each entry as [[menu]]")
        return out
    for n, raw in enumerate(items, 1):
        name = f"menu {n}"
        if not isinstance(raw, dict):
            errors.append(f"{name}: write each entry as [[menu]]")
            continue
        wrong = set(raw) - {"id", "title", "where", "sites", "run", "show"}
        if wrong:
            errors.append(f"{name}: unknown {', '.join(sorted(wrong))}")
        title, run = raw.get("title"), raw.get("run")
        titles = title if isinstance(title, dict) else {"en": title}
        if not titles or not all(isinstance(t, str) and t.strip() for t in titles.values()):
            errors.append(f"{name}: needs a title")
            continue
        if not isinstance(run, str) or not run.strip():
            errors.append(f"{name}: needs run, a command")
            continue
        where = raw.get("where", ["page", "link", "tab"])
        sites = raw.get("sites", [])
        show = raw.get("show", "text")
        if not isinstance(where, list) or not where or not all(w in WHERE for w in where):
            errors.append(f"{name}: where is a list of {', '.join(WHERE)}")
            continue
        if not isinstance(sites, list) or not all(isinstance(s, str) for s in sites):
            errors.append(f"{name}: sites is a list of addresses")
            continue
        if show not in SHOW:
            errors.append(f"{name}: show is one of {', '.join(SHOW)}")
            continue
        ident = str(raw.get("id") or f"item-{n}")
        if any(ident == m["id"] for m in out):
            errors.append(f"{name}: there is another with the id {ident}")
            continue
        out.append({"id": ident, "title": titles, "where": where, "sites": sites, "run": run, "show": show})
    return out


def _colors(found: Any, origin: str, errors: list[str]) -> dict[str, str]:
    if not isinstance(found, dict):
        errors.append(f"{origin}: not a table of colours")
        return {}
    bad = [k for k, v in found.items() if not (isinstance(v, str) and _COLOR.fullmatch(v.strip()))]
    if bad:
        errors.append(f"{origin}: not a colour: {', '.join(map(str, bad))}")
    return {k: v.strip() for k, v in found.items() if k not in bad}


class Settings:
    """Reads the files and notices when they change. What is wrong is listed in ``errors`` and left at its default."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path if path is not None else user_file()
        self.errors: list[str] = []
        self._stamp: Any = None
        self.reload()

    def _files(self) -> list[Path]:
        return [self.path] + ([self.theme_file] if getattr(self, "theme_file", None) else [])

    def _stamps(self) -> list[Any]:
        out: list[Any] = []
        for f in self._files():
            try:
                st = f.stat()
                out.append((st.st_mtime_ns, st.st_size))
            except OSError:
                out.append(None)
        return out

    def changed(self) -> bool:
        """Read again if a file changed since the last time."""
        if self._stamps() == self._stamp:
            return False
        self.reload()
        return True

    def reload(self) -> None:
        errors: list[str] = []
        base = tomllib.loads(DEFAULTS.read_text(encoding="utf-8"))
        mine: dict[str, Any] = {}
        try:
            mine = tomllib.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            pass
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
            errors.append(f"{self.path.name}: {e}")
        for key in set(mine) - set(base):
            errors.append(f"unknown section [{key}]")

        flat: dict[str, dict[str, Any]] = {}
        for section in ("desktop", "copies", "on", "theme"):
            values = dict(base[section])
            given = mine.get(section, {})
            if not isinstance(given, dict):
                errors.append(f"[{section}] is a section")
                given = {}
            for k, v in given.items():
                if k not in values:
                    errors.append(f"[{section}] has no {k}")
                elif type(v) is not type(values[k]):
                    errors.append(f"[{section}] {k}: expected {'true or false' if isinstance(values[k], bool) else 'a table' if isinstance(values[k], dict) else 'a text'}")
                else:
                    values[k] = v
            flat[section] = values

        self.windows: str = flat["desktop"]["windows"].strip() or "auto"
        self.reveal: str = flat["desktop"]["reveal"].strip()
        self.picker: str = flat["desktop"]["picker"].strip() or "auto"
        self.daily: bool = flat["copies"]["daily"]
        self.folder = Path(flat["copies"]["folder"]).expanduser()
        self.on: dict[str, str] = {k: v.strip() for k, v in flat["on"].items()}

        found = _menu(mine["menu"], errors) if "menu" in mine else []
        self.menu = found or _menu(base["menu"], errors)

        self.theme_file = Path(flat["theme"]["file"]).expanduser() if flat["theme"]["file"].strip() else None
        colors: dict[str, str] = {}
        if self.theme_file:
            try:
                colors = _colors(json.loads(self.theme_file.read_text(encoding="utf-8")), self.theme_file.name, errors)
            except (OSError, ValueError) as e:
                errors.append(f"theme file: {e}")
        self.colors = {**colors, **_colors(flat["theme"]["colors"], "[theme] colors", errors)}

        self.errors = errors
        self._stamp = self._stamps()

    def for_firefox(self) -> dict[str, Any]:
        """What the extension needs. The commands stay here."""
        return {
            "menu": [{k: m[k] for k in ("id", "title", "where", "sites")} for m in self.menu],
            "colors": self.colors,
        }
