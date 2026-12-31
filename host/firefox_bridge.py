#!/usr/bin/python3
"""Native messaging bridge between the Firefox MV3 extension and local clients.

Speaks Firefox's stdio protocol (4-byte native-endian uint32 length + UTF-8 JSON)
on stdin/stdout and serves newline-delimited JSON over a Unix domain socket at
``$XDG_RUNTIME_DIR/firefox-bridge/<pid>.sock`` (dir 0700, socket 0600).
Stdlib only.
"""

from __future__ import annotations

import json
import os
import queue
import secrets
import shutil
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import windows
from settings import Settings, create

PROTOCOL_VERSION = 1
MAX_CLIENT_LINE = 1 * 1024 * 1024   # 1 MiB from Unix socket clients
MAX_HOST_TO_FX = 1024 * 1024        # 1 MB Firefox native-messaging limit
EVENT_NAMES = frozenset({"tabs", "groups", "downloads", "sharing", "audible"})
FOCUS_COMMANDS = frozenset({"tabs.activate", "tabs.restore", "tabs.open", "groups.show"})
DEFAULT_TIMEOUT = 10.0

HERE = Path(__file__).resolve().parent
SLOW_COMMANDS = {"groups.dump": 60.0, "groups.load": 120.0}
COPY_CHECK = 1800.0
HANG_UP = 5.0         # changing a device or reloading the page stops the sharing for a moment
COMMAND_WAIT = 10.0   # how long a command of the menu may take and still have its result shown

# Single allowlist table: cmd -> {arg_name: (validator, required)}
def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)

def _is_bool(v: Any) -> bool:
    return isinstance(v, bool)

def _is_str(v: Any) -> bool:
    return isinstance(v, str)

def _is_int_list(v: Any) -> bool:
    return isinstance(v, list) and all(_is_int(x) for x in v)

def _is_http_url(v: Any) -> bool:
    if not isinstance(v, str) or not v.isprintable():
        return False
    parsed = urlparse(v)
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)

def _is_tab_list(v: Any) -> bool:
    return isinstance(v, list) and all(
        isinstance(t, dict) and _is_str(t.get("url")) and _is_str(t.get("title")) for t in v)

def _is_look(v: Any) -> bool:
    return v in ("classic", "command")

def _is_shown(v: Any) -> bool:
    return v == ["sent"]

COMMANDS: dict[str, dict[str, tuple[Any, bool]]] = {
    "tabs.list": {},
    "tabs.activate": {"tabId": (_is_int, True)},
    "tabs.close": {"tabIds": (_is_int_list, True)},
    "tabs.mute": {"tabId": (_is_int, True), "muted": (_is_bool, True)},
    "tabs.open": {"url": (_is_http_url, True), "groupId": (_is_int, False)},
    "tabs.recent": {},
    "tabs.restore": {"sessionId": (_is_str, True)},
    "groups.list": {},
    "groups.show": {"groupId": (_is_int, True)},
    "groups.create": {"title": (_is_str, True), "color": (_is_str, False)},
    "groups.update": {
        "groupId": (_is_int, True),
        "title": (_is_str, False),
        "color": (_is_str, False),
    },
    "groups.move": {"tabIds": (_is_int_list, True), "groupId": (_is_int, True)},
    "groups.dump": {},
    "groups.load": {"title": (_is_str, True), "color": (_is_str, True), "tabs": (_is_tab_list, True)},
    "groups.solo": {"on": (_is_bool, True)},
    "look.set": {"look": (_is_look, True)},
    "window.current": {},
    "downloads.reveal": {"path": (_is_str, True)},
    # answered here, not by Firefox
    "bridge.status": {},
    "bridge.shows": {"events": (_is_shown, True)},
}


def validate_command(cmd: Any, args: Any) -> str | None:
    """Return an error message if ``cmd``/``args`` is invalid, else ``None``."""
    if not isinstance(cmd, str) or cmd not in COMMANDS:
        return f"unknown command: {cmd!r}"
    if args is None:
        args = {}
    if not isinstance(args, dict):
        return "args must be an object"
    spec = COMMANDS[cmd]
    for key in args:
        if key not in spec:
            return f"unexpected argument for {cmd}: {key}"
    for key, (check, required) in spec.items():
        if key not in args:
            if required:
                return f"missing required argument for {cmd}: {key}"
            continue
        if not check(args[key]):
            return f"invalid value for {cmd}.{key}"
    return None


