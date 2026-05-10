"""Case fan output via Linux hwmon PWM sysfs."""
from __future__ import annotations

from pathlib import Path

from ..config import CaseFanOutput as CaseFanOutputCfg
from .base import Output, OutputWriteError


PWM_MAX = 255  # hwmon PWM range is 0..255 regardless of vendor


class CaseFanPwmOutput(Output):
    def __init__(self, pwm_path: Path, enable_path: Path, min_duty_pct: int, label: str) -> None:
        self._pwm_path = pwm_path
        self._enable_path = enable_path
        self._min_duty_pct = min_duty_pct
        self._label = label

    @classmethod
    def from_config(
        cls,
        cfg: CaseFanOutputCfg,
        hwmon_root: Path = Path("/sys/class/hwmon"),
    ) -> "CaseFanPwmOutput":
        for entry in sorted(hwmon_root.iterdir()):
            name_file = entry / "name"
            if not name_file.is_file():
                continue
            if name_file.read_text().strip() != cfg.hwmon_name:
                continue
            pwm_path = entry / f"pwm{cfg.pwm}"
            enable_path = entry / f"pwm{cfg.pwm}_enable"
            if not pwm_path.is_file() or not enable_path.is_file():
                raise OutputWriteError(
                    f"hwmon {cfg.hwmon_name} found at {entry} but pwm{cfg.pwm} missing"
                )
            return cls(
                pwm_path=pwm_path,
                enable_path=enable_path,
                min_duty_pct=cfg.min_duty_pct,
                label=f"{cfg.hwmon_name}/pwm{cfg.pwm}",
            )
        raise OutputWriteError(
            f"no hwmon_name {cfg.hwmon_name!r} found under {hwmon_root}"
        )

    def write(self, duty_pct: int) -> None:
        if 0 < duty_pct < self._min_duty_pct:
            duty_pct = self._min_duty_pct
        raw = round(duty_pct / 100 * PWM_MAX)
        try:
            self._enable_path.write_text("1\n")
            self._pwm_path.write_text(f"{raw}\n")
        except OSError as e:
            raise OutputWriteError(f"writing {self._pwm_path}: {e}") from e

    def revert(self) -> None:
        try:
            self._enable_path.write_text("2\n")
        except OSError as e:
            raise OutputWriteError(f"reverting {self._enable_path}: {e}") from e

    def describe(self) -> str:
        return self._label
