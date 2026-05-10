"""Sensor abstraction. Implementations: hwmon CPU, NVML GPU, fakes for tests."""
from __future__ import annotations

from abc import ABC, abstractmethod


class SensorReadError(Exception):
    """Raised when a sensor cannot produce a current reading."""


class Sensor(ABC):
    """A temperature source. Returns degrees Celsius."""

    @abstractmethod
    def read(self) -> float:
        """Return current temp in °C, or raise SensorReadError."""

    @abstractmethod
    def describe(self) -> str:
        """Short human-readable identifier for status output and logging."""
