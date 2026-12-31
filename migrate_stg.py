#!/usr/bin/python3
"""Convert Simple Tab Groups (STG) session data into Firefox native tab groups.

Stdlib only. Default mode is a read-only dry-run that prints counts only
(never tab titles or URLs).

Usage:
  migrate_stg.py --session <sessionstore.jsonlz4> --stg <backup.json>
                 [--drop-orphan-copies] [--apply [--profile <dir>]]
  migrate_stg.py --restore <backup.jsonlz4> --session <sessionstore.jsonlz4>
"""

from __future__ import annotations

import argparse
import colorsys
import copy
import json
import os
import re
import struct
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

MOZLZ4_MAGIC = b"mozLz40\x00"
STG_GROUP_KEY = "extension:simple-tab-groups@drive4ik:groupId"
ORPHAN_GROUP_NAME = "Sem grupo"

# Native Firefox tab group colors (TabGroupState.sys.mjs) with approximate hues (0..360)
NATIVE_COLORS: tuple[tuple[str, float], ...] = (
    ("red", 0.0),
    ("orange", 30.0),
    ("yellow", 55.0),
    ("green", 130.0),
    ("cyan", 185.0),
    ("blue", 220.0),
    ("purple", 275.0),
    ("pink", 330.0),
)
VALID_NATIVE_COLORS = frozenset(name for name, _ in NATIVE_COLORS) | {"gray"}

_HSLA_RE = re.compile(
    r"hsla?\(\s*([0-9.]+)\s*,\s*([0-9.]+)%\s*,\s*([0-9.]+)%(?:\s*,\s*[0-9.]+)?\s*\)",
    re.IGNORECASE,
)
_HEX_RE = re.compile(r"^#([0-9a-f]{3}|[0-9a-f]{6})$", re.IGNORECASE)


def mozlz4_decompress(data: bytes) -> bytes:
    """Decompress a Firefox ``mozLz40\\0`` blob into raw bytes."""
    if len(data) < 12 or data[:8] != MOZLZ4_MAGIC:
        raise ValueError("not a mozLz40 file")
    (expected_len,) = struct.unpack("<I", data[8:12])
    src = data[12:]
    src_len = len(src)
    out = bytearray()
    i = 0
    while i < src_len:
        token = src[i]
        i += 1
        lit_len = token >> 4
        if lit_len == 15:
            while True:
                if i >= src_len:
                    raise ValueError("truncated mozLz4 literal length")
                b = src[i]
                i += 1
                lit_len += b
                if b != 255:
                    break
        if i + lit_len > src_len:
            raise ValueError("truncated mozLz4 literal data")
        out.extend(src[i : i + lit_len])
        i += lit_len
        if i >= src_len:
            break
        if i + 2 > src_len:
            raise ValueError("truncated mozLz4 match offset")
        offset = src[i] | (src[i + 1] << 8)
        i += 2
        if offset == 0 or offset > len(out):
            raise ValueError(f"invalid mozLz4 match offset: {offset}")
        match_len = (token & 0x0F) + 4
        if match_len == 19:
            while True:
                if i >= src_len:
                    raise ValueError("truncated mozLz4 match length")
                b = src[i]
                i += 1
                match_len += b
                if b != 255:
                    break
        start = len(out) - offset
        for j in range(match_len):
            out.append(out[start + j])
    if len(out) != expected_len:
        raise ValueError(f"mozLz4 length mismatch: got {len(out)}, expected {expected_len}")
    return bytes(out)


def mozlz4_compress_literals(data: bytes) -> bytes:
    """Encode ``data`` as a valid ``mozLz40\\0`` blob using literals only."""
    n = len(data)
    out = bytearray()
    out.extend(MOZLZ4_MAGIC)
    out.extend(struct.pack("<I", n))
    if n < 15:
        out.append(n << 4)
    else:
        out.append(0xF0)
        rem = n - 15
        while rem >= 255:
            out.append(255)
            rem -= 255
        out.append(rem)
    out.extend(data)
    return bytes(out)


