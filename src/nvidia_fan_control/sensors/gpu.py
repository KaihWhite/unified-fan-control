"""NVIDIA GPU temperature sensor via NVML (pynvml)."""
from __future__ import annotations

from .base import Sensor, SensorReadError


class GpuNvmlSensor(Sensor):
    def __init__(self, device_index: int = 0) -> None:
        import pynvml  # imported lazily so unit tests don't need NVML

        try:
            pynvml.nvmlInit()
            self._handle = pynvml.nvmlDeviceGetHandleByIndex(device_index)
        except pynvml.NVMLError as e:
            raise SensorReadError(f"NVML init failed for device {device_index}: {e}") from e

        self._pynvml = pynvml
        self._device_index = device_index

    def read(self) -> float:
        try:
            return float(
                self._pynvml.nvmlDeviceGetTemperature(
                    self._handle, self._pynvml.NVML_TEMPERATURE_GPU
                )
            )
        except self._pynvml.NVMLError as e:
            raise SensorReadError(f"NVML temp read failed: {e}") from e

    def describe(self) -> str:
        return f"nvidia device {self._device_index}"
