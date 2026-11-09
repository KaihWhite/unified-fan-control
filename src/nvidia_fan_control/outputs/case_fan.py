"""Case fan output via Linux hwmon PWM sysfs."""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Iterable

from ..config import CaseFanOutput as CaseFanOutputCfg
from .base import Output, OutputWriteError


log = logging.getLogger(__name__)

PWM_MAX = 255  # hwmon PWM range is 0..255 regardless of vendor
PWM_ENABLE_MANUAL = 1  # hwmon ABI; 0 = full speed, 2+ = driver-specific automatic modes
# Every channel the daemon controls, keyed by output label, with its native
# (pre-daemon) pwmN_enable value or null if unknown. Rewritten by the daemon at
# startup; read by the standalone failsafe, which reverts every listed channel —
# including ones since removed from the config.
NATIVE_ENABLE_PATH = Path("/var/lib/nvidia-fan-control/pwm_enable.json")


def native_enable_key(cfg: CaseFanOutputCfg) -> str:
    return f"{cfg.hwmon_name}/pwm{cfg.pwm}"


def parse_native_enable_key(key: str) -> tuple[str, int] | None:
    """Inverse of native_enable_key(): ("nct6798", 1) for "nct6798/pwm1", else None."""
    hwmon_name, sep, pwm = key.rpartition("/pwm")
    # str(int(pwm)) == pwm: canonical form only ("pwm1", not "pwm01"), so a parsed
    # key always round-trips to the same native_enable_key().
    if not sep or not hwmon_name or not pwm.isdigit() or str(int(pwm)) != pwm or int(pwm) < 1:
        return None
    return hwmon_name, int(pwm)


def _valid_native(v: object) -> bool:
    if v is None:
        return True
    return isinstance(v, int) and not isinstance(v, bool) and v >= 0 and v != PWM_ENABLE_MANUAL


def load_native_enables(path: Path) -> dict[str, int | None]:
    """Saved channels → native pwmN_enable (None = unknown); {} if the file is missing,
    unreadable or invalid. Entries with a malformed key or value are dropped."""
    try:
        raw = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return {
        k: v
        for k, v in raw.items()
        if isinstance(k, str) and parse_native_enable_key(k) is not None and _valid_native(v)
    }


def save_native_enables(path: Path, outputs: Iterable["CaseFanPwmOutput"]) -> None:
    """Atomically record every controlled channel and its native mode (null if unknown)."""
    entries = {o.describe(): o.native_enable for o in outputs}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(entries, indent=2, sort_keys=True) + "\n")
    os.replace(tmp, path)


class CaseFanPwmOutput(Output):
    def __init__(
        self,
        pwm_path: Path,
        enable_path: Path,
        min_duty_pct: int,
        label: str,
        tach_path: Path | None = None,
        native_enable: int | None = None,
    ) -> None:
        self._pwm_path = pwm_path
        self._enable_path = enable_path
        self._min_duty_pct = min_duty_pct
        self._label = label
        self._tach_path = tach_path
        self._native_enable = native_enable

    @classmethod
    def from_config(
        cls,
        cfg: CaseFanOutputCfg,
        hwmon_root: Path = Path("/sys/class/hwmon"),
        saved_native_enable: int | None = None,
    ) -> "CaseFanPwmOutput":
        """Resolve the channel and capture its native pwmN_enable mode.

        Must run before the first write(). The live mode wins unless the channel
        is already in manual (we, or a crashed run, took it), in which case the
        saved value is used; with neither, the native mode is unknown.
        """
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
            label = native_enable_key(cfg)
            try:
                live = int(enable_path.read_text().strip())
            except (OSError, ValueError):
                live = None
            if live is not None and live != PWM_ENABLE_MANUAL:
                native = live
            else:
                native = saved_native_enable
            if native is None:
                log.warning(
                    "%s: native pwm_enable mode unknown (channel already in manual "
                    "mode, nothing saved); reverting will run it at full speed. "
                    "Reboot once so the daemon can record the BIOS mode.",
                    label,
                )
            # By hwmon convention pwmN drives the fan whose tach is fanN_input.
            tach_path = entry / f"fan{cfg.pwm}_input"
            return cls(
                pwm_path=pwm_path,
                enable_path=enable_path,
                min_duty_pct=cfg.min_duty_pct,
                label=label,
                tach_path=tach_path if tach_path.is_file() else None,
                native_enable=native,
            )
        raise OutputWriteError(
            f"no hwmon_name {cfg.hwmon_name!r} found under {hwmon_root}"
        )

    def write(self, duty_pct: int) -> None:
        if 0 < duty_pct < self._min_duty_pct:
            duty_pct = self._min_duty_pct
        raw = round(duty_pct / 100 * PWM_MAX)
        try:
            self._enable_path.write_text(f"{PWM_ENABLE_MANUAL}\n")
            self._pwm_path.write_text(f"{raw}\n")
        except OSError as e:
            raise OutputWriteError(f"writing {self._pwm_path}: {e}") from e

    def revert(self) -> None:
        """Restore the native mode; if it's unknown, fail loud with manual 100 %.

        Not enable=0 (full speed): the next startup would record 0 as native.
        """
        try:
            if self._native_enable is None:
                self._enable_path.write_text(f"{PWM_ENABLE_MANUAL}\n")
                self._pwm_path.write_text(f"{PWM_MAX}\n")
            else:
                self._enable_path.write_text(f"{self._native_enable}\n")
        except OSError as e:
            raise OutputWriteError(f"reverting {self._enable_path}: {e}") from e

    def describe(self) -> str:
        return self._label

    @property
    def native_enable(self) -> int | None:
        """The channel's pre-daemon pwmN_enable value, or None if unknown."""
        return self._native_enable

    def read_rpm(self) -> int | None:
        if self._tach_path is None:
            return None
        try:
            return int(self._tach_path.read_text().strip())
        except (OSError, ValueError):
            return None
