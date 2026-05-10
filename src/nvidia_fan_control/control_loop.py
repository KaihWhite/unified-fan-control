"""The main control loop and mode state machine."""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from enum import Enum
from typing import Sequence

from .config import Config
from .curve import interpolate
from .outputs.base import Output, OutputWriteError
from .sensors.base import Sensor, SensorReadError


log = logging.getLogger(__name__)

# Sensor sanity range.
TEMP_MIN_C = 0.0
TEMP_MAX_C = 110.0
# Treat the chip as scary-hot if a sensor is fully unreadable.
SENSOR_FAIL_TEMP_C = 90.0
# How long to keep using last-good when readings are garbage.
LAST_GOOD_HOLD_SECONDS = 30.0


class _ModeKind(Enum):
    CURVE = "curve"
    MANUAL = "manual"
    AUTO = "auto"


@dataclass(frozen=True)
class Mode:
    kind: _ModeKind
    manual_pct: int = 0

    @classmethod
    def curve(cls) -> "Mode":
        return cls(_ModeKind.CURVE)

    @classmethod
    def manual(cls, pct: int) -> "Mode":
        if not (0 <= pct <= 100):
            raise ValueError(f"manual pct must be 0-100, got {pct}")
        return cls(_ModeKind.MANUAL, pct)

    @classmethod
    def auto(cls) -> "Mode":
        return cls(_ModeKind.AUTO)


class _SensorState:
    """Tracks last-good reading and time of last bad reading per sensor."""

    def __init__(self, sensor: Sensor) -> None:
        self._sensor = sensor
        self._last_good: float | None = None
        self._first_bad_at: float | None = None

    def read(self, now: float) -> float:
        try:
            value = self._sensor.read()
        except SensorReadError as e:
            log.warning("sensor %s read failed: %s", self._sensor.describe(), e)
            return self._fallback(now)

        if not (TEMP_MIN_C <= value <= TEMP_MAX_C):
            log.warning(
                "sensor %s out-of-range reading: %s°C", self._sensor.describe(), value
            )
            return self._fallback(now)

        self._last_good = value
        self._first_bad_at = None
        return value

    def _fallback(self, now: float) -> float:
        if self._first_bad_at is None:
            self._first_bad_at = now
        if (
            self._last_good is not None
            and (now - self._first_bad_at) < LAST_GOOD_HOLD_SECONDS
        ):
            return self._last_good
        return SENSOR_FAIL_TEMP_C


class ControlLoop:
    def __init__(
        self,
        config: Config,
        cpu_sensor: Sensor,
        gpu_sensor: Sensor,
        gpu_fan_output: Output,
        case_fan_outputs: Sequence[Output],
    ) -> None:
        self._config = config
        self._cpu_state = _SensorState(cpu_sensor)
        self._gpu_state = _SensorState(gpu_sensor)
        self._gpu_fan = gpu_fan_output
        self._case_fans: list[Output] = list(case_fan_outputs)
        self._mode = Mode.curve()
        self._last_status: dict[str, object] = {}
        self._auto_reverted = False

    def set_mode(self, mode: Mode) -> None:
        if mode.kind != _ModeKind.AUTO:
            self._auto_reverted = False
        self._mode = mode

    def update_config(self, config: Config) -> None:
        """Hot-reload curves and other config-driven behavior. Sensor/output topology is fixed at construction."""
        self._config = config

    def get_mode(self) -> Mode:
        return self._mode

    def status(self) -> dict[str, object]:
        return dict(self._last_status)

    def tick(self) -> None:
        now = time.monotonic()
        cpu_temp = self._cpu_state.read(now)
        gpu_temp = self._gpu_state.read(now)

        if self._mode.kind == _ModeKind.AUTO:
            if not self._auto_reverted:
                self._safely_revert()
                self._auto_reverted = True
            self._record_status(cpu_temp, gpu_temp, mode="auto")
            return

        if self._mode.kind == _ModeKind.MANUAL:
            duty = self._mode.manual_pct
            self._safely_write(self._gpu_fan, duty)
            for f in self._case_fans:
                self._safely_write(f, duty)
            self._record_status(
                cpu_temp, gpu_temp, mode="manual", gpu_fan=duty, case_fan=duty
            )
            return

        # curve mode
        gpu_fan_duty = interpolate(self._config.gpu_fan_curve, gpu_temp)
        cpu_case_duty = interpolate(self._config.cpu_case_curve, cpu_temp)
        gpu_case_duty = interpolate(self._config.gpu_case_curve, gpu_temp)
        case_fan_duty = max(cpu_case_duty, gpu_case_duty)

        self._safely_write(self._gpu_fan, gpu_fan_duty)
        for f in self._case_fans:
            self._safely_write(f, case_fan_duty)

        self._record_status(
            cpu_temp,
            gpu_temp,
            mode="curve",
            gpu_fan=gpu_fan_duty,
            case_fan=case_fan_duty,
            cpu_case=cpu_case_duty,
            gpu_case=gpu_case_duty,
        )

    def _safely_write(self, output: Output, duty: int) -> None:
        try:
            output.write(duty)
        except OutputWriteError as e:
            log.error("output %s write failed: %s; reverting", output.describe(), e)
            try:
                output.revert()
            except OutputWriteError as e2:
                log.error("output %s revert also failed: %s", output.describe(), e2)

    def _safely_revert(self) -> None:
        for o in [self._gpu_fan, *self._case_fans]:
            try:
                o.revert()
            except OutputWriteError as e:
                log.error("revert of %s failed: %s", o.describe(), e)

    def _record_status(self, cpu_temp: float, gpu_temp: float, **rest) -> None:
        self._last_status = {
            "cpu_temp_c": cpu_temp,
            "gpu_temp_c": gpu_temp,
            **rest,
        }
