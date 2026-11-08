import pytest

from nvidia_fan_control.outputs.base import Output, OutputWriteError


class _Recorder(Output):
    def __init__(self) -> None:
        self.writes: list[int] = []
        self.reverted = False

    def write(self, duty_pct: int) -> None:
        self.writes.append(duty_pct)

    def revert(self) -> None:
        self.reverted = True

    def describe(self) -> str:
        return "recorder"


def test_output_protocol_supports_write_and_revert():
    o = _Recorder()
    o.write(60)
    o.write(80)
    assert o.writes == [60, 80]
    o.revert()
    assert o.reverted is True


def test_output_write_error_is_distinct_exception():
    assert issubclass(OutputWriteError, Exception)
    assert not issubclass(OutputWriteError, ValueError)


from pathlib import Path

from nvidia_fan_control.config import CaseFanOutput as CaseFanOutputCfg
from nvidia_fan_control.outputs.case_fan import CaseFanPwmOutput


def _make_pwm_hwmon(root: Path, idx: int, name: str, pwm: int = 2) -> Path:
    h = root / f"hwmon{idx}"
    h.mkdir()
    (h / "name").write_text(name + "\n")
    (h / f"pwm{pwm}").write_text("0\n")
    (h / f"pwm{pwm}_enable").write_text("2\n")
    return h


def test_case_fan_resolves_hwmon_by_name(tmp_path):
    _make_pwm_hwmon(tmp_path, 0, "iwlwifi_1")
    _make_pwm_hwmon(tmp_path, 1, "nct6798", pwm=2)

    cfg = CaseFanOutputCfg(hwmon_name="nct6798", pwm=2, min_duty_pct=20)
    out = CaseFanPwmOutput.from_config(cfg, hwmon_root=tmp_path)

    out.write(60)
    pwm_value = (tmp_path / "hwmon1" / "pwm2").read_text().strip()
    enable_value = (tmp_path / "hwmon1" / "pwm2_enable").read_text().strip()
    # 60% of 255 = 153
    assert pwm_value == "153"
    assert enable_value == "1"


def test_case_fan_min_duty_clamps_low_nonzero(tmp_path):
    _make_pwm_hwmon(tmp_path, 0, "nct6798", pwm=2)
    cfg = CaseFanOutputCfg(hwmon_name="nct6798", pwm=2, min_duty_pct=20)
    out = CaseFanPwmOutput.from_config(cfg, hwmon_root=tmp_path)

    out.write(5)  # should clamp up to 20%
    raw = int((tmp_path / "hwmon0" / "pwm2").read_text().strip())
    assert raw == round(20 / 100 * 255)


def test_case_fan_zero_means_truly_off(tmp_path):
    _make_pwm_hwmon(tmp_path, 0, "nct6798", pwm=2)
    cfg = CaseFanOutputCfg(hwmon_name="nct6798", pwm=2, min_duty_pct=20)
    out = CaseFanPwmOutput.from_config(cfg, hwmon_root=tmp_path)

    out.write(0)
    assert (tmp_path / "hwmon0" / "pwm2").read_text().strip() == "0"


def test_case_fan_revert_restores_bios_control(tmp_path):
    _make_pwm_hwmon(tmp_path, 0, "nct6798", pwm=2)
    cfg = CaseFanOutputCfg(hwmon_name="nct6798", pwm=2, min_duty_pct=20)
    out = CaseFanPwmOutput.from_config(cfg, hwmon_root=tmp_path)

    out.write(60)
    out.revert()
    assert (tmp_path / "hwmon0" / "pwm2_enable").read_text().strip() == "2"


def test_case_fan_unknown_hwmon_raises(tmp_path):
    _make_pwm_hwmon(tmp_path, 0, "nct6798", pwm=2)
    cfg = CaseFanOutputCfg(hwmon_name="does-not-exist", pwm=2, min_duty_pct=20)
    with pytest.raises(OutputWriteError, match="hwmon_name"):
        CaseFanPwmOutput.from_config(cfg, hwmon_root=tmp_path)


def test_case_fan_write_failure_raises(tmp_path):
    _make_pwm_hwmon(tmp_path, 0, "nct6798", pwm=2)
    cfg = CaseFanOutputCfg(hwmon_name="nct6798", pwm=2, min_duty_pct=20)
    out = CaseFanPwmOutput.from_config(cfg, hwmon_root=tmp_path)
    # Make the pwm file read-only to simulate write failure.
    (tmp_path / "hwmon0" / "pwm2").chmod(0o400)
    with pytest.raises(OutputWriteError):
        out.write(60)


def test_case_fan_read_rpm_reads_matching_tach(tmp_path):
    h = _make_pwm_hwmon(tmp_path, 0, "nct6798", pwm=2)
    (h / "fan2_input").write_text("645\n")
    cfg = CaseFanOutputCfg(hwmon_name="nct6798", pwm=2, min_duty_pct=20)
    out = CaseFanPwmOutput.from_config(cfg, hwmon_root=tmp_path)

    assert out.read_rpm() == 645


def test_case_fan_read_rpm_none_without_tach(tmp_path):
    _make_pwm_hwmon(tmp_path, 0, "nct6798", pwm=2)
    cfg = CaseFanOutputCfg(hwmon_name="nct6798", pwm=2, min_duty_pct=20)
    out = CaseFanPwmOutput.from_config(cfg, hwmon_root=tmp_path)

    assert out.read_rpm() is None


def test_output_without_tach_reports_none():
    assert _Recorder().read_rpm() is None
