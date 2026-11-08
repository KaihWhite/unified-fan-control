"""Output abstraction. Implementations: hwmon PWM, NVML fan, fakes for tests."""
from __future__ import annotations

from abc import ABC, abstractmethod


class OutputWriteError(Exception):
    """Raised when an output cannot accept a write."""


class Output(ABC):
    """A fan controller. Accepts duty in [0, 100]."""

    @abstractmethod
    def write(self, duty_pct: int) -> None:
        """Set the fan to ``duty_pct`` (0–100). Raises OutputWriteError on failure."""

    @abstractmethod
    def revert(self) -> None:
        """Hand control back to the native controller (BIOS for case fans, driver for GPU)."""

    @abstractmethod
    def describe(self) -> str:
        """Short human-readable identifier for status output and logging."""

    def read_rpm(self) -> int | None:
        """Current tach reading in RPM, or None if this output has no readable tach."""
        return None