def socket_dir_from_env() -> Path:
    runtime = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    return Path(runtime) / "firefox-bridge"


def cleanup_stale_sockets(sock_dir: Path) -> None:
    """Remove leftover ``*.sock`` files whose owner no longer accepts connections."""
    if not sock_dir.is_dir():
        return
    for entry in sock_dir.iterdir():
        if entry.suffix != ".sock":
            continue
        probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        probe.settimeout(0.3)
        try:
            probe.connect(str(entry))
        except (ConnectionRefusedError, FileNotFoundError):
            try:
                entry.unlink()
            except OSError:
                pass
        except OSError:
            pass   # slow or odd, but maybe alive
        finally:
            try:
                probe.close()
            except OSError:
                pass


class _Client:
    """One connected Unix socket client with a bounded non-blocking send queue."""

    def __init__(self, conn: socket.socket) -> None:
        self.conn = conn
        self.send_q: queue.Queue[bytes | None] = queue.Queue(maxsize=128)
        self.closed = threading.Event()
        self.shows_sent = False   # this one tells the user what the menu did

    def enqueue(self, payload: bytes) -> bool:
        if self.closed.is_set():
            return False
        try:
            self.send_q.put_nowait(payload)
            return True
        except queue.Full:
            # Drop slow client so it never stalls other clients or Firefox.
            self.close()
            return False

    def close(self) -> None:
        if self.closed.is_set():
            return
        self.closed.set()
        try:
            self.send_q.put_nowait(None)
        except queue.Full:
            pass
        try:
            self.conn.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.conn.close()
        except OSError:
            pass


