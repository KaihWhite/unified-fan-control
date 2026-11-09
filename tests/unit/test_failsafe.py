import json

from nvidia_fan_control.config import CaseFanOutput as CaseFanOutputCfg
from nvidia_fan_control.failsafe import revert_case_fans


def _daemon_controlled_hwmon(root):
    """A pwm2 channel as the daemon leaves it: manual mode, zero-RPM stopped."""
    h = root / "hwmon0"
    h.mkdir()
    (h / "name").write_text("nct6798\n")
    (h / "pwm2").write_text("0\n")
    (h / "pwm2_enable").write_text("1\n")
    return h


CFGS = (CaseFanOutputCfg("nct6798", 2, 20),)


def test_failsafe_restores_saved_native_enable(tmp_path):
    h = _daemon_controlled_hwmon(tmp_path)
    state = tmp_path / "pwm_enable.json"
    state.write_text(json.dumps({"nct6798/pwm2": 5}))

    revert_case_fans(CFGS, hwmon_root=tmp_path, native_enable_path=state)

    assert (h / "pwm2_enable").read_text().strip() == "5"


def test_failsafe_without_saved_native_enable_runs_fan_full_speed(tmp_path):
    h = _daemon_controlled_hwmon(tmp_path)

    revert_case_fans(CFGS, hwmon_root=tmp_path, native_enable_path=tmp_path / "missing.json")

    assert (h / "pwm2_enable").read_text().strip() == "1"
    assert (h / "pwm2").read_text().strip() == "255"
