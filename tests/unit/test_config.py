import textwrap

import pytest

from nvidia_fan_control.config import Config, ConfigError


VALID_TOML = textwrap.dedent("""
    [daemon]
    poll_interval_seconds = 2
    log_level = "info"

    [sensors.gpu]
    device_index = 0

    [curves]
    gpu_fan  = [[40, 30], [60, 50], [75, 80], [85, 100]]
    cpu_case = [[45, 20], [65, 50], [80, 90], [90, 100]]
    gpu_case = [[50, 20], [65, 50], [78, 80], [85, 100]]

    [[outputs.case_fans]]
    hwmon_name = "nct6798"
    pwm = 2
    min_duty_pct = 20
""")


def test_valid_config_parses(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(VALID_TOML)
    cfg = Config.load(p)
    assert cfg.poll_interval_seconds == 2
    assert cfg.log_level == "info"
    assert cfg.gpu_device_index == 0
    assert cfg.gpu_fan_curve == ((40, 30), (60, 50), (75, 80), (85, 100))
    assert cfg.cpu_case_curve == ((45, 20), (65, 50), (80, 90), (90, 100))
    assert cfg.gpu_case_curve == ((50, 20), (65, 50), (78, 80), (85, 100))
    assert len(cfg.case_fan_outputs) == 1
    assert cfg.case_fan_outputs[0].hwmon_name == "nct6798"
    assert cfg.case_fan_outputs[0].pwm == 2
    assert cfg.case_fan_outputs[0].min_duty_pct == 20


def test_poll_interval_below_one_rejected(tmp_path):
    bad = VALID_TOML.replace("poll_interval_seconds = 2", "poll_interval_seconds = 0")
    p = tmp_path / "c.toml"
    p.write_text(bad)
    with pytest.raises(ConfigError, match="poll_interval_seconds"):
        Config.load(p)


def test_curve_with_one_anchor_rejected(tmp_path):
    bad = VALID_TOML.replace(
        "gpu_fan  = [[40, 30], [60, 50], [75, 80], [85, 100]]",
        "gpu_fan  = [[40, 30]]",
    )
    p = tmp_path / "c.toml"
    p.write_text(bad)
    with pytest.raises(ConfigError, match="at least 2 anchors"):
        Config.load(p)


def test_curve_with_non_monotonic_temps_rejected(tmp_path):
    bad = VALID_TOML.replace(
        "gpu_fan  = [[40, 30], [60, 50], [75, 80], [85, 100]]",
        "gpu_fan  = [[40, 30], [60, 50], [55, 80]]",
    )
    p = tmp_path / "c.toml"
    p.write_text(bad)
    with pytest.raises(ConfigError, match="monotonic"):
        Config.load(p)


def test_curve_with_duty_out_of_range_rejected(tmp_path):
    bad = VALID_TOML.replace("[60, 50]", "[60, 150]")
    p = tmp_path / "c.toml"
    p.write_text(bad)
    with pytest.raises(ConfigError, match=r"duty.*0.*100"):
        Config.load(p)


def test_min_duty_out_of_range_rejected(tmp_path):
    bad = VALID_TOML.replace("min_duty_pct = 20", "min_duty_pct = 150")
    p = tmp_path / "c.toml"
    p.write_text(bad)
    with pytest.raises(ConfigError, match="min_duty_pct"):
        Config.load(p)


def test_missing_curve_rejected(tmp_path):
    bad = VALID_TOML.replace(
        "gpu_case = [[50, 20], [65, 50], [78, 80], [85, 100]]\n",
        "",
    )
    p = tmp_path / "c.toml"
    p.write_text(bad)
    with pytest.raises(ConfigError, match="gpu_case"):
        Config.load(p)


def test_optional_cpu_sensor_path_defaults_to_none(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(VALID_TOML)
    cfg = Config.load(p)
    assert cfg.cpu_sensor_path is None


def test_explicit_cpu_sensor_path_preserved(tmp_path):
    extra = VALID_TOML + textwrap.dedent("""
        [sensors.cpu]
        path = "/sys/class/hwmon/hwmon2/temp1_input"
    """)
    p = tmp_path / "c.toml"
    p.write_text(extra)
    cfg = Config.load(p)
    assert cfg.cpu_sensor_path == "/sys/class/hwmon/hwmon2/temp1_input"


def test_invalid_toml_syntax_rejected(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text("this is = not [valid TOML")
    with pytest.raises(ConfigError, match="invalid TOML"):
        Config.load(p)


def test_poll_interval_above_eight_rejected(tmp_path):
    bad = VALID_TOML.replace("poll_interval_seconds = 2", "poll_interval_seconds = 15")
    p = tmp_path / "c.toml"
    p.write_text(bad)
    with pytest.raises(ConfigError, match="watchdog"):
        Config.load(p)
