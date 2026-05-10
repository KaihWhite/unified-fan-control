import pytest

from nvidia_fan_control.sensors.base import Sensor, SensorReadError


class _ConstSensor(Sensor):
    def __init__(self, value: float) -> None:
        self._value = value

    def read(self) -> float:
        return self._value

    def describe(self) -> str:
        return f"const({self._value})"


def test_sensor_protocol_read_returns_float():
    s = _ConstSensor(45.0)
    assert s.read() == 45.0


def test_sensor_describe_returns_str():
    s = _ConstSensor(45.0)
    assert isinstance(s.describe(), str)


def test_sensor_read_error_is_distinct_exception():
    assert issubclass(SensorReadError, Exception)
    assert not issubclass(SensorReadError, ValueError)


from pathlib import Path

from nvidia_fan_control.sensors.cpu import CpuHwmonSensor


def _make_hwmon(root: Path, idx: int, name: str, temp_millideg: int) -> Path:
    """Create a fake /sys/class/hwmon/hwmonN tree."""
    h = root / f"hwmon{idx}"
    h.mkdir()
    (h / "name").write_text(name + "\n")
    (h / "temp1_input").write_text(f"{temp_millideg}\n")
    return h


def test_cpu_sensor_autodiscovers_known_module(tmp_path):
    # Create three hwmons; one is a known CPU module.
    _make_hwmon(tmp_path, 0, "iwlwifi_1", 30000)
    _make_hwmon(tmp_path, 1, "k10temp", 53000)
    _make_hwmon(tmp_path, 2, "nct6798", 40000)

    s = CpuHwmonSensor.discover(hwmon_root=tmp_path)
    assert s.read() == 53.0
    assert "k10temp" in s.describe()


def test_cpu_sensor_explicit_path_overrides_discovery(tmp_path):
    h = _make_hwmon(tmp_path, 0, "iwlwifi_1", 30000)
    s = CpuHwmonSensor(temp_input_path=h / "temp1_input", label="iwlwifi_1")
    assert s.read() == 30.0


def test_cpu_sensor_discovery_failure_raises(tmp_path):
    _make_hwmon(tmp_path, 0, "nct6798", 40000)
    _make_hwmon(tmp_path, 1, "iwlwifi_1", 30000)
    with pytest.raises(SensorReadError, match="no known CPU"):
        CpuHwmonSensor.discover(hwmon_root=tmp_path)


def test_cpu_sensor_read_failure_raises(tmp_path):
    h = _make_hwmon(tmp_path, 0, "k10temp", 50000)
    s = CpuHwmonSensor(temp_input_path=h / "temp1_input", label="k10temp")
    # Delete the file to simulate the module disappearing.
    (h / "temp1_input").unlink()
    with pytest.raises(SensorReadError):
        s.read()
