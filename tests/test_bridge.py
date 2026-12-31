#!/usr/bin/python3
"""Unit and integration tests for firefox_bridge.py and fxctl."""

from __future__ import annotations

import json
import os
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any

HOST_DIR = Path(__file__).resolve().parent.parent / "host"
sys.path.insert(0, str(HOST_DIR))

import firefox_bridge  # noqa: E402
import windows  # noqa: E402
from settings import Settings  # noqa: E402


def _pack(obj: dict[str, Any]) -> bytes:
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return struct.pack("=I", len(raw)) + raw


def _read_frame(stream: Any) -> dict[str, Any] | None:
    hdr = stream.read(4)
    if not hdr or len(hdr) < 4:
        return None
    (n,) = struct.unpack("=I", hdr)
    data = b""
    while len(data) < n:
        chunk = stream.read(n - len(data))
        if not chunk:
            return None
        data += chunk
    return json.loads(data.decode("utf-8"))


class _PipeEnd:
    """Thread-safe pipe pair wrapped as a binary stream."""

    def __init__(self) -> None:
        self.r_fd, self.w_fd = os.pipe()
        self.r = os.fdopen(self.r_fd, "rb", buffering=0)
        self.w = os.fdopen(self.w_fd, "wb", buffering=0)

    def send(self, obj: dict[str, Any]) -> None:
        self.w.write(_pack(obj))
        self.w.flush()

    def recv(self) -> dict[str, Any] | None:
        return _read_frame(self.r)

    def close_write(self) -> None:
        try:
            self.w.close()
        except OSError:
            pass

    def close_all(self) -> None:
        for s in (self.r, self.w):
            try:
                s.close()
            except OSError:
                pass


def _connect_and_read_until(sock_path: Path, count: int, timeout: float = 3.0) -> tuple[socket.socket, list[dict[str, Any]]]:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    s.connect(str(sock_path))
    msgs: list[dict[str, Any]] = []
    buf = bytearray()
    while len(msgs) < count:
        chunk = s.recv(65536)
        if not chunk:
            break
        buf.extend(chunk)
        while len(msgs) < count:
            nl = buf.find(b"\n")
            if nl < 0:
                break
            line = bytes(buf[:nl])
            del buf[: nl + 1]
            if line.strip():
                msgs.append(json.loads(line.decode("utf-8")))
    return s, msgs


def _recv_one(s: socket.socket, buf: bytearray) -> dict[str, Any]:
    while True:
        nl = buf.find(b"\n")
        if nl >= 0:
            line = bytes(buf[:nl])
            del buf[: nl + 1]
            if line.strip():
                return json.loads(line.decode("utf-8"))
        chunk = s.recv(65536)
        if not chunk:
            raise ConnectionError("EOF")
        buf.extend(chunk)


