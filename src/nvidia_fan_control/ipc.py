"""Unix-socket IPC server for runtime control via nvfanctl."""
from __future__ import annotations

import json
import logging
import os
import socket
import threading
from pathlib import Path
from typing import Callable

from .control_loop import ControlLoop, Mode


log = logging.getLogger(__name__)


class IpcServer:
    def __init__(
        self,
        socket_path: Path,
        loop: ControlLoop,
        on_reload: Callable[[], None],
    ) -> None:
        self._socket_path = Path(socket_path)
        self._loop = loop
        self._on_reload = on_reload
        self._sock: socket.socket | None = None
        self._stopped = threading.Event()
        self._ready = threading.Event()

    def wait_ready(self, timeout: float = 2.0) -> None:
        """Block until the socket is bound and listening (for tests)."""
        self._ready.wait(timeout)

    def serve_until_stopped(self) -> None:
        if self._socket_path.exists():
            self._socket_path.unlink()
        self._sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._sock.bind(str(self._socket_path))
        os.chmod(self._socket_path, 0o660)
        self._sock.listen(8)
        self._sock.settimeout(0.5)
        self._ready.set()

        while not self._stopped.is_set():
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            with conn:
                try:
                    self._handle(conn)
                except Exception as e:
                    log.exception("ipc handler crashed: %s", e)

        self._sock.close()
        if self._socket_path.exists():
            self._socket_path.unlink()

    def stop(self) -> None:
        self._stopped.set()

    def _handle(self, conn: socket.socket) -> None:
        data = b""
        while not data.endswith(b"\n"):
            chunk = conn.recv(4096)
            if not chunk:
                break
            data += chunk
        line = data.decode().strip()
        response = self._dispatch(line)
        conn.sendall((response + "\n").encode())

    def _dispatch(self, line: str) -> str:
        parts = line.split()
        if not parts:
            return "ERR empty command"

        cmd = parts[0].upper()
        try:
            if cmd == "STATUS":
                return "OK " + json.dumps(self._status_payload())
            if cmd == "RELOAD":
                self._on_reload()
                return "OK"
            if cmd == "MODE":
                return self._handle_mode(parts[1:])
        except Exception as e:
            return f"ERR {e}"
        return f"ERR unknown command {cmd!r}"

    def _status_payload(self) -> dict[str, object]:
        mode = self._loop.get_mode()
        payload: dict[str, object] = {
            "mode": mode.kind.value,
        }
        if mode.kind.value == "manual":
            payload["manual_pct"] = mode.manual_pct
        loop_status = self._loop.status()
        loop_status.pop("mode", None)   # don't let stale tick-time mode clobber live mode
        payload.update(loop_status)
        return payload

    def _handle_mode(self, args: list[str]) -> str:
        if not args:
            return "ERR MODE requires curve|manual <pct>|auto"
        sub = args[0].lower()
        if sub == "curve":
            self._loop.set_mode(Mode.curve())
            return "OK"
        if sub == "auto":
            self._loop.set_mode(Mode.auto())
            return "OK"
        if sub == "manual":
            if len(args) < 2:
                return "ERR MODE manual requires a pct argument"
            try:
                pct = int(args[1])
            except ValueError:
                return f"ERR pct must be int, got {args[1]!r}"
            self._loop.set_mode(Mode.manual(pct))
            return "OK"
        return f"ERR unknown MODE subcommand {sub!r}"
