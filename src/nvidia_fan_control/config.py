"""TOML config loader and validator for the nvidia-fan-control daemon."""
from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib


class ConfigError(ValueError):
    """Raised on any config validation failure."""


@dataclass(frozen=True)
class CaseFanOutput:
    hwmon_name: str
    pwm: int
    min_duty_pct: int


@dataclass(frozen=True)
class ZeroRpmConfig:
    """Lets the case fans stop entirely while both chips are cool.

    Stop: CPU < cpu_stop_below_c AND GPU < gpu_stop_below_c for stop_after_seconds.
    Start: either chip >= its stop threshold + start_hysteresis_c for
    start_after_seconds, or immediately at cpu/gpu_start_now_c or on sensor
    failure. Restart writes max(kick_duty_pct, curve) for kick_seconds.
    """

    enabled: bool = False
    cpu_stop_below_c: int = 45
    gpu_stop_below_c: int = 50
    start_hysteresis_c: int = 5
    stop_after_seconds: int = 180
    start_after_seconds: int = 30
    cpu_start_now_c: int = 80
    gpu_start_now_c: int = 75
    kick_duty_pct: int = 50
    kick_seconds: int = 4


@dataclass(frozen=True)
class Config:
    poll_interval_seconds: int
    log_level: str
    cpu_sensor_path: str | None
    gpu_device_index: int
    gpu_fan_curve: tuple[tuple[int, int], ...]
    cpu_case_curve: tuple[tuple[int, int], ...]
    gpu_case_curve: tuple[tuple[int, int], ...]
    case_fan_outputs: tuple[CaseFanOutput, ...]
    zero_rpm: ZeroRpmConfig = ZeroRpmConfig()

    @classmethod
    def load(cls, path: Path) -> "Config":
        try:
            with open(path, "rb") as fh:
                raw = tomllib.load(fh)
        except tomllib.TOMLDecodeError as e:
            raise ConfigError(f"invalid TOML in {path}: {e}") from e

        daemon = raw.get("daemon", {})
        poll_raw = daemon.get("poll_interval_seconds", 2)
        if not isinstance(poll_raw, int) or isinstance(poll_raw, bool):
            raise ConfigError("daemon.poll_interval_seconds must be an integer")
        poll = poll_raw
        if poll < 1:
            raise ConfigError("daemon.poll_interval_seconds must be >= 1")
        if poll > 8:
            raise ConfigError(
                "daemon.poll_interval_seconds must be <= 8 "
                "(systemd watchdog fires at 10s; tick must complete with margin)"
            )

        log_level = str(daemon.get("log_level", "info"))
        if log_level not in {"debug", "info", "warn", "error"}:
            raise ConfigError(
                f"daemon.log_level must be one of debug/info/warn/error, got {log_level!r}"
            )

        cpu_sensor_path = raw.get("sensors", {}).get("cpu", {}).get("path")
        if cpu_sensor_path is not None and not isinstance(cpu_sensor_path, str):
            raise ConfigError("sensors.cpu.path must be a string")
        gpu_raw = raw.get("sensors", {}).get("gpu", {}).get("device_index", 0)
        if not isinstance(gpu_raw, int) or isinstance(gpu_raw, bool):
            raise ConfigError("sensors.gpu.device_index must be an integer")
        gpu_device_index = gpu_raw

        curves = raw.get("curves", {})
        gpu_fan = _validate_curve(curves, "gpu_fan")
        cpu_case = _validate_curve(curves, "cpu_case")
        gpu_case = _validate_curve(curves, "gpu_case")

        outputs = raw.get("outputs", {}).get("case_fans", [])
        if not outputs:
            raise ConfigError("at least one [[outputs.case_fans]] entry is required")
        case_fan_outputs = tuple(_validate_output(o, i) for i, o in enumerate(outputs))

        zero_rpm = _validate_zero_rpm(raw.get("zero_rpm", {}))

        return cls(
            poll_interval_seconds=poll,
            log_level=log_level,
            cpu_sensor_path=cpu_sensor_path,
            gpu_device_index=gpu_device_index,
            gpu_fan_curve=gpu_fan,
            cpu_case_curve=cpu_case,
            gpu_case_curve=gpu_case,
            case_fan_outputs=case_fan_outputs,
            zero_rpm=zero_rpm,
        )