class FirefoxBridge:
    def __init__(
        self,
        in_stream: Any = None,
        out_stream: Any = None,
        sock_dir: Path | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        settings: Settings | None = None,
    ) -> None:
        self._in = in_stream if in_stream is not None else sys.stdin.buffer
        self._out = out_stream if out_stream is not None else sys.stdout.buffer
        self._sock_dir = sock_dir if sock_dir is not None else socket_dir_from_env()
        self._sock_path = self._sock_dir / f"{os.getpid()}.sock"
        self._timeout = timeout
        self.settings = settings if settings is not None else Settings()
        self._refused: list[str] = []   # what the extension could not use
        self._copying = threading.Lock()

        self._stop = threading.Event()
        self._out_lock = threading.Lock()
        self._state_lock = threading.Lock()

        self._server: socket.socket | None = None
        self._clients: set[_Client] = set()
        self._ready = False
        self._fx_info: dict[str, Any] = {}
        self._last_events: dict[str, dict[str, Any]] = {}
        self._known_downloads: set[str] = set()
        self._running_downloads: dict[Any, str] = {}   # id → path
        self._in_call = False
        self._hang_up: threading.Timer | None = None

        self._next_id = 1
        # host_id -> ("client", client, client_id, cmd, timer) | ("internal", event, box)
        self._pending: dict[int, tuple[Any, ...]] = {}

    @property
    def socket_path(self) -> Path:
        return self._sock_path

    def start(self) -> None:
        self._sock_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self._sock_dir, 0o700)
        cleanup_stale_sockets(self._sock_dir)
        if self._sock_path.exists() or self._sock_path.is_symlink():
            self._sock_path.unlink()

        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(str(self._sock_path))
        os.chmod(self._sock_path, 0o600)
        srv.listen(32)
        srv.settimeout(0.5)
        self._server = srv
        # A fixed name for the shell: the Firefox that started last.
        link = self._sock_dir / "current"
        tmp = self._sock_dir / f".{os.getpid()}"
        tmp.unlink(missing_ok=True)
        tmp.symlink_to(self._sock_path.name)
        tmp.replace(link)

        accept_t = threading.Thread(target=self._accept_loop, name="fx-accept", daemon=True)
        accept_t.start()

        try:
            self._read_fx_loop()
        finally:
            self.stop()
            accept_t.join(timeout=1.0)

    def stop(self) -> None:
        if self._stop.is_set():
            return
        self._stop.set()
        if self._hang_up:
            self._hang_up.cancel()
        if self._server is not None:
            try:
                self._server.close()
            except OSError:
                pass
            self._server = None
        with self._state_lock:
            clients = list(self._clients)
            self._clients.clear()
            pending = list(self._pending.values())
            self._pending.clear()
        for c in clients:
            c.close()
        for entry in pending:
            if entry[0] == "client":
                entry[4].cancel()
            elif entry[0] == "internal":
                entry[1].set()
        try:
            if self._sock_path.exists() or self._sock_path.is_symlink():
                self._sock_path.unlink()
            link = self._sock_dir / "current"
            if link.is_symlink() and os.readlink(link) == self._sock_path.name:
                link.unlink()
                others = sorted(self._sock_dir.glob("*.sock"), key=lambda p: p.stat().st_mtime)
                if others:
                    link.symlink_to(others[-1].name)
        except OSError:
            pass

    # ── Native messaging (Firefox stdio) ─────────────────────────────────────

    def _send_fx(self, msg: dict[str, Any]) -> bool:
        raw = json.dumps(msg, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(raw) > MAX_HOST_TO_FX:
            return False
        frame = struct.pack("=I", len(raw)) + raw
        with self._out_lock:
            try:
                self._out.write(frame)
                self._out.flush()
                return True
            except OSError:
                return False

    def _read_exact(self, n: int) -> bytes | None:
        buf = bytearray(n)
        view = memoryview(buf)
        got = 0
        while got < n:
            chunk = self._in.read(n - got)
            if not chunk:
                return None
            view[got : got + len(chunk)] = chunk
            got += len(chunk)
        return bytes(buf)

    def _read_fx_loop(self) -> None:
        while not self._stop.is_set():
            hdr = self._read_exact(4)
            if hdr is None:
                return
            (length,) = struct.unpack("=I", hdr)
            if length == 0 or length > 64 * 1024 * 1024:
                return
            payload = self._read_exact(length)
            if payload is None:
                return
            try:
                msg = json.loads(payload.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                continue
            if not isinstance(msg, dict):
                continue
            self._handle_fx_msg(msg)

    def _handle_fx_msg(self, msg: dict[str, Any]) -> None:
        mtype = msg.get("type")
        if mtype == "hello":
            info = msg.get("info") if isinstance(msg.get("info"), dict) else {}
            with self._state_lock:
                self._ready = True
                self._fx_info = info
                hello_bytes = self._encode_line({
                    "type": "hello",
                    "protocol": PROTOCOL_VERSION,
                    "pid": os.getpid(),
                    "ready": True,
                    "info": info,
                })
                clients = list(self._clients)
            for c in clients:
                c.enqueue(hello_bytes)
            self._tell_settings()
            threading.Thread(target=self._copy_loop, daemon=True).start()
            return

        if mtype == "event":
            name = msg.get("name")
            if name == "send":
                self._send_to(msg.get("data"))
                return
            if name == "refused":   # menu entries whose sites or colours Firefox did not take
                self._refused = [str(x)[:300] for x in msg.get("data") or []][:20]
                return
            if name == "window":
                self._keep_window(msg.get("data"))
                return
            if name not in EVENT_NAMES:
                return
            event_obj = {"type": "event", "name": name, "data": msg.get("data")}
            if name == "downloads":
                self._record_download_paths(msg.get("data"))
                self._watch_downloads(msg.get("data"))
            elif name == "sharing":
                self._watch_calls(msg.get("data"))
            encoded = self._encode_line(event_obj)
            with self._state_lock:
                self._last_events[name] = event_obj
                clients = list(self._clients)
            for c in clients:
                c.enqueue(encoded)
            return

        if mtype == "ask":   # the extension's options page
            if msg.get("what") == "configure":
                threading.Thread(target=self._open_settings, daemon=True).start()
            self._send_fx({"type": "answer", "id": msg.get("id"), "result": self.status()})
            return

        if mtype == "reply":
            host_id = msg.get("id")
            if not _is_int(host_id):
                return
            with self._state_lock:
                entry = self._pending.pop(host_id, None)
            if entry is None:
                return
            if entry[0] == "internal":
                entry[2]["msg"] = msg
                entry[1].set()
                return
            _, client, client_id, cmd, timer = entry
            timer.cancel()
            ok = bool(msg.get("ok"))
            result = msg.get("result")
            if ok and cmd in FOCUS_COMMANDS and isinstance(result, dict):
                win_id = result.get("windowId")
                title = result.get("title")
                if _is_int(win_id) and isinstance(title, str):
                    threading.Thread(
                        target=self._focus_after_action,
                        args=(win_id, title),
                        daemon=True,
                    ).start()
            reply_obj: dict[str, Any] = {"type": "reply", "id": client_id, "ok": ok}
            if ok:
                reply_obj["result"] = result
            else:
                reply_obj["error"] = str(msg.get("error") or "extension error")
            client.enqueue(self._encode_line(reply_obj))

    def _record_download_paths(self, data: Any) -> None:
        items = data if isinstance(data, list) else [data] if isinstance(data, dict) else []
        with self._state_lock:
            for item in items:
                if isinstance(item, dict):
                    for key in ("filename", "path"):
                        val = item.get(key)
                        if isinstance(val, str) and val:
                            self._known_downloads.add(val)

    # ── What the user's settings bring ───────────────────────────────────────

    def status(self) -> dict[str, Any]:
        return {
            "windows": windows.resolve(self.settings.windows),
            "settings": str(self.settings.path),
            "problems": self.settings.errors + self._refused,
            "menu": [m["id"] for m in self.settings.menu],
            "copies": str(self.settings.folder) if self.settings.daily else None,
            "extension": self._fx_info.get("version"),
            "script": self._has_script(),
        }

    def _tell_settings(self) -> None:
        self._refused = []
        self._send_fx({"type": "settings", "data": self.settings.for_firefox()})

    def _keep_window(self, data: Any) -> None:
        """What was chosen in the options page for the script beside Firefox (autoconfig/), which reads this file."""
        wait = data.get("groupList") if isinstance(data, dict) else 0
        if wait is not None and not (_is_int(wait) and 0 <= wait <= 60000):
            return
        path = self.settings.path.with_name("window.json")
        text = json.dumps({"groupList": wait}) + "\n"
        try:
            if path.exists() and path.read_text(encoding="utf-8") == text:
                return
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(text, encoding="utf-8")
            tmp.replace(path)
        except OSError:
            pass

    @staticmethod
    def _has_script() -> bool:
        """Is that script, of a version that reads the file, beside the Firefox that started us?"""
        try:
            beside = Path(os.readlink(f"/proc/{os.getppid()}/exe")).parent
            return "window.json" in (beside / "tab-groups.cfg").read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return False

    def _open_settings(self) -> None:
        create(self.settings.path)
        self._launch('exec xdg-open "$file"', file=str(self.settings.path))

    @staticmethod
    def _start(line: str, **said: str) -> subprocess.Popen[str] | None:
        """Run a line of shell from the settings. What a page said goes in variables, where it is only text."""
        env = {**os.environ, "bridge": str(HERE), **{k: v.replace("\0", "") for k, v in said.items()}}
        try:
            return subprocess.Popen(["sh", "-c", line], env=env, cwd=Path.home(), text=True, errors="replace",
                                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    start_new_session=True)
        except OSError:
            return None

    def _launch(self, line: str, **said: str) -> bool:
        """Run it without waiting."""
        proc = self._start(line, **said) if line else None
        if proc:
            threading.Thread(target=proc.communicate, daemon=True).start()
        return proc is not None

    def _hook(self, name: str, **said: str) -> None:
        self._launch(self.settings.on[name], **said)

    def _watch_calls(self, data: Any) -> None:
        tabs = [t for t in data if isinstance(t, dict)] if isinstance(data, list) else []
        if tabs:
            if self._hang_up:
                self._hang_up.cancel()
                self._hang_up = None
            if not self._in_call:
                self._in_call = True
                self._hook("call_start", title=str(tabs[0].get("title") or ""),
                           **{k: "1" if tabs[0].get(k) else "" for k in ("camera", "microphone", "screen")})
        elif self._in_call and not self._hang_up:
            def over() -> None:
                self._hang_up = None
                self._in_call = False
                self._hook("call_end")
            self._hang_up = threading.Timer(HANG_UP, over)
            self._hang_up.daemon = True
            self._hang_up.start()

    def _watch_downloads(self, data: Any) -> None:
        for d in data if isinstance(data, list) else []:
            if not isinstance(d, dict):
                continue
            if d.get("state") in ("in_progress", "paused"):
                self._running_downloads[d.get("id")] = str(d.get("path") or "")
            elif self._running_downloads.pop(d.get("id"), None) is not None:
                self._hook("download_end", file=str(d.get("path") or ""), state=str(d.get("state") or ""))

    def _send_to(self, data: Any) -> None:
        if not isinstance(data, dict) or not _is_http_url(data.get("url")):
            return
        entry = next((m for m in self.settings.menu if m["id"] == data.get("to")), None)
        if entry:
            threading.Thread(target=self._run_send, args=(entry, data), daemon=True).start()

    def _run_send(self, entry: dict[str, Any], data: dict[str, Any]) -> None:
        """Do it, then have it shown: by the shell that asked for that, or else by a notification."""
        title, text = (str(data.get(k) or "")[:4000] for k in ("title", "text"))
        proc = self._start(entry["run"], url=data["url"], title=title, text=text)
        out, ok = "", proc is not None
        if proc:
            try:
                out, _ = proc.communicate(timeout=COMMAND_WAIT)
                ok = proc.returncode == 0
            except subprocess.TimeoutExpired:
                proc.communicate()   # let it finish; it is too late to tell
                return
        show, out = entry["show"], out.strip()[:4000]
        told = self._encode_line({"type": "event", "name": "sent", "data": {
            "to": entry["id"], "ok": ok, "as": show, "show": out, "title": title, "url": data["url"],
        }})
        with self._state_lock:
            clients = list(self._clients)
        for c in clients:
            c.enqueue(told)
        if any(c.shows_sent for c in clients):
            return
        if ok and show == "image":
            self._launch('exec xdg-open "$file"', file=out)
        elif not ok or (show == "text" and out):
            self._launch('exec notify-send -a Firefox -i firefox -- "$title" "$text"',
                         title=title or data["url"], text=out if ok else f"✗ {out}".strip())

    # ── Daily copy of the groups ─────────────────────────────────────────────

    def _copy_loop(self) -> None:
        if not self._copying.acquire(blocking=False):
            return   # Firefox said hello again
        try:
            wait = 60.0   # let the session come back first
            while not self._stop.wait(wait):
                wait = COPY_CHECK
                if self.settings.daily:
                    self.copy_groups()
        finally:
            self._copying.release()

    def copy_groups(self) -> bool:
        """Write today's copy if there is none yet. Without groups there is nothing to keep."""
        path = self.settings.folder / time.strftime("day-%d.json")
        if path.exists() and time.strftime("%F", time.localtime(path.stat().st_mtime)) == time.strftime("%F"):
            return False
        msg = self._internal_request("groups.dump", {}, timeout=60.0)
        result = msg.get("result") if msg and msg.get("ok") else None
        if not isinstance(result, dict) or not result.get("groups"):
            return False
        self.settings.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.unlink(missing_ok=True)
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
            json.dump({"date": time.strftime("%F %T"), **result}, f, ensure_ascii=False, indent=1)
        tmp.replace(path)
        return True

    def _internal_request(self, cmd: str, args: dict[str, Any], timeout: float = 1.5) -> dict[str, Any] | None:
        done = threading.Event()
        box: dict[str, Any] = {}
        with self._state_lock:
            host_id = self._next_id
            self._next_id += 1
            self._pending[host_id] = ("internal", done, box)
        if not self._send_fx({"type": "request", "id": host_id, "cmd": cmd, "args": args}):
            with self._state_lock:
                self._pending.pop(host_id, None)
            return None
        if not done.wait(timeout):
            with self._state_lock:
                self._pending.pop(host_id, None)
            return None
        return box.get("msg")

    def _focus_after_action(self, win_id: int, title: str) -> None:
        wanted = windows.resolve(self.settings.windows)
        if wanted not in windows.DESKTOPS:
            if wanted == "none":
                self._internal_request("window.focus", {"windowId": win_id})
            else:
                self._launch(wanted, title=title)
            return
        _, listed, go = windows.DESKTOPS[wanted]

        deadline = time.monotonic() + 0.5
        while time.monotonic() < deadline and not self._stop.is_set():
            found = [w for w in listed() if windows.same_title(str(w["title"] or ""), title)]
            if len(found) == 1:
                go(found[0]["id"])
                return
            if found:
                break
            time.sleep(0.05)

        # Two with that title, or none: mark the window's title for a moment, to tell it apart.
        mark = f"[fx-{secrets.token_hex(4)}] "
        try:
            res = self._internal_request("window.mark", {"windowId": win_id, "mark": mark}, timeout=1.0)
            if not res or not res.get("ok"):
                return
            deadline = time.monotonic() + 0.5
            while time.monotonic() < deadline and not self._stop.is_set():
                marked = next((w for w in listed() if str(w["title"] or "").startswith(mark)), None)
                if marked:
                    go(marked["id"])
                    return
                time.sleep(0.025)
        finally:
            self._internal_request("window.mark", {"windowId": win_id, "mark": ""}, timeout=1.0)

    # ── Unix socket server ───────────────────────────────────────────────────

    @staticmethod
    def _encode_line(obj: dict[str, Any]) -> bytes:
        return (json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")

    def _accept_loop(self) -> None:
        assert self._server is not None
        looked = 0.0
        while not self._stop.is_set():
            if time.monotonic() - looked > 2:   # it wakes up anyway: see if the settings were saved
                looked = time.monotonic()
                if self.settings.changed() and self._ready:
                    self._tell_settings()
            try:
                conn, _ = self._server.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            client = _Client(conn)
            with self._state_lock:
                self._clients.add(client)
                hello = self._encode_line({
                    "type": "hello",
                    "protocol": PROTOCOL_VERSION,
                    "pid": os.getpid(),
                    "ready": self._ready,
                    "info": self._fx_info,
                })
                replay = [self._encode_line(ev) for ev in self._last_events.values()]
            client.enqueue(hello)
            for ev_bytes in replay:
                client.enqueue(ev_bytes)
            threading.Thread(target=self._client_writer, args=(client,), daemon=True).start()
            threading.Thread(target=self._client_reader, args=(client,), daemon=True).start()

    def _client_writer(self, client: _Client) -> None:
        while not client.closed.is_set():
            item = client.send_q.get()
            if item is None:
                break
            try:
                client.conn.sendall(item)
            except OSError:
                break
        client.close()
        with self._state_lock:
            self._clients.discard(client)

    def _client_reader(self, client: _Client) -> None:
        buf = bytearray()
        try:
            while not self._stop.is_set() and not client.closed.is_set():
                chunk = client.conn.recv(65536)
                if not chunk:
                    break
                buf.extend(chunk)
                if len(buf) > MAX_CLIENT_LINE and b"\n" not in buf:
                    client.enqueue(self._encode_line({
                        "type": "reply", "id": None, "ok": False, "error": "line too large"
                    }))
                    break
                while True:
                    nl = buf.find(b"\n")
                    if nl < 0:
                        break
                    line = bytes(buf[:nl])
                    del buf[: nl + 1]
                    if len(line) > MAX_CLIENT_LINE:
                        client.enqueue(self._encode_line({
                            "type": "reply", "id": None, "ok": False, "error": "line too large"
                        }))
                        continue
                    if not line.strip():
                        continue
                    self._handle_client_line(client, line)
        except OSError:
            pass
        finally:
            client.close()
            with self._state_lock:
                self._clients.discard(client)

    def _handle_client_line(self, client: _Client, line: bytes) -> None:
        try:
            req = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            client.enqueue(self._encode_line({
                "type": "reply", "id": None, "ok": False, "error": "invalid json"
            }))
            return
        if not isinstance(req, dict):
            client.enqueue(self._encode_line({
                "type": "reply", "id": None, "ok": False, "error": "request must be an object"
            }))
            return

        client_id = req.get("id")
        cmd = req.get("cmd")
        args = req.get("args")
        if args is None:
            args = {}
        err = validate_command(cmd, args)
        if err is not None:
            client.enqueue(self._encode_line({
                "type": "reply", "id": client_id, "ok": False, "error": err
            }))
            return

        if cmd == "bridge.status":
            client.enqueue(self._encode_line({"type": "reply", "id": client_id, "ok": True, "result": self.status()}))
            return
        if cmd == "bridge.shows":
            client.shows_sent = True
            client.enqueue(self._encode_line({"type": "reply", "id": client_id, "ok": True, "result": None}))
            return
        if cmd == "downloads.reveal":
            self._handle_reveal(client, client_id, args["path"])
            return

        with self._state_lock:
            if not self._ready:
                client.enqueue(self._encode_line({
                    "type": "reply", "id": client_id, "ok": False, "error": "extension not ready"
                }))
                return
            host_id = self._next_id
            self._next_id += 1
            timer = threading.Timer(SLOW_COMMANDS.get(cmd, self._timeout), self._expire_request, args=(host_id,))
            timer.daemon = True
            self._pending[host_id] = ("client", client, client_id, cmd, timer)
        timer.start()

        if not self._send_fx({"type": "request", "id": host_id, "cmd": cmd, "args": args}):
            timer.cancel()
            with self._state_lock:
                self._pending.pop(host_id, None)
            client.enqueue(self._encode_line({
                "type": "reply", "id": client_id, "ok": False, "error": "failed to write to firefox"
            }))

    def _expire_request(self, host_id: int) -> None:
        with self._state_lock:
            entry = self._pending.pop(host_id, None)
        if entry is not None and entry[0] == "client":
            _, client, client_id, _cmd, _timer = entry
            client.enqueue(self._encode_line({
                "type": "reply", "id": client_id, "ok": False, "error": "timeout"
            }))

    def _handle_reveal(self, client: _Client, client_id: Any, path: str) -> None:
        with self._state_lock:
            known = path in self._known_downloads
        if not known:
            client.enqueue(self._encode_line({
                "type": "reply", "id": client_id, "ok": False, "error": "path not from downloads event"
            }))
            return
        ok = self._reveal(path)
        client.enqueue(self._encode_line({"type": "reply", "id": client_id, "ok": ok,
                                          **({"result": {"revealed": path}} if ok else {"error": "could not show it"})}))

    def _reveal(self, path: str) -> bool:
        if self.settings.reveal:
            proc = self._start(self.settings.reveal, file=path)
            try:
                if proc:
                    proc.communicate(timeout=3.0)
                    if proc.returncode == 0:
                        return True
            except subprocess.TimeoutExpired:
                return True   # still open: a file manager that does not go to the background
            # It failed: do as if there were none.
        # Every file manager answers to this name; one that is starting may miss the first call.
        uri = Path(path).absolute().as_uri()
        for _ in range(4 if shutil.which("gdbus") else 0):
            try:
                asked = subprocess.run(
                    ["gdbus", "call", "--session", "--dest", "org.freedesktop.FileManager1",
                     "--object-path", "/org/freedesktop/FileManager1",
                     "--method", "org.freedesktop.FileManager1.ShowItems", json.dumps([uri]), ""],
                    stdin=subprocess.DEVNULL, capture_output=True, timeout=3.0, check=False)
                if asked.returncode == 0:
                    return True
            except (OSError, subprocess.TimeoutExpired):
                pass
            time.sleep(0.25)
        return self._launch('exec xdg-open "$file"', file=str(Path(path).parent))


def main() -> int:
    bridge = FirefoxBridge()

    def _on_signal(_signum: int, _frame: Any) -> None:
        # Unwinds through start(), which cleans up. Stopping from here could wait for a lock
        # that this very thread is holding.
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)
    bridge.start()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
