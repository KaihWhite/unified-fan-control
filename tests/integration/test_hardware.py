"""Hardware-required smoke tests. Skipped automatically when prereqs missing."""
from __future__ import annotations

import pytest


@pytest.mark.hardware
def test_gpu_sensor_reads_real_temperature():
    pynvml = pytest.importorskip("pynvml")
    try:
        pynvml.nvmlInit()
        pynvml.nvmlDeviceGetHandleByIndex(0)
    except pynvml.NVMLError:
        pytest.skip("no NVIDIA GPU visible to NVML")
    finally:
        try:
            pynvml.nvmlShutdown()
        except Exception:
            pass

    from nvidia_fan_control.sensors.gpu import GpuNvmlSensor

    s = GpuNvmlSensor(device_index=0)
    temp = s.read()
    assert 0 < temp < 110, f"unrealistic GPU temp: {temp}"