def nearest_firefox_color(raw: str | None) -> str:
    """Map an STG color string (hsla/hsl/hex/name) to the closest native color."""
    if not raw:
        return "gray"
    s = raw.strip().lower()
    if s in VALID_NATIVE_COLORS:
        return s
    if s == "grey":
        return "gray"

    hue: float | None = None
    sat = 0.0
    m = _HSLA_RE.match(s)
    if m:
        hue = float(m.group(1)) % 360.0
        sat = float(m.group(2)) / 100.0
        light = float(m.group(3)) / 100.0
        if sat < 0.15 or light < 0.08 or light > 0.94:
            return "gray"
    else:
        hm = _HEX_RE.match(s)
        if hm:
            hx = hm.group(1)
            if len(hx) == 3:
                hx = "".join(ch * 2 for ch in hx)
            r = int(hx[0:2], 16) / 255.0
            g = int(hx[2:4], 16) / 255.0
            b = int(hx[4:6], 16) / 255.0
            h, l, sat = colorsys.rgb_to_hls(r, g, b)
            if sat < 0.15 or l < 0.08 or l > 0.94:
                return "gray"
            hue = (h * 360.0) % 360.0

    if hue is None:
        return "blue"
    best_name = "blue"
    best_dist = 361.0
    for name, target_h in NATIVE_COLORS:
        diff = abs(hue - target_h)
        dist = min(diff, 360.0 - diff)
        if dist < best_dist:
            best_dist = dist
            best_name = name
    return best_name


def _tab_url(tab: dict[str, Any]) -> str:
    entries = tab.get("entries") or []
    idx = int(tab.get("index") or len(entries))
    if 1 <= idx <= len(entries):
        return str(entries[idx - 1].get("url") or "")
    if entries:
        return str(entries[-1].get("url") or "")
    return ""


def _tab_stg_group_id(tab: dict[str, Any]) -> str | None:
    ext = tab.get("extData")
    if not isinstance(ext, dict):
        return None
    val = ext.get(STG_GROUP_KEY)
    if val is None or val == "":
        return None
    return str(val)


def _strip_hidden(tab: dict[str, Any]) -> None:
    tab.pop("hidden", None)
    ext = tab.get("extData")
    if isinstance(ext, dict):
        ext.pop("hiddenBy", None)


def _is_profile_locked(profile_dir: Path) -> bool:
    """Return True if a Firefox lock symlink/file looks active."""
    lock = profile_dir / "lock"
    if os.path.lexists(lock):
        if lock.is_symlink():
            try:
                target = os.readlink(lock)
                if ":+" in target:
                    pid_str = target.rsplit(":+", 1)[1]
                    pid = int(pid_str)
                    try:
                        os.kill(pid, 0)
                        return True
                    except ProcessLookupError:
                        return False
                    except PermissionError:
                        return True
            except (OSError, ValueError):
                return True
        return True
    return False


