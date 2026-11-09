"""Daemon entry point: wires config → sensors → outputs → control loop → IPC."""
from __future__ import annotations

import argparse
import logging
import os
import signal
import socket
import sys
import threading
import time
from pathlib import Path

from .config import Config, ConfigError
from .control_loop import ControlLoop
from .ipc import IpcServer
from .outputs.case_fan import (
    NATIVE_ENABLE_PATH,
    CaseFanPwmOutput,
    load_native_enables,
    native_enable_key,
    save_native_enables,
)
from .outputs.gpu_fan import GpuNvmlFanOutput
from .sensors.cpu import CpuHwmonSensor
from .sensors.gpu import GpuNvmlSensor


CONFIG_PATH = Path("/etc/nvidia-fan-control.toml")
SOCKET_PATH = Path("/run/nvidia-fan-control.sock")
MODE_STATE_PATH = Path("/var/lib/nvidia-fan-control/mode")

log = logging.getLogger("nvidia_fan_control")


def _sd_notify(message: str) -> None:
    """Send a sd_notify message; no-op if not running under systemd."""
    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr:
        return
    if addr.startswith("@"):
        addr = "\0" + addr[1:]
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        s.connect(addr)
        s.sendall(message.encode())
        s.close()
    except OSError as e:
        log.warning("sd_notify failed: %s", e)


def _build_loop(cfg: Config, dry_run: bool) -> ControlLoop:
    if cfg.cpu_sensor_path:
        cpu = CpuHwmonSensor(
            temp_input_path=Path(cfg.cpu_sensor_path),
            label="explicit",
        )
    else:
        cpu = CpuHwmonSensor.discover()

    gpu = GpuNvmlSensor(device_index=cfg.gpu_device_index)
    gpu_fan_output = GpuNvmlFanOutput(device_index=cfg.gpu_device_index)

    case_fan_outputs = _open_case_fans(cfg.case_fan_outputs, dry_run=dry_run)

    if dry_run:
        gpu_fan_output = _DryRunOutput(gpu_fan_output)  # type: ignore[assignment]
        case_fan_outputs = [_DryRunOutput(o) for o in case_fan_outputs]  # type: ignore[list-item]

    return ControlLoop(
        config=cfg,
        cpu_sensor=cpu,
        gpu_sensor=gpu,
        gpu_fan_output=gpu_fan_output,
        case_fan_outputs=case_fan_outputs,
    )


def _open_case_fans(
    out_cfgs,
    dry_run: bool,
    hwmon_root: Path = Path("/sys/class/hwmon"),
    native_enable_path: Path = NATIVE_ENABLE_PATH,
) -> list[CaseFanPwmOutput]:
    """Build case-fan outputs and record every channel with its native pwm_enable mode.

    Runs before the first tick, i.e. before any channel is switched to manual,
    so the live mode is still the BIOS's. The saved file lists every channel this
    run controls (mode or null if unknown); the standalone failsafe reverts each
    of them after the daemon exits, even if the config has been edited since.
    """
    from .outputs.base import OutputWriteError

    saved = load_native_enables(native_enable_path)
    outputs = []
    for o in out_cfgs:
        try:
            outputs.append(
                CaseFanPwmOutput.from_config(
                    o,
                    hwmon_root=hwmon_root,
                    saved_native_enable=saved.get(native_enable_key(o)),
                )
            )
        except OutputWriteError as e:
            if dry_run:
                log.warning("[DRY-RUN] skipping case fan output (%s): %s", o, e)
            else:
                raise
    if not dry_run:
        try:
            save_native_enables(native_enable_path, outputs)
        except OSError as e:
            # Not fatal, but the failsafe then works from the previous run's file
            # (if any) plus the current config: channels in neither fall back to
            # full speed (fail loud) or, if removed from the config, aren't reverted.
            log.error("cannot save native pwm_enable modes to %s: %s", native_enable_path, e)
    return outputs


