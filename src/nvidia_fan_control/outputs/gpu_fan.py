"""NVIDIA GPU fan output via NVML (pynvml)."""
from __future__ import annotations

from .base import Output, OutputWriteError


class GpuNvmlFanOutput(Output):
    def __init__(self, device_index: int = 0) -> None:
        import pynvml  # lazy

        try:
            pynvml.nvmlInit()
            self._handle = pynvml.nvmlDeviceGetHandleByIndex(device_index)
            self._fan_count = pynvml.nvmlDeviceGetNumFans(self._handle)
        except pynvml.NVMLError as e:
            raise OutputWriteError(f"NVML init failed for device {device_index}: {e}") from e

        if self._fan_count == 0:
            raise OutputWriteError(f"device {device_index} reports 0 fans")

        self._pynvml = pynvml
        self._device_index = device_index

    def write(self, duty_pct: int) -> None:
        try:
            for fan in range(self._fan_count):
                self._pynvml.nvmlDeviceSetFanSpeed_v2(self._handle, fan, int(duty_pct))
        except self._pynvml.NVMLError as e:
            raise OutputWriteError(f"NVML setFanSpeed_v2 failed: {e}") from e

    def revert(self) -> None:
        try:
            for fan in range(self._fan_count):
                self._pynvml.nvmlDeviceSetDefaultFanSpeed_v2(self._handle, fan)
        except self._pynvml.NVMLError as e:
            raise OutputWriteError(f"NVML setDefaultFanSpeed_v2 failed: {e}") from e

    def describe(self) -> str:
        return f"nvidia device {self._device_index} ({self._fan_count} fan(s))"
