import json
import socket
import threading
from pathlib import Path

import pytest

from nvidia_fan_control.control_loop import ControlLoop, Mode
from nvidia_fan_control.ipc import IpcServer


@pytest.fixture
def loop_with_fakes(
    fake_cpu_sensor, fake_gpu_sensor, fake_gpu_fan_output, fake_case_fan_output
):
    from nvidia_fan_control.config import CaseFanOutput as CaseFanOutputCfg
    from nvidia_fan_control.config import Config

    cfg = Config(
        poll_interval_seconds=1,
        log_level="info",
        cpu_sensor_path=None,
        gpu_device_index=0,
        gpu_fan_curve=[(40, 30), (85, 100)],
        cpu_case_curve=[(45, 20), (90, 100)],
        gpu_case_curve=[(50, 20), (85, 100)],
        case_fan_outputs=[CaseFanOutputCfg("nct6798", 2, 20)],
    )
    return ControlLoop(
        config=cfg,
        cpu_sensor=fake_cpu_sensor,
        gpu_sensor=fake_gpu_sensor,
        gpu_fan_output=fake_gpu_fan_output,
        case_fan_outputs=[fake_case_fan_output],
    )


def _send(sock_path: Path, line: str) -> str:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.connect(str(sock_path))
    s.sendall((line + "\n").encode())
    data = b""
    while not data.endswith(b"\n"):
        chunk = s.recv(4096)
        if not chunk:
            break
        data += chunk
    s.close()
    return data.decode().rstrip("\n")


def _serve_in_thread(server: IpcServer) -> threading.Thread:
    t = threading.Thread(target=server.serve_until_stopped, daemon=True)
    t.start()
    server.wait_ready()
    return t


def test_status_returns_ok_with_json(tmp_path, loop_with_fakes, fake_cpu_sensor, fake_gpu_sensor):
    fake_cpu_sensor.set_default(50)
    fake_gpu_sensor.set_default(60)
    loop_with_fakes.tick()

    sock = tmp_path / "ipc.sock"
    server = IpcServer(socket_path=sock, loop=loop_with_fakes, on_reload=lambda: None)
    _serve_in_thread(server)

    try:
        resp = _send(sock, "STATUS")
        assert resp.startswith("OK ")
        payload = json.loads(resp[3:])
        assert payload["mode"] == "curve"
        assert payload["cpu_temp_c"] == 50
        assert payload["gpu_temp_c"] == 60
    finally:
        server.stop()


def test_mode_manual_changes_loop_state(tmp_path, loop_with_fakes):
    sock = tmp_path / "ipc.sock"
    server = IpcServer(socket_path=sock, loop=loop_with_fakes, on_reload=lambda: None)
    _serve_in_thread(server)

    try:
        assert _send(sock, "MODE manual 60") == "OK"
        assert loop_with_fakes.get_mode() == Mode.manual(60)
        assert _send(sock, "MODE auto") == "OK"
        assert loop_with_fakes.get_mode() == Mode.auto()
        assert _send(sock, "MODE curve") == "OK"
        assert loop_with_fakes.get_mode() == Mode.curve()
    finally:
        server.stop()


def test_mode_manual_out_of_range_returns_err(tmp_path, loop_with_fakes):
    sock = tmp_path / "ipc.sock"
    server = IpcServer(socket_path=sock, loop=loop_with_fakes, on_reload=lambda: None)
    _serve_in_thread(server)
    try:
        resp = _send(sock, "MODE manual 150")
        assert resp.startswith("ERR")
    finally:
        server.stop()


def test_reload_invokes_callback(tmp_path, loop_with_fakes):
    called = []
    sock = tmp_path / "ipc.sock"
    server = IpcServer(
        socket_path=sock, loop=loop_with_fakes, on_reload=lambda: called.append(True)
    )
    _serve_in_thread(server)
    try:
        assert _send(sock, "RELOAD") == "OK"
        assert called == [True]
    finally:
        server.stop()


def test_unknown_command_returns_err(tmp_path, loop_with_fakes):
    sock = tmp_path / "ipc.sock"
    server = IpcServer(socket_path=sock, loop=loop_with_fakes, on_reload=lambda: None)
    _serve_in_thread(server)
    try:
        resp = _send(sock, "FROBNICATE")
        assert resp.startswith("ERR")
    finally:
        server.stop()


def test_status_mode_reflects_live_mode_not_stale_tick_mode(
    tmp_path, loop_with_fakes, fake_cpu_sensor, fake_gpu_sensor
):
    """After changing mode without ticking, STATUS must show the new mode."""
    fake_cpu_sensor.set_default(50)
    fake_gpu_sensor.set_default(60)
    loop_with_fakes.tick()  # primes _last_status with mode=curve

    sock = tmp_path / "ipc.sock"
    server = IpcServer(socket_path=sock, loop=loop_with_fakes, on_reload=lambda: None)
    _serve_in_thread(server)
    server.wait_ready()

    try:
        # Change to manual via IPC. No tick() in between.
        assert _send(sock, "MODE manual 60") == "OK"
        # STATUS should show manual, NOT the stale curve from the last tick.
        resp = _send(sock, "STATUS")
        assert resp.startswith("OK ")
        payload = json.loads(resp[3:])
        assert payload["mode"] == "manual"
        assert payload["manual_pct"] == 60
    finally:
        server.stop()
