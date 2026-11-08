"""Shared test fakes for sensors and outputs."""
from __future__ import annotations

from collections import deque

import pytest

from nvidia_fan_control.outputs.base import Output, OutputWriteError
from nvidia_fan_control.sensors.base import Sensor, SensorReadError


class FakeSensor(Sensor):
    """Sensor whose readings are scripted by the test."""

    def __init__(self, name: str = "fake") -> None:
        self._name = name
        self._values: deque[float] = deque()
        self._fail_for = 0
        self._default: float | None = 50.0

    def read(self) -> float:
        if self._fail_for > 0:
            self._fail_for -= 1
            raise SensorReadError(f"{self._name}: scripted failure")
        if self._values:
            return self._values.popleft()
        if self._default is None:
            raise SensorReadError(f"{self._name}: no scripted value")
        return self._default

    def describe(self) -> str:
        return self._name

    # ── test scripting helpers ──
    def set_default(self, value: float | None) -> None:
        self._default = value

    def push(self, *values: float) -> None:
        self._values.extend(values)

    def fail_for(self, n: int) -> None:
        self._fail_for = n


class FakeOutput(Output):
    """Output that records every write for assertion."""

    def __init__(self, name: str = "fake-output") -> None:
        self._name = name
        self.writes: list[int] = []
        self.reverted = False
        self._reject = False
        self.rpm: int | None = None  # tach reading returned by read_rpm()

    def write(self, duty_pct: int) -> None:
        if self._reject:
            raise OutputWriteError(f"{self._name}: scripted rejection")
        self.writes.append(duty_pct)

    def revert(self) -> None:
        self.reverted = True

    def describe(self) -> str:
        return self._name

    def read_rpm(self) -> int | None:
        return self.rpm

    def reject_writes(self) -> None:
        self._reject = True


@pytest.fixture
def fake_cpu_sensor() -> FakeSensor:
    return FakeSensor("fake-cpu")


@pytest.fixture
def fake_gpu_sensor() -> FakeSensor:
    return FakeSensor("fake-gpu")


@pytest.fixture
def fake_gpu_fan_output() -> FakeOutput:
    return FakeOutput("fake-gpu-fan")


@pytest.fixture
def fake_case_fan_output() -> FakeOutput:
    return FakeOutput("fake-case-fan")