class _DryRunOutput:
    """Wraps a real Output, logging writes instead of performing them."""

    def __init__(self, inner) -> None:
        self._inner = inner

    def write(self, duty_pct: int) -> None:
        log.warning("[DRY-RUN] would set %s = %d%%", self._inner.describe(), duty_pct)

    def revert(self) -> None:
        log.warning("[DRY-RUN] would revert %s", self._inner.describe())

    def describe(self) -> str:
        return f"dry-run({self._inner.describe()})"

    def read_rpm(self) -> int | None:
        return self._inner.read_rpm()


def _restore_mode(loop: ControlLoop) -> None:
    if not MODE_STATE_PATH.is_file():
        return
    try:
        line = MODE_STATE_PATH.read_text().strip()
    except OSError:
        return
    parts = line.split()
    from .control_loop import Mode

    try:
        if parts == ["auto"]:
            loop.set_mode(Mode.auto())
        elif parts == ["curve"]:
            loop.set_mode(Mode.curve())
        elif len(parts) == 2 and parts[0] == "manual":
            loop.set_mode(Mode.manual(int(parts[1])))
    except Exception as e:
        log.warning("failed to restore mode from %s: %s", MODE_STATE_PATH, e)


def _persist_mode(loop: ControlLoop) -> None:
    mode = loop.get_mode()
    MODE_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    if mode.kind.value == "manual":
        MODE_STATE_PATH.write_text(f"manual {mode.manual_pct}\n")
    else:
        MODE_STATE_PATH.write_text(f"{mode.kind.value}\n")


def main() -> int:
    parser = argparse.ArgumentParser(prog="nvidia-fan-control")
    parser.add_argument("--config", type=Path, default=CONFIG_PATH)
    parser.add_argument("--socket", type=Path, default=SOCKET_PATH)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="log writes instead of performing them; doesn't require root",
    )
    args = parser.parse_args()

    try:
        cfg = Config.load(args.config)
    except (FileNotFoundError, ConfigError) as e:
        print(f"config error: {e}", file=sys.stderr)
        return 1

    logging.basicConfig(
        level=getattr(logging, cfg.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    loop = _build_loop(cfg, dry_run=args.dry_run)
    if not args.dry_run:
        _restore_mode(loop)

    config_lock = threading.Lock()

    def reload_config() -> None:
        nonlocal cfg
        with config_lock:
            try:
                new_cfg = Config.load(args.config)
            except (FileNotFoundError, ConfigError) as e:
                log.error("config reload failed, keeping previous: %s", e)
                return
            cfg = new_cfg
            loop.update_config(new_cfg)
            log.warning("config reloaded")
            # Curves and poll interval take effect on next tick.
            # Sensor/output topology changes still require a daemon restart.

    server = IpcServer(socket_path=args.socket, loop=loop, on_reload=reload_config)

    stop = threading.Event()

    def handle_signal(signum, _frame):
        log.warning("received signal %d, shutting down", signum)
        stop.set()
        server.stop()

    signal.signal(signal.SIGTERM, handle_signal)
    signal.signal(signal.SIGINT, handle_signal)

    reload_requested = threading.Event()

    def handle_sighup(_signum, _frame):
        log.warning("received SIGHUP, queuing config reload")
        reload_requested.set()

    signal.signal(signal.SIGHUP, handle_sighup)

    server_thread = threading.Thread(target=server.serve_until_stopped, daemon=True)
    server_thread.start()

    _sd_notify("READY=1")

    try:
        while not stop.is_set():
            with config_lock:
                loop.tick()
            if not args.dry_run:
                _persist_mode(loop)
            _sd_notify("WATCHDOG=1")
            if reload_requested.is_set():
                reload_requested.clear()
                reload_config()
            stop.wait(cfg.poll_interval_seconds)
    finally:
        server.stop()
        server_thread.join(timeout=2)

    return 0


if __name__ == "__main__":
    sys.exit(main())
