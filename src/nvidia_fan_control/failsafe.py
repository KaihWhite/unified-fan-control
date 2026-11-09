"""Standalone failsafe: revert all configured outputs to their native controllers.

Invoked by systemd ExecStopPost= after every daemon stop, including crashes.
Also usable as a manual recovery tool: `python -m nvidia_fan_control.failsafe`.
"""
from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Sequence

from .config import CaseFanOutput as CaseFanOutputCfg
from .config import Config, ConfigError
from .outputs.case_fan import (
    NATIVE_ENABLE_PATH,
    CaseFanPwmOutput,
    load_native_enables,
    native_enable_key,
)
from .outputs.gpu_fan import GpuNvmlFanOutput


CONFIG_PATH = Path("/etc/nvidia-fan-control.toml")


def main() -> int:
    logging.basicConfig(level=logging.WARNING, format="failsafe: %(message)s")

    try:
        cfg = Config.load(CONFIG_PATH)
    except (FileNotFoundError, ConfigError) as e:
        logging.error("cannot load %s: %s", CONFIG_PATH, e)
        return 1

    # Revert case fans first (cheaper, safer if GPU revert fails).
    revert_case_fans(cfg.case_fan_outputs)

    # Revert GPU fan to driver-managed.
    try:
        gpu = GpuNvmlFanOutput(device_index=cfg.gpu_device_index)
        gpu.revert()
        logging.warning("reverted %s", gpu.describe())
    except Exception as e:
        logging.error("failed to revert GPU fan: %s", e)

    return 0


def revert_case_fans(
    out_cfgs: Sequence[CaseFanOutputCfg],
    hwmon_root: Path = Path("/sys/class/hwmon"),
    native_enable_path: Path = NATIVE_ENABLE_PATH,
) -> None:
    """Hand each case fan back to its native mode, as saved by the daemon at startup."""
    saved = load_native_enables(native_enable_path)
    for out_cfg in out_cfgs:
        try:
            out = CaseFanPwmOutput.from_config(
                out_cfg,
                hwmon_root=hwmon_root,
                saved_native_enable=saved.get(native_enable_key(out_cfg)),
            )
            out.revert()
            logging.warning("reverted %s", out.describe())
        except Exception as e:
            logging.error("failed to revert %s: %s", out_cfg.hwmon_name, e)


if __name__ == "__main__":
    sys.exit(main())