def _validate_zero_rpm(raw: Any) -> ZeroRpmConfig:
    if not isinstance(raw, dict):
        raise ConfigError("[zero_rpm] must be a table")
    defaults = ZeroRpmConfig()

    enabled = raw.get("enabled", defaults.enabled)
    if not isinstance(enabled, bool):
        raise ConfigError("zero_rpm.enabled must be true or false")

    def int_in(key: str, lo: int, hi: int) -> int:
        value = raw.get(key, getattr(defaults, key))
        if not isinstance(value, int) or isinstance(value, bool) or not (lo <= value <= hi):
            raise ConfigError(f"zero_rpm.{key} must be an integer {lo}-{hi}, got {value!r}")
        return value

    z = ZeroRpmConfig(
        enabled=enabled,
        cpu_stop_below_c=int_in("cpu_stop_below_c", 0, 110),
        gpu_stop_below_c=int_in("gpu_stop_below_c", 0, 110),
        start_hysteresis_c=int_in("start_hysteresis_c", 0, 50),
        stop_after_seconds=int_in("stop_after_seconds", 0, 86400),
        start_after_seconds=int_in("start_after_seconds", 0, 3600),
        cpu_start_now_c=int_in("cpu_start_now_c", 0, 110),
        gpu_start_now_c=int_in("gpu_start_now_c", 0, 110),
        kick_duty_pct=int_in("kick_duty_pct", 1, 100),
        kick_seconds=int_in("kick_seconds", 0, 60),
    )

    for chip in ("cpu", "gpu"):
        start = getattr(z, f"{chip}_stop_below_c") + z.start_hysteresis_c
        start_now = getattr(z, f"{chip}_start_now_c")
        if start_now < start:
            raise ConfigError(
                f"zero_rpm.{chip}_start_now_c ({start_now}) must be >= "
                f"{chip}_stop_below_c + start_hysteresis_c ({start})"
            )
    return z


def _validate_curve(curves: dict[str, Any], name: str) -> tuple[tuple[int, int], ...]:
    raw = curves.get(name)
    if raw is None:
        raise ConfigError(f"curves.{name} is required")
    if not isinstance(raw, list) or len(raw) < 2:
        raise ConfigError(f"curves.{name} requires at least 2 anchors")

    anchors: list[tuple[int, int]] = []
    last_temp: int | None = None
    for i, pair in enumerate(raw):
        if not isinstance(pair, list) or len(pair) != 2:
            raise ConfigError(f"curves.{name}[{i}] must be [temp_c, duty_pct]")
        temp, duty = int(pair[0]), int(pair[1])
        if not (0 <= duty <= 100):
            raise ConfigError(
                f"curves.{name}[{i}] duty must be 0-100, got {duty}"
            )
        if last_temp is not None and temp <= last_temp:
            raise ConfigError(
                f"curves.{name} anchors must be strictly monotonic in temp_c "
                f"(anchor {i} has temp {temp} <= previous {last_temp})"
            )
        anchors.append((temp, duty))
        last_temp = temp
    return tuple(anchors)


def _validate_output(raw: Any, idx: int) -> CaseFanOutput:
    if not isinstance(raw, dict):
        raise ConfigError(f"outputs.case_fans[{idx}] must be a table")

    name = raw.get("hwmon_name")
    if not isinstance(name, str) or not name:
        raise ConfigError(f"outputs.case_fans[{idx}].hwmon_name is required")

    pwm = raw.get("pwm")
    if not isinstance(pwm, int) or isinstance(pwm, bool) or pwm < 1:
        raise ConfigError(f"outputs.case_fans[{idx}].pwm must be a positive int")

    min_duty = int(raw.get("min_duty_pct", 0))
    if not (0 <= min_duty <= 100):
        raise ConfigError(
            f"outputs.case_fans[{idx}].min_duty_pct must be 0-100, got {min_duty}"
        )

    return CaseFanOutput(hwmon_name=name, pwm=pwm, min_duty_pct=min_duty)
