import json
from pathlib import Path

import pytest

from nvidia_fan_control import cli


def _status_output(monkeypatch, capsys, **payload) -> str:
    """Run `nvfanctl status` against a canned STATUS reply; return the case-fans line."""
    base = {"mode": "curve", "cpu_temp_c": 34.0, "gpu_temp_c": 40.0, "gpu_fan": 30}
    reply = "OK " + json.dumps({**base, **payload})
    monkeypatch.setattr(cli, "_send", lambda _sock, line: reply if line == "STATUS" else "ERR")

    assert cli.main(["--socket", str(Path("/nonexistent")), "status"]) == 0
    lines = [l for l in capsys.readouterr().out.splitlines() if l.startswith("case fans:")]
    assert len(lines) == 1
    return lines[0]


def test_status_running_shows_duty_and_curve_max(monkeypatch, capsys):
    line = _status_output(
        monkeypatch, capsys,
        case_fan=35, cpu_case=35, gpu_case=20,
        case_fan_state="running", case_fan_state_seconds=50,
    )
    assert line == "case fans:     35%  (cpu_case=35, gpu_case=20 → max=35)"


def test_status_stopped_shows_how_long(monkeypatch, capsys):
    line = _status_output(
        monkeypatch, capsys,
        case_fan=0, cpu_case=20, gpu_case=20,
        case_fan_state="stopped", case_fan_state_seconds=720,
    )
    assert line == "case fans:     stopped for 12m  (cpu_case=20, gpu_case=20 → max=20)"


def test_status_kick_start_shows_kick_duty_but_curve_max(monkeypatch, capsys):
    line = _status_output(
        monkeypatch, capsys,
        case_fan=50, cpu_case=35, gpu_case=20,
        case_fan_state="kick-start", case_fan_state_seconds=2,
    )
    assert line == "case fans:     50% kick-start  (cpu_case=35, gpu_case=20 → max=35)"


@pytest.mark.parametrize(
    "seconds, shown",
    [(45, "45s"), (180, "3m"), (3725, "1h02m")],
)
def test_status_stopped_duration_formatting(monkeypatch, capsys, seconds, shown):
    line = _status_output(
        monkeypatch, capsys,
        case_fan=0, cpu_case=20, gpu_case=20,
        case_fan_state="stopped", case_fan_state_seconds=seconds,
    )
    assert line.startswith(f"case fans:     stopped for {shown}  (")