class TestFirefoxBridge(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="fx_bridge_test_")
        self.root = Path(self._tmp.name)
        self.sock_dir = self.root / "firefox-bridge"
        self.to_bridge = _PipeEnd()
        self.from_bridge = _PipeEnd()

        # Fake reveal script recording argv
        self.reveal_log = self.root / "reveal.log"
        self.reveal_script = self.root / "reveal.sh"
        self.reveal_script.write_text(f'#!/bin/sh\necho "$1" >> "{self.reveal_log}"\n')
        os.chmod(self.reveal_script, 0o755)

        self.log = self.root / "log"
        self.config = self.root / "config" / "config.toml"
        self.config.parent.mkdir()
        self.config.write_text(f'''
[desktop]
windows = "niri"
reveal = \'"{self.reveal_script}" "$file"\'
[copies]
folder = "{self.root}/copies"
[on]
call_start = \'echo "start $title $camera" >> "{self.log}"\'
call_end = \'echo end >> "{self.log}"\'
download_end = \'echo "$file $state" >> "{self.log}"\'
[[menu]]
id = "note"
title = "Note"
run = \'echo "$url|$title|$text"\'
''')

        # Fake niri script recording calls and returning controllable windows JSON
        self.niri_log = self.root / "niri.log"
        self.niri_wins = self.root / "niri_wins.json"
        self.niri_wins.write_text("[]")
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        niri_bin = bin_dir / "niri"
        niri_bin.write_text(
            "#!/bin/sh\n"
            f'echo "$*" >> "{self.niri_log}"\n'
            'if [ "$1" = "msg" ] && [ "$2" = "-j" ] && [ "$3" = "windows" ]; then\n'
            f'  cat "{self.niri_wins}"\n'
            "fi\n"
            "exit 0\n"
        )
        os.chmod(niri_bin, 0o755)
        self._old_path = os.environ.get("PATH", "")
        os.environ["PATH"] = f"{bin_dir}:{self._old_path}"

        # Plant a stale dead socket to verify cleanup on startup
        self.sock_dir.mkdir(parents=True, exist_ok=True)
        self.stale_sock = self.sock_dir / "999999.sock"
        dummy = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        dummy.bind(str(self.stale_sock))
        dummy.close()

        self.bridge = firefox_bridge.FirefoxBridge(
            in_stream=self.to_bridge.r,
            out_stream=self.from_bridge.w,
            sock_dir=self.sock_dir,
            timeout=0.4,
            settings=Settings(self.config),
        )
        # Firefox is told the settings each time it says hello; most tests do not care.
        self.settings_sent: list[dict[str, Any]] = []
        self._raw_recv = self.from_bridge.recv
        self.from_bridge.recv = self._recv_request   # type: ignore[method-assign]
        self._thread = threading.Thread(target=self.bridge.start, daemon=True)
        self._thread.start()
        deadline = time.monotonic() + 3.0
        while not self.bridge.socket_path.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(self.bridge.socket_path.exists())

    def _recv_request(self) -> dict[str, Any] | None:
        while (msg := self._raw_recv()) and msg.get("type") == "settings":
            self.settings_sent.append(msg["data"])
        return msg

    def _until(self, check: Any, seconds: float = 4.0) -> None:
        end = time.monotonic() + seconds
        while not check() and time.monotonic() < end:
            time.sleep(0.02)
        self.assertTrue(check())

    def tearDown(self) -> None:
        self.to_bridge.close_write()
        self.bridge.stop()
        self._thread.join(timeout=2.0)
        self.to_bridge.close_all()
        self.from_bridge.close_all()
        os.environ["PATH"] = self._old_path
        self._tmp.cleanup()

    def test_permissions_stale_cleanup_and_hello(self) -> None:
        self.assertFalse(self.stale_sock.exists())
        self.assertEqual(stat.S_IMODE(self.sock_dir.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.bridge.socket_path.stat().st_mode), 0o600)

        s, msgs = _connect_and_read_until(self.bridge.socket_path, 1)
        try:
            self.assertEqual(msgs[0]["type"], "hello")
            self.assertEqual(msgs[0]["protocol"], 1)
            self.assertFalse(msgs[0]["ready"])

            self.to_bridge.send({"type": "hello", "info": {"profile": "test", "tabs": 3362}})
            buf = bytearray()
            msg2 = _recv_one(s, buf)
            self.assertTrue(msg2["ready"])
            self.assertEqual(msg2["info"]["tabs"], 3362)
        finally:
            s.close()

    def test_command_validation_allowlist(self) -> None:
        self.to_bridge.send({"type": "hello", "info": {}})
        s, _ = _connect_and_read_until(self.bridge.socket_path, 1)
        buf = bytearray()
        try:
            bad_cases = [
                {"id": 1, "cmd": "shell.exec", "args": {"cmd": "id"}},
                {"id": 2, "cmd": "tabs.open", "args": {"url": "javascript:alert(1)"}},
                {"id": 3, "cmd": "tabs.activate", "args": {"tabId": "not-an-int"}},
                {"id": 4, "cmd": "tabs.list", "args": {"extra": 1}},
                {"id": 5, "cmd": "look.set", "args": {"look": "neon"}},
                {"id": 6, "cmd": "window.mark", "args": {"windowId": 1, "mark": "x"}},
                {"id": 7, "cmd": "groups.solo", "args": {"on": "yes"}},
            ]
            for req in bad_cases:
                s.sendall((json.dumps(req) + "\n").encode("utf-8"))
                rep = _recv_one(s, buf)
                self.assertEqual(rep["id"], req["id"])
                self.assertFalse(rep["ok"], f"should reject {req}")
        finally:
            s.close()

    def test_event_broadcast_and_replay_plus_large_tabs_reply(self) -> None:
        self.to_bridge.send({"type": "hello", "info": {}})
        self.to_bridge.send({"type": "event", "name": "audible", "data": [{"tabId": 7}]})
        time.sleep(0.05)

        # Late-connecting client receives hello + replayed audible event
        s, msgs = _connect_and_read_until(self.bridge.socket_path, 2)
        buf = bytearray()
        try:
            self.assertEqual(msgs[0]["type"], "hello")
            self.assertEqual(msgs[1]["type"], "event")
            self.assertEqual(msgs[1]["name"], "audible")

            # Request ~1 MB tabs.list reply (3362 tabs)
            s.sendall((json.dumps({"id": "big", "cmd": "tabs.list", "args": {}}) + "\n").encode())
            fx_req = self.from_bridge.recv()
            self.assertIsNotNone(fx_req)
            self.assertEqual(fx_req["cmd"], "tabs.list")
            tabs = [{"id": i, "title": f"Tab {i} " + ("x" * 200)} for i in range(3362)]
            self.to_bridge.send({"type": "reply", "id": fx_req["id"], "ok": True, "result": tabs})

            rep = _recv_one(s, buf)
            self.assertTrue(rep["ok"])
            self.assertEqual(rep["id"], "big")
            self.assertEqual(len(rep["result"]), 3362)
        finally:
            s.close()

    def test_reveal_falls_back_to_the_file_manager(self) -> None:
        self.reveal_script.write_text("#!/bin/sh\nexit 1\n")
        asked = self.root / "gdbus.log"
        gdbus = self.root / "bin" / "gdbus"
        gdbus.write_text(f'#!/bin/sh\necho "$*" >> "{asked}"\n')
        os.chmod(gdbus, 0o755)
        self.assertTrue(self.bridge._reveal("/tmp/a b.pdf"))
        self.assertIn('ShowItems ["file:///tmp/a%20b.pdf"]', asked.read_text())

    def test_timeout_and_downloads_reveal_guard(self) -> None:
        self.to_bridge.send({"type": "hello", "info": {}})
        self.to_bridge.send({"type": "event", "name": "downloads", "data": [{"filename": "/tmp/ok.pdf"}]})
        time.sleep(0.05)

        s, _ = _connect_and_read_until(self.bridge.socket_path, 2)
        buf = bytearray()
        try:
            # Arbitrary path rejected
            s.sendall((json.dumps({"id": 10, "cmd": "downloads.reveal", "args": {"path": "/etc/passwd"}}) + "\n").encode())
            rep = _recv_one(s, buf)
            self.assertFalse(rep["ok"])

            # Path seen in downloads event succeeds via reveal.sh
            s.sendall((json.dumps({"id": 11, "cmd": "downloads.reveal", "args": {"path": "/tmp/ok.pdf"}}) + "\n").encode())
            rep = _recv_one(s, buf)
            self.assertTrue(rep["ok"])
            self.assertEqual(self.reveal_log.read_text().strip(), "/tmp/ok.pdf")

            # Unanswered extension request times out cleanly
            s.sendall((json.dumps({"id": 12, "cmd": "window.current", "args": {}}) + "\n").encode())
            _ = self.from_bridge.recv()
            rep = _recv_one(s, buf)
            self.assertFalse(rep["ok"])
            self.assertEqual(rep["error"], "timeout")
        finally:
            s.close()

    def test_send_runs_only_known_targets_and_is_not_replayed(self) -> None:
        self.to_bridge.send({"type": "hello", "info": {}})
        s, _ = _connect_and_read_until(self.bridge.socket_path, 1)
        for data in (
            {"to": "rm", "url": "https://e.test/"},
            {"to": "note", "url": "file:///etc/passwd"},
            {"to": "note", "url": "https://e.test/\n# x"},
            {"to": "note", "url": "https://e.test/", "title": "$(id)", "text": "x"},
        ):
            self.to_bridge.send({"type": "event", "name": "send", "data": data})
        buf = bytearray()
        while b'"sent"' not in buf or not buf.endswith(b"\n"):
            buf.extend(s.recv(65536))
        told = [json.loads(x) for x in buf.splitlines() if b'"sent"' in x]
        self.assertEqual([t["data"]["show"] for t in told], ["https://e.test/|$(id)|x"])
        s.close()
        self.assertNotIn("send", self.bridge._last_events)
        self.assertNotIn("sent", self.bridge._last_events)

    def test_daily_copy_once_a_day_and_never_empty(self) -> None:
        copies = self.root / "copies"
        answers = [{"groups": [], "loose": []}, {"groups": [{"title": "A", "color": "red", "tabs": []}], "loose": []}]

        def firefox() -> None:
            for result in answers:
                req = self.from_bridge.recv()
                self.to_bridge.send({"type": "reply", "id": req["id"], "ok": True, "result": result})

        threading.Thread(target=firefox, daemon=True).start()
        self.assertFalse(self.bridge.copy_groups())
        self.assertFalse(copies.exists())
        self.assertTrue(self.bridge.copy_groups())
        self.assertFalse(self.bridge.copy_groups())   # today's is there: Firefox is not asked again
        (path,) = copies.iterdir()
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(json.loads(path.read_text())["groups"][0]["title"], "A")

    def test_niri_focus_exact_and_mark_fallback(self) -> None:
        self.to_bridge.send({"type": "hello", "info": {}})
        time.sleep(0.05)
        s, _ = _connect_and_read_until(self.bridge.socket_path, 1)
        buf = bytearray()
        try:
            # 1) Exact match
            self.niri_wins.write_text(json.dumps([
                {"id": 42, "app_id": "firefox", "title": "Docs — Mozilla Firefox"}
            ]))
            s.sendall((json.dumps({"id": 1, "cmd": "tabs.activate", "args": {"tabId": 5}}) + "\n").encode())
            fx_req = self.from_bridge.recv()
            self.to_bridge.send({"type": "reply", "id": fx_req["id"], "ok": True, "result": {"windowId": 2, "title": "Docs"}})
            _ = _recv_one(s, buf)
            time.sleep(0.2)
            self.assertIn("focus-window --id 42", self.niri_log.read_text())

            # 2) Ambiguous match -> falls back to window.mark and clears mark in finally
            self.niri_log.write_text("")
            self.niri_wins.write_text(json.dumps([
                {"id": 10, "app_id": "firefox", "title": "Same — Mozilla Firefox"},
                {"id": 20, "app_id": "firefox", "title": "Same — Mozilla Firefox"},
            ]))
            s.sendall((json.dumps({"id": 2, "cmd": "tabs.activate", "args": {"tabId": 6}}) + "\n").encode())
            fx_req = self.from_bridge.recv()
            self.to_bridge.send({"type": "reply", "id": fx_req["id"], "ok": True, "result": {"windowId": 3, "title": "Same"}})
            _ = _recv_one(s, buf)

            mark_req = self.from_bridge.recv()
            self.assertEqual(mark_req["cmd"], "window.mark")
            mark_val = mark_req["args"]["mark"]
            self.assertTrue(mark_val)
            self.niri_wins.write_text(json.dumps([
                {"id": 10, "app_id": "firefox", "title": "Same — Mozilla Firefox"},
                {"id": 20, "app_id": "firefox", "title": f"{mark_val}Same — Mozilla Firefox"},
            ]))
            self.to_bridge.send({"type": "reply", "id": mark_req["id"], "ok": True, "result": {}})

            clear_req = self.from_bridge.recv()
            self.assertEqual(clear_req["cmd"], "window.mark")
            self.assertEqual(clear_req["args"]["mark"], "")
            self.to_bridge.send({"type": "reply", "id": clear_req["id"], "ok": True, "result": {}})
            time.sleep(0.1)
            self.assertIn("focus-window --id 20", self.niri_log.read_text())
        finally:
            s.close()

    def test_hooks_run_once_and_what_a_page_says_is_only_text(self) -> None:
        old, firefox_bridge.HANG_UP = firefox_bridge.HANG_UP, 0.3
        self.addCleanup(setattr, firefox_bridge, "HANG_UP", old)
        evil = f'x"; touch {self.root}/owned; $(touch {self.root}/owned) `touch {self.root}/owned`'
        call = [{"tabId": 1, "title": evil, "camera": True, "microphone": False, "screen": False}]
        said = lambda: self.log.read_text().splitlines() if self.log.exists() else []
        self.to_bridge.send({"type": "hello", "info": {}})
        for data in (call, [], call):   # reloading the page is the same call
            self.to_bridge.send({"type": "event", "name": "sharing", "data": data})
        self._until(lambda: len(said()) == 1)
        time.sleep(0.5)
        self.assertEqual(said(), [f"start {evil} 1"])
        self.to_bridge.send({"type": "event", "name": "sharing", "data": []})
        self._until(lambda: said()[-1] == "end")

        going = {"id": 3, "path": "/tmp/a b.pdf", "state": "in_progress"}
        old_one = {"id": 2, "path": "/tmp/old", "state": "complete"}
        for data in ([old_one, going], [old_one, {**going, "state": "complete"}], [old_one, {**going, "state": "complete"}]):
            self.to_bridge.send({"type": "event", "name": "downloads", "data": data})
        self._until(lambda: len(said()) == 3)
        time.sleep(0.2)
        self.assertEqual(said()[2:], ["/tmp/a b.pdf complete"])
        self.assertFalse((self.root / "owned").exists())

    def test_saved_settings_reach_firefox_and_keep_the_commands_here(self) -> None:
        self.to_bridge.send({"type": "hello", "info": {}})
        first = self._raw_recv()
        self.assertEqual([m["id"] for m in first["data"]["menu"]], ["note"])
        self.assertNotIn("run", json.dumps(first))
        self.config.write_text('[theme]\ncolors = { frame = "#102030", toolbar = "url(x)" }\n[[menu]]\ntitle = "Two"\nrun = "true"\nsites = ["https://a.test/*"]\n')
        second = self._raw_recv()["data"]
        self.assertEqual(second["colors"], {"frame": "#102030"})
        self.assertEqual(second["menu"], [{"id": "item-1", "title": {"en": "Two"}, "where": ["page", "link", "tab"], "sites": ["https://a.test/*"]}])
        self.assertEqual(self.bridge.status()["problems"], ["[theme] colors: not a colour: toolbar"])

    def test_without_a_shell_the_result_becomes_a_notification(self) -> None:
        told = self.root / "told"
        fake = self.root / "bin" / "notify-send"
        fake.write_text(f'#!/bin/sh\nprintf "%s|" "$@" >> "{told}"\n')
        os.chmod(fake, 0o755)
        self.to_bridge.send({"type": "hello", "info": {}})
        send = {"type": "event", "name": "send", "data": {"to": "note", "url": "https://e.test/", "title": "T", "text": ""}}
        self.to_bridge.send(send)
        self._until(told.exists)
        time.sleep(0.1)
        self.assertTrue(told.read_text().endswith("|--|T|https://e.test/|T||"), told.read_text())
        told.unlink()
        s, _ = _connect_and_read_until(self.bridge.socket_path, 1)
        s.sendall(b'{"id":1,"cmd":"bridge.shows","args":{"events":["sent"]}}\n')
        _recv_one(s, bytearray())
        self.to_bridge.send(send)
        self.assertEqual(_recv_one(s, bytearray())["name"], "sent")
        time.sleep(0.2)
        self.assertFalse(told.exists())
        s.close()

    def test_wait_of_the_group_list_is_kept_for_the_script(self) -> None:
        kept = self.config.with_name("window.json")
        self.to_bridge.send({"type": "hello", "info": {}})
        for wait in (1500, None, "x", -1, True):
            self.to_bridge.send({"type": "event", "name": "window", "data": {"groupList": wait}})
        self._until(kept.exists)
        time.sleep(0.1)
        self.assertEqual(json.loads(kept.read_text()), {"groupList": None})

    def test_fxctl_cli_and_no_bridge_error(self) -> None:
        fxctl = HOST_DIR / "fxctl"
        env_empty = dict(os.environ, XDG_RUNTIME_DIR=str(self.root / "empty_rt"))
        proc_empty = subprocess.run([sys.executable, str(fxctl), "tabs.list"], env=env_empty, capture_output=True, text=True)
        self.assertNotEqual(proc_empty.returncode, 0)

        self.to_bridge.send({"type": "hello", "info": {}})
        time.sleep(0.05)

        def _answer_once() -> None:
            req = self.from_bridge.recv()
            if req:
                self.to_bridge.send({"type": "reply", "id": req["id"], "ok": True, "result": {"count": 1}})

        t = threading.Thread(target=_answer_once, daemon=True)
        t.start()
        env_live = dict(os.environ, XDG_RUNTIME_DIR=str(self.root))
        proc = subprocess.run(
            [sys.executable, str(fxctl), "--json", "tabs.list"],
            env=env_live, capture_output=True, text=True, timeout=5,
        )
        t.join(timeout=2.0)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertTrue(data["ok"])
        self.assertEqual(data["result"]["count"], 1)


