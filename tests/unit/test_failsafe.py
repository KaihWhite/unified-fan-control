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


def _channel(h, n, enable: str, duty: str):
    (h / f"pwm{n}").write_text(f"{duty}\n")
    (h / f"pwm{n}_enable").write_text(f"{enable}\n")


def test_failsafe_reverts_channel_removed_from_config(tmp_path):
    # The previous run controlled pwm1 + pwm2 (pwm1 zero-RPM stopped); the user then
    # removed pwm1 from the config and restarted. The failsafe sees the NEW config.
    h = _daemon_controlled_hwmon(tmp_path)
    _channel(h, 1, enable="1", duty="0")
    state = tmp_path / "pwm_enable.json"
    state.write_text(json.dumps({"nct6798/pwm1": 5, "nct6798/pwm2": 5}))

    revert_case_fans(CFGS, hwmon_root=tmp_path, native_enable_path=state)

    assert (h / "pwm1_enable").read_text().strip() == "5"
    assert (h / "pwm2_enable").read_text().strip() == "5"


def test_failsafe_removed_channel_with_unknown_native_runs_full_speed(tmp_path):
    h = _daemon_controlled_hwmon(tmp_path)
    _channel(h, 1, enable="1", duty="0")
    state = tmp_path / "pwm_enable.json"
    state.write_text(json.dumps({"nct6798/pwm1": None, "nct6798/pwm2": 5}))

    revert_case_fans(CFGS, hwmon_root=tmp_path, native_enable_path=state)

    assert (h / "pwm1_enable").read_text().strip() == "1"
    assert (h / "pwm1").read_text().strip() == "255"


def test_failsafe_leaves_channels_it_never_controlled_alone(tmp_path):
    # pwm4: in neither the config nor the saved file (e.g. driven by another tool).
    h = _daemon_controlled_hwmon(tmp_path)
    _channel(h, 4, enable="1", duty="77")
    state = tmp_path / "pwm_enable.json"
    state.write_text(json.dumps({"nct6798/pwm2": 5}))

    revert_case_fans(CFGS, hwmon_root=tmp_path, native_enable_path=state)

    assert (h / "pwm4_enable").read_text().strip() == "1"
    assert (h / "pwm4").read_text().strip() == "77"


def test_failsafe_keeps_going_when_a_saved_channel_is_gone(tmp_path):
    # A saved channel on a chip that no longer exists must not stop the others.
    h = _daemon_controlled_hwmon(tmp_path)
    state = tmp_path / "pwm_enable.json"
    state.write_text(json.dumps({"it8686/pwm3": 5, "nct6798/pwm2": 5}))

    revert_case_fans(CFGS, hwmon_root=tmp_path, native_enable_path=state)

    assert (h / "pwm2_enable").read_text().strip() == "5"
