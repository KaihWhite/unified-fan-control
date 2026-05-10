"""CPU temperature sensor via Linux hwmon sysfs."""
from __future__ import annotations

from pathlib import Path

from .base import Sensor, SensorReadError


# Modules whose first temp_input we consider authoritative for CPU temperature.
KNOWN_CPU_MODULES = ("k10temp", "zenpower", "coretemp", "cpu_thermal")


class CpuHwmonSensor(Sensor):
    def __init__(self, temp_input_path: Path, label: str) -> None:
        self._path = Path(temp_input_path)
        self._label = label

    @classmethod
    def discover(cls, hwmon_root: Path = Path("/sys/class/hwmon")) -> "CpuHwmonSensor":
        """Walk hwmon entries and return the first matching known CPU module."""
        for entry in sorted(hwmon_root.iterdir()):
            name_file = entry / "name"
            if not name_file.is_file():
                continue
            name = name_file.read_text().strip()
            if name in KNOWN_CPU_MODULES:
                temp_input = entry / "temp1_input"
                if temp_input.is_file():
                    return cls(temp_input_path=temp_input, label=name)
        raise SensorReadError(
            f"no known CPU temp source in {hwmon_root} "
            f"(looked for {', '.join(KNOWN_CPU_MODULES)})"
        )

    def read(self) -> float:
        try:
            millideg = int(self._path.read_text().strip())
        except (OSError, ValueError) as e:
            raise SensorReadError(f"reading {self._path}: {e}") from e
        return millideg / 1000.0

    def describe(self) -> str:
        return f"{self._label} @ {self._path}"