def migrate_session(
    session: dict[str, Any],
    stg_backup: dict[str, Any],
    *,
    drop_orphan_copies: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return ``(new_session, stats)`` with STG groups converted to native groups."""
    out = copy.deepcopy(session)
    stg_groups_raw = stg_backup.get("groups") or []
    stg_meta: dict[str, dict[str, Any]] = {}
    stg_order: list[str] = []
    for g in stg_groups_raw:
        if not isinstance(g, dict) or g.get("id") is None:
            continue
        gid = str(g["id"])
        stg_meta[gid] = {
            "name": str(g.get("title") or f"Group {gid}"),
            "color": nearest_firefox_color(g.get("iconColor")),
        }
        stg_order.append(gid)

    ts = int(time.time())
    seq = 0
    total_before = 0
    total_after = 0
    dropped_orphan_copies = 0
    group_counts: list[dict[str, Any]] = []
    window_summaries: list[dict[str, Any]] = []

    for win_idx, win in enumerate(out.get("windows") or []):
        tabs = win.get("tabs") or []
        total_before += len(tabs)
        if not tabs:
            continue

        # Firefox sessionstore `selected` is 1-based.
        sel_1 = int(win.get("selected") or 1)
        active_orig_idx = max(0, min(sel_1 - 1, len(tabs) - 1))
        active_tab_obj = tabs[active_orig_idx]

        pinned: list[dict[str, Any]] = []
        grouped_buckets: dict[str, list[dict[str, Any]]] = {gid: [] for gid in stg_order}
        ungrouped_visible: list[dict[str, Any]] = []
        orphan_hidden: list[dict[str, Any]] = []

        for tab in tabs:
            if tab.get("pinned"):
                tab.pop("groupId", None)
                pinned.append(tab)
                continue
            stg_gid = _tab_stg_group_id(tab)
            if stg_gid is not None and stg_gid in grouped_buckets:
                grouped_buckets[stg_gid].append(tab)
            elif tab.get("hidden"):
                orphan_hidden.append(tab)
            else:
                tab.pop("groupId", None)
                ungrouped_visible.append(tab)

        # URLs already present inside real STG groups (used when --drop-orphan-copies).
        grouped_urls: set[str] = set()
        for bucket in grouped_buckets.values():
            for t in bucket:
                u = _tab_url(t)
                if u:
                    grouped_urls.add(u)

        kept_orphans: list[dict[str, Any]] = []
        dropped_here = 0
        for t in orphan_hidden:
            if drop_orphan_copies and _tab_url(t) in grouped_urls:
                dropped_here += 1
                continue
            kept_orphans.append(t)
        dropped_orphan_copies += dropped_here

        native_groups: list[dict[str, Any]] = []
        new_tabs: list[dict[str, Any]] = []
        new_tabs.extend(pinned)

        # Create native groups for non-empty STG buckets.
        active_native_gid: str | None = None
        for stg_gid in stg_order:
            bucket = grouped_buckets[stg_gid]
            if not bucket:
                continue
            seq += 1
            native_gid = f"{ts}-{seq}"
            meta = stg_meta[stg_gid]
            has_active = any(t is active_tab_obj for t in bucket)
            if has_active:
                active_native_gid = native_gid
            for t in bucket:
                _strip_hidden(t)
                t["groupId"] = native_gid
                new_tabs.append(t)
            native_groups.append({
                "id": native_gid,
                "name": meta["name"],
                "color": meta["color"],
                "collapsed": not has_active,
                "saveOnWindowClose": True,
            })
            group_counts.append({
                "window": win_idx,
                "name": meta["name"],
                "color": meta["color"],
                "tabs": len(bucket),
                "collapsed": not has_active,
            })

        # Orphan hidden tabs go to "Sem grupo" by default so nothing is lost.
        if kept_orphans:
            seq += 1
            orphan_gid = f"{ts}-{seq}"
            has_active = any(t is active_tab_obj for t in kept_orphans)
            if has_active:
                active_native_gid = orphan_gid
            for t in kept_orphans:
                _strip_hidden(t)
                t["groupId"] = orphan_gid
                new_tabs.append(t)
            native_groups.append({
                "id": orphan_gid,
                "name": ORPHAN_GROUP_NAME,
                "color": "gray",
                "collapsed": not has_active,
                "saveOnWindowClose": True,
            })
            group_counts.append({
                "window": win_idx,
                "name": ORPHAN_GROUP_NAME,
                "color": "gray",
                "tabs": len(kept_orphans),
                "collapsed": not has_active,
            })

        new_tabs.extend(ungrouped_visible)

        # Keep `selected` pointing at the same active tab (1-based).
        new_selected = 1
        for idx, t in enumerate(new_tabs):
            if t is active_tab_obj:
                new_selected = idx + 1
                break

        win["tabs"] = new_tabs
        win["groups"] = native_groups
        win["selected"] = new_selected
        total_after += len(new_tabs)
        window_summaries.append({
            "window": win_idx,
            "pinned": len(pinned),
            "ungrouped_visible": len(ungrouped_visible),
            "orphan_kept": len(kept_orphans),
            "orphan_dropped": dropped_here,
            "groups": len(native_groups),
            "active_group": active_native_gid,
        })

    stats = {
        "windows": len(out.get("windows") or []),
        "total_before": total_before,
        "total_after": total_after,
        "dropped_orphan_copies": dropped_orphan_copies,
        "group_counts": group_counts,
        "window_summaries": window_summaries,
    }
    return out, stats


def _all_urls(session: dict[str, Any]) -> set[str]:
    urls: set[str] = set()
    for win in session.get("windows") or []:
        for tab in win.get("tabs") or []:
            u = _tab_url(tab)
            if u:
                urls.add(u)
    return urls


def _atomic_write_bytes(dest: Path, payload: bytes) -> None:
    fd, tmp_path = tempfile.mkstemp(dir=dest.parent, prefix=f".{dest.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, dest)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _print_stats(stats: dict[str, Any], *, mode: str) -> None:
    print(f"mode: {mode}")
    print(f"windows: {stats['windows']}")
    print(f"tabs_before: {stats['total_before']}")
    print(f"tabs_after: {stats['total_after']}")
    print(f"dropped_orphan_copies: {stats['dropped_orphan_copies']}")
    for ws in stats["window_summaries"]:
        print(
            f"window {ws['window']}: groups={ws['groups']} pinned={ws['pinned']} "
            f"ungrouped_visible={ws['ungrouped_visible']} orphan_kept={ws['orphan_kept']} "
            f"orphan_dropped={ws['orphan_dropped']}"
        )
    for gc in stats["group_counts"]:
        state = "collapsed" if gc["collapsed"] else "open"
        print(f"  group w{gc['window']} [{gc['color']}] ({state}): {gc['tabs']} tabs — {gc['name']}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Migrate STG groups to Firefox native tab groups.")
    parser.add_argument("--session", type=Path, required=True, help="Path to sessionstore.jsonlz4")
    parser.add_argument("--stg", type=Path, help="Path to STG backup JSON")
    parser.add_argument("--profile", type=Path, help="Profile dir for lock check (defaults to session parent)")
    parser.add_argument("--drop-orphan-copies", action="store_true", help="Drop hidden ungrouped tabs whose URL exists in a group")
    parser.add_argument("--apply", action="store_true", help="Write converted sessionstore.jsonlz4 (creates dated backup)")
    parser.add_argument("--restore", type=Path, help="Restore a previously saved backup .jsonlz4 into --session")
    args = parser.parse_args(argv)

    # Firefox writes the session when it closes: anything done before that would be lost.
    profile_dir = args.profile if args.profile is not None else args.session.parent
    if (args.apply or args.restore is not None) and _is_profile_locked(profile_dir):
        print(f"refusing: Firefox is using this profile ({profile_dir})", file=sys.stderr)
        return 1

    if args.restore is not None:
        if not args.restore.is_file():
            print(f"backup not found: {args.restore}", file=sys.stderr)
            return 1
        _atomic_write_bytes(args.session, args.restore.read_bytes())
        print(f"restored {args.restore} -> {args.session}")
        return 0

    if args.stg is None:
        print("--stg is required unless --restore is used", file=sys.stderr)
        return 2

    session_raw = mozlz4_decompress(args.session.read_bytes())
    session = json.loads(session_raw.decode("utf-8"))
    stg_backup = json.loads(args.stg.read_text(encoding="utf-8"))
    if any(w.get("groups") for w in session.get("windows") or []):
        print("refusing: this session already has groups of Firefox's own", file=sys.stderr)
        return 1

    new_session, stats = migrate_session(
        session, stg_backup, drop_orphan_copies=args.drop_orphan_copies
    )

    if not args.apply:
        _print_stats(stats, mode="dry-run")
        return 0

    backup_path = args.session.parent / f"{args.session.name}.bak.{time.strftime('%Y%m%d%H%M%S')}"
    backup_path.write_bytes(args.session.read_bytes())
    os.chmod(backup_path, 0o600)

    encoded = json.dumps(new_session, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    compressed = mozlz4_compress_literals(encoded)
    _atomic_write_bytes(args.session, compressed)

    # Re-read and verify invariants (same URL set; expected tab count).
    reread = json.loads(mozlz4_decompress(args.session.read_bytes()).decode("utf-8"))
    reread_tabs = sum(len(w.get("tabs") or []) for w in reread.get("windows") or [])
    if reread_tabs != stats["total_after"]:
        print(f"verification failed: tab count {reread_tabs} != {stats['total_after']}", file=sys.stderr)
        return 1
    if not args.drop_orphan_copies:
        if reread_tabs != stats["total_before"]:
            print(f"verification failed: tab count {reread_tabs} != {stats['total_before']}", file=sys.stderr)
            return 1
    if _all_urls(reread) != _all_urls(session):
        print("verification failed: URL set changed!", file=sys.stderr)
        return 1

    _print_stats(stats, mode="apply")
    print(f"backup: {backup_path}")
    print("verified: tab count and URL set intact")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
