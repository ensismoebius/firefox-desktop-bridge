#!/usr/bin/python3
"""Unit tests for migrate_stg.py using invented synthetic data only."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

BRIDGE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BRIDGE_DIR))

import migrate_stg  # noqa: E402


def _make_tab(url: str, *, stg_gid: str | None = None, hidden: bool = False, pinned: bool = False) -> dict:
    tab: dict = {"entries": [{"url": url, "title": f"Title for {url}"}], "index": 1}
    ext: dict = {}
    if stg_gid is not None:
        ext[migrate_stg.STG_GROUP_KEY] = stg_gid
    if hidden:
        tab["hidden"] = True
        ext["hiddenBy"] = "simple-tab-groups@drive4ik"
    if pinned:
        tab["pinned"] = True
    if ext:
        tab["extData"] = ext
    return tab


class TestMigrateStg(unittest.TestCase):
    def test_mozlz4_roundtrip_literals(self) -> None:
        for payload in (b"", b"abc", b"x" * 1000, json.dumps({"a": [1, 2, 3] * 500}).encode()):
            blob = migrate_stg.mozlz4_compress_literals(payload)
            self.assertEqual(blob[:8], migrate_stg.MOZLZ4_MAGIC)
            self.assertEqual(migrate_stg.mozlz4_decompress(blob), payload)

    def test_color_mapping(self) -> None:
        self.assertEqual(migrate_stg.nearest_firefox_color("hsla(30, 100%, 50%, 1)"), "orange")
        self.assertEqual(migrate_stg.nearest_firefox_color("hsla(200, 100%, 50%, 1)"), "cyan")
        self.assertEqual(migrate_stg.nearest_firefox_color("hsla(120, 100%, 50%, 1)"), "green")
        self.assertEqual(migrate_stg.nearest_firefox_color("hsla(0, 0%, 50%, 1)"), "gray")
        self.assertEqual(migrate_stg.nearest_firefox_color("#ff0000"), "red")
        self.assertEqual(migrate_stg.nearest_firefox_color("purple"), "purple")

    def test_migrate_groups_order_selected_and_orphans(self) -> None:
        stg = {
            "groups": [
                {"id": 10, "title": "Work", "iconColor": "hsla(220, 100%, 50%, 1)"},
                {"id": 20, "title": "Docs", "iconColor": "hsla(30, 100%, 50%, 1)"},
            ]
        }
        session = {
            "windows": [{
                "selected": 4,  # points to "https://example.test/w2"
                "tabs": [
                    _make_tab("https://example.test/w1", stg_gid="10"),
                    _make_tab("https://example.test/orphan-dup", hidden=True),
                    _make_tab("https://example.test/pin", pinned=True),
                    _make_tab("https://example.test/w2", stg_gid="10"),
                    _make_tab("https://example.test/d1", stg_gid="20", hidden=True),
                    _make_tab("https://example.test/orphan-unique", hidden=True),
                    _make_tab("https://example.test/w1", stg_gid="10"),  # dup target URL for orphan
                ],
            }]
        }
        # Make orphan-dup share URL with a grouped tab
        session["windows"][0]["tabs"][1] = _make_tab("https://example.test/w1", hidden=True)

        # Default: keep all orphans in "Sem grupo"
        new_s, stats = migrate_stg.migrate_session(session, stg, drop_orphan_copies=False)
        win = new_s["windows"][0]
        self.assertEqual(stats["total_before"], 7)
        self.assertEqual(stats["total_after"], 7)
        self.assertEqual(stats["dropped_orphan_copies"], 0)
        self.assertEqual(len(win["groups"]), 3)

        # Pinned tab is first with no groupId
        self.assertTrue(win["tabs"][0].get("pinned"))
        self.assertNotIn("groupId", win["tabs"][0])

        # Selected still points to w2
        sel_tab = win["tabs"][win["selected"] - 1]
        self.assertEqual(migrate_stg._tab_url(sel_tab), "https://example.test/w2")

        # Active group (Work) expanded; Docs & Sem grupo collapsed
        by_name = {g["name"]: g for g in win["groups"]}
        self.assertFalse(by_name["Work"]["collapsed"])
        self.assertTrue(by_name["Docs"]["collapsed"])
        self.assertTrue(by_name["Sem grupo"]["collapsed"])

        # Grouped tabs have hidden and hiddenBy stripped
        for t in win["tabs"]:
            if "groupId" in t:
                self.assertNotIn("hidden", t)
                self.assertNotIn("hiddenBy", t.get("extData") or {})

        # With --drop-orphan-copies: only orphan whose URL is in a group is dropped
        new_s2, stats2 = migrate_stg.migrate_session(session, stg, drop_orphan_copies=True)
        self.assertEqual(stats2["dropped_orphan_copies"], 1)
        self.assertEqual(stats2["total_after"], 6)
        self.assertEqual(migrate_stg._all_urls(new_s2), migrate_stg._all_urls(session))

    def test_cli_apply_lock_and_restore(self) -> None:
        script = BRIDGE_DIR / "migrate_stg.py"
        with tempfile.TemporaryDirectory(prefix="mig_test_") as td:
            root = Path(td)
            session_file = root / "sessionstore.jsonlz4"
            stg_file = root / "stg.json"
            stg_data = {"groups": [{"id": 1, "title": "Alpha", "iconColor": "hsla(120, 100%, 50%, 1)"}]}
            session_data = {
                "windows": [{
                    "selected": 1,
                    "tabs": [
                        _make_tab("https://example.test/a", stg_gid="1"),
                        _make_tab("https://example.test/b", stg_gid="1", hidden=True),
                    ],
                }]
            }
            orig_bytes = migrate_stg.mozlz4_compress_literals(json.dumps(session_data).encode())
            session_file.write_bytes(orig_bytes)
            stg_file.write_text(json.dumps(stg_data))

            # Dry run prints counts, never URLs or tab titles
            dry = subprocess.run(
                ["/usr/bin/python3", str(script), "--session", str(session_file), "--stg", str(stg_file)],
                capture_output=True, text=True, check=True,
            )
            self.assertIn("mode: dry-run", dry.stdout)
            self.assertNotIn("example.test", dry.stdout)
            self.assertEqual(session_file.read_bytes(), orig_bytes)

            # Active lock file causes --apply to refuse
            lock = root / "lock"
            lock.symlink_to(f"127.0.1.1:+{os.getpid()}")
            locked = subprocess.run(
                ["/usr/bin/python3", str(script), "--session", str(session_file), "--stg", str(stg_file), "--apply"],
                capture_output=True, text=True,
            )
            self.assertNotEqual(locked.returncode, 0)
            self.assertIn("refusing", locked.stderr)
            back = subprocess.run(
                ["/usr/bin/python3", str(script), "--session", str(session_file), "--restore", str(stg_file)],
                capture_output=True, text=True,
            )
            self.assertNotEqual(back.returncode, 0)
            self.assertEqual(session_file.read_bytes(), orig_bytes)
            lock.unlink()

            # Apply succeeds, creates backup, and verifies round-trip
            app = subprocess.run(
                ["/usr/bin/python3", str(script), "--session", str(session_file), "--stg", str(stg_file), "--apply"],
                capture_output=True, text=True, check=True,
            )
            self.assertIn("verified:", app.stdout)
            self.assertNotIn("example.test", app.stdout)
            backups = list(root.glob("sessionstore.jsonlz4.bak.*"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0].read_bytes(), orig_bytes)

            # A second conversion would throw the first one's groups away
            again = subprocess.run(
                ["/usr/bin/python3", str(script), "--session", str(session_file), "--stg", str(stg_file), "--apply"],
                capture_output=True, text=True,
            )
            self.assertNotEqual(again.returncode, 0)

            # Restore puts original bytes back exactly
            res = subprocess.run(
                ["/usr/bin/python3", str(script), "--session", str(session_file), "--restore", str(backups[0])],
                capture_output=True, text=True, check=True,
            )
            self.assertIn("restored", res.stdout)
            self.assertEqual(session_file.read_bytes(), orig_bytes)


if __name__ == "__main__":
    unittest.main()