class TestSettings(unittest.TestCase):
    def read(self, text: str) -> Settings:
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "config.toml"
            path.write_text(text)
            return Settings(path)

    def test_defaults_are_right_and_a_broken_file_leaves_them(self) -> None:
        plain = Settings(Path("/nonexistent/config.toml"))
        self.assertEqual(plain.errors, [])
        self.assertEqual([m["id"] for m in plain.menu], ["note", "qr", "clone"])
        broken = self.read("[desktop\n")
        self.assertEqual(len(broken.errors), 1)
        self.assertEqual(broken.menu, plain.menu)

    def test_each_mistake_is_named_and_the_rest_counts(self) -> None:
        s = self.read('''
[desktop]
window = "sway"
picker = 3
[colours]
[[menu]]
title = "No command"
[[menu]]
title = "Good"
run = "true"
where = ["page"]
[[menu]]
title = "Where?"
run = "true"
where = ["everywhere"]
''')
        self.assertEqual([m["title"]["en"] for m in s.menu], ["Good"])
        self.assertEqual(s.picker, "auto")
        text = "\n".join(s.errors)
        for part in ("[colours]", "no window", "picker: expected a text", "menu 1: needs run", "menu 3: where is"):
            self.assertIn(part, text)


class TestWindows(unittest.TestCase):
    def test_titles(self) -> None:
        for window, tab, same in (
            ("Docs", "Docs", True), ("Docs — Mozilla Firefox", "Docs", True), ("Docs — LibreWolf", "Docs", True),
            ("Docs — Mozilla Firefox Private Browsing", "Docs", True), ("Docs — Part 2 — Mozilla Firefox", "Docs", False),
            ("Mozilla Firefox", "", False),
        ):
            self.assertEqual(windows.same_title(window, tab), same, (window, tab))

    def test_trees_of_sway_and_i3(self) -> None:
        tree = {"nodes": [{"nodes": [{"id": 4, "app_id": "firefox", "name": "A"}, {"id": 5, "app_id": "foot", "name": "B"}],
                           "floating_nodes": [{"id": 6, "window_properties": {"class": "firefox"}, "name": "C", "nodes": []}]}]}
        with tempfile.TemporaryDirectory() as d:
            fake = Path(d) / "swaymsg"
            fake.write_text(f"#!/bin/sh\ncat <<'E'\n{json.dumps(tree)}\nE\n")
            os.chmod(fake, 0o755)
            path, os.environ["PATH"] = os.environ["PATH"], f"{d}:{os.environ['PATH']}"
            try:
                found = windows.DESKTOPS["sway"][1]()
            finally:
                os.environ["PATH"] = path
        self.assertEqual(sorted(w["id"] for w in found), [4, 6])


if __name__ == "__main__":
    unittest.main()
