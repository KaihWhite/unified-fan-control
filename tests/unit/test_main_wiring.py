import json

from nvidia_fan_control.__main__ import _open_case_fans
from nvidia_fan_control.config import CaseFanOutput as CaseFanOutputCfg


def _hwmon(root, enable: str):
    h = root / "hwmon0"
    h.mkdir()
    (h / "name").write_text("nct6798\n")
    (h / "pwm1").write_text("153\n")
    (h / "pwm1_enable").write_text(f"{enable}\n")
    return h


CFGS = (CaseFanOutputCfg("nct6798", 1, 35),)


def test_startup_records_native_enable_before_taking_control(tmp_path):
    _hwmon(tmp_path, "5")
    state = tmp_path / "state" / "pwm_enable.json"

    outs = _open_case_fans(CFGS, dry_run=False, hwmon_root=tmp_path, native_enable_path=state)

    assert json.loads(state.read_text()) == {"nct6798/pwm1": 5}
    assert outs[0].native_enable == 5


def test_startup_after_restart_keeps_saved_native_enable(tmp_path):
    # Previous run's failsafe didn't happen (or failed): channel still manual.
    _hwmon(tmp_path, "1")
    state = tmp_path / "pwm_enable.json"
    state.write_text(json.dumps({"nct6798/pwm1": 5}))

    outs = _open_case_fans(CFGS, dry_run=False, hwmon_root=tmp_path, native_enable_path=state)

    assert outs[0].native_enable == 5
    assert json.loads(state.read_text()) == {"nct6798/pwm1": 5}


def test_dry_run_does_not_write_state(tmp_path):
    _hwmon(tmp_path, "5")
    state = tmp_path / "pwm_enable.json"

    _open_case_fans(CFGS, dry_run=True, hwmon_root=tmp_path, native_enable_path=state)

    assert not state.exists()
