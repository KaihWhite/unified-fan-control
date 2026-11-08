"""nvfanctl — command-line client for the nvidia-fan-control daemon."""
from __future__ import annotations

import argparse
import json
import socket
import sys
from pathlib import Path


DEFAULT_SOCKET = Path("/run/nvidia-fan-control.sock")


def _send(socket_path: Path, line: str) -> str:
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.connect(str(socket_path))
    except (FileNotFoundError, ConnectionRefusedError):
        print(
            f"error: cannot connect to {socket_path} — is nvidia-fan-control running?",
            file=sys.stderr,
        )
        sys.exit(2)
    except PermissionError:
        print(
            f"error: permission denied opening {socket_path}\n"
            "  add yourself to the 'nvidia-fan-control' group, or use sudo",
            file=sys.stderr,
        )
        sys.exit(2)

    s.sendall((line + "\n").encode())
    data = b""
    while not data.endswith(b"\n"):
        chunk = s.recv(4096)
        if not chunk:
            break
        data += chunk
    s.close()
    return data.decode().rstrip("\n")


def _cmd_status(socket_path: Path) -> int:
    resp = _send(socket_path, "STATUS")
    if not resp.startswith("OK "):
        print(resp, file=sys.stderr)
        return 1
    payload = json.loads(resp[3:])
    print(f"mode:          {payload.get('mode', '?')}")
    if "manual_pct" in payload:
        print(f"manual pct:    {payload['manual_pct']}")
    if "cpu_temp_c" in payload:
        print(f"cpu temp:      {payload['cpu_temp_c']:.1f}°C")
    if "gpu_temp_c" in payload:
        print(f"gpu temp:      {payload['gpu_temp_c']:.1f}°C")
    if "gpu_fan" in payload:
        print(f"gpu fan:       {payload['gpu_fan']}%")
    if "case_fan" in payload:
        extras = []
        if "cpu_case" in payload:
            extras.append(f"cpu_case={payload['cpu_case']}")
        if "gpu_case" in payload:
            extras.append(f"gpu_case={payload['gpu_case']}")
        # The curve max, not the written duty (which is 0 when stopped, kick duty when kicking).
        curve_max = max(payload.get("cpu_case", 0), payload.get("gpu_case", 0))
        suffix = f"  ({', '.join(extras)} → max={curve_max})" if extras else ""
        state = payload.get("case_fan_state", "running")
        if state == "stopped":
            duty = f"stopped for {_fmt_duration(payload.get('case_fan_state_seconds', 0))}"
        elif state == "kick-start":
            duty = f"{payload['case_fan']}% kick-start"
        else:
            duty = f"{payload['case_fan']}%"
        print(f"case fans:     {duty}{suffix}")
    return 0


def _fmt_duration(seconds: int) -> str:
    if seconds < 60:
        return f"{seconds}s"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes}m"
    return f"{minutes // 60}h{minutes % 60:02d}m"


def _cmd_mode(socket_path: Path, args: argparse.Namespace) -> int:
    if args.mode == "manual":
        line = f"MODE manual {args.pct}"
    else:
        line = f"MODE {args.mode}"
    resp = _send(socket_path, line)
    print(resp)
    return 0 if resp.startswith("OK") else 1


def _cmd_reload(socket_path: Path) -> int:
    resp = _send(socket_path, "RELOAD")
    print(resp)
    return 0 if resp.startswith("OK") else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="nvfanctl", description=__doc__)
    parser.add_argument(
        "--socket", type=Path, default=DEFAULT_SOCKET, help="path to IPC socket"
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="print current temps and fan duties")

    mode = sub.add_parser("mode", help="change daemon mode")
    mode.add_argument("mode", choices=["curve", "manual", "auto"])
    mode.add_argument("pct", nargs="?", type=int, help="duty %% (manual mode only)")

    sub.add_parser("reload", help="reload /etc/nvidia-fan-control.toml")

    args = parser.parse_args(argv)

    if args.cmd == "status":
        return _cmd_status(args.socket)
    if args.cmd == "mode":
        if args.mode == "manual" and args.pct is None:
            parser.error("'manual' requires a pct argument")
        return _cmd_mode(args.socket, args)
    if args.cmd == "reload":
        return _cmd_reload(args.socket)
    parser.error(f"unknown command {args.cmd!r}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
