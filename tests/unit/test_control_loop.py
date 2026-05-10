import pytest

from nvidia_fan_control.control_loop import ControlLoop, Mode


def _config():
    """Build a minimal valid Config for the loop without going through TOML."""
    from nvidia_fan_control.config import CaseFanOutput as CaseFanOutputCfg
    from nvidia_fan_control.config import Config

    return Config(
        poll_interval_seconds=1,
        log_level="info",
        cpu_sensor_path=None,
        gpu_device_index=0,
        gpu_fan_curve=[(40, 30), (60, 50), (75, 80), (85, 100)],
        cpu_case_curve=[(45, 20), (65, 50), (80, 90), (90, 100)],
        gpu_case_curve=[(50, 20), (65, 50), (78, 80), (85, 100)],
        case_fan_outputs=[CaseFanOutputCfg("nct6798", 2, 20)],
    )


def test_loop_writes_curve_outputs_in_curve_mode(
    fake_cpu_sensor, fake_gpu_sensor, fake_gpu_fan_output, fake_case_fan_output
):
    fake_cpu_sensor.set_default(65)  # cpu_case curve → 50
    fake_gpu_sensor.set_default(75)  # gpu_fan curve → 80, gpu_case curve → ~67

    loop = ControlLoop(
        config=_config(),
        cpu_sensor=fake_cpu_sensor,
        gpu_sensor=fake_gpu_sensor,
        gpu_fan_output=fake_gpu_fan_output,
        case_fan_outputs=[fake_case_fan_output],
    )

    loop.tick()

    assert fake_gpu_fan_output.writes == [80]
    # max(cpu_case(65)=50, gpu_case(75)=73) = 73
    assert fake_case_fan_output.writes == [73]


def test_loop_manual_mode_writes_fixed_pct_to_all(
    fake_cpu_sensor, fake_gpu_sensor, fake_gpu_fan_output, fake_case_fan_output
):
    loop = ControlLoop(
        config=_config(),
        cpu_sensor=fake_cpu_sensor,
        gpu_sensor=fake_gpu_sensor,
        gpu_fan_output=fake_gpu_fan_output,
        case_fan_outputs=[fake_case_fan_output],
    )

    loop.set_mode(Mode.manual(60))
    loop.tick()
    loop.tick()

    assert fake_gpu_fan_output.writes == [60, 60]
    assert fake_case_fan_output.writes == [60, 60]


def test_loop_auto_mode_calls_revert_once_then_skips(
    fake_cpu_sensor, fake_gpu_sensor, fake_gpu_fan_output, fake_case_fan_output
):
    loop = ControlLoop(
        config=_config(),
        cpu_sensor=fake_cpu_sensor,
        gpu_sensor=fake_gpu_sensor,
        gpu_fan_output=fake_gpu_fan_output,
        case_fan_outputs=[fake_case_fan_output],
    )

    loop.set_mode(Mode.auto())
    loop.tick()
    loop.tick()

    assert fake_gpu_fan_output.reverted is True
    assert fake_case_fan_output.reverted is True
    assert fake_gpu_fan_output.writes == []
    assert fake_case_fan_output.writes == []


def test_loop_cpu_sensor_failure_substitutes_90c(
    fake_cpu_sensor, fake_gpu_sensor, fake_gpu_fan_output, fake_case_fan_output
):
    fake_cpu_sensor.fail_for(99)
    fake_gpu_sensor.set_default(40)  # gpu_case(40) ≈ 20

    loop = ControlLoop(
        config=_config(),
        cpu_sensor=fake_cpu_sensor,
        gpu_sensor=fake_gpu_sensor,
        gpu_fan_output=fake_gpu_fan_output,
        case_fan_outputs=[fake_case_fan_output],
    )

    loop.tick()

    # cpu fail → cpu_temp treated as 90 → cpu_case(90) = 100
    # gpu_case(40) = 20
    # max = 100
    assert fake_case_fan_output.writes == [100]


def test_loop_gpu_sensor_failure_substitutes_90c(
    fake_cpu_sensor, fake_gpu_sensor, fake_gpu_fan_output, fake_case_fan_output
):
    fake_cpu_sensor.set_default(40)
    fake_gpu_sensor.fail_for(99)

    loop = ControlLoop(
        config=_config(),
        cpu_sensor=fake_cpu_sensor,
        gpu_sensor=fake_gpu_sensor,
        gpu_fan_output=fake_gpu_fan_output,
        case_fan_outputs=[fake_case_fan_output],
    )

    loop.tick()

    # gpu fail → gpu_temp treated as 90 → gpu_fan(90) = 100, gpu_case(90) = 100
    # cpu_case(40) = 20
    assert fake_gpu_fan_output.writes == [100]
    assert fake_case_fan_output.writes == [100]


def test_loop_garbage_temp_holds_last_good_then_fails_loud(
    fake_cpu_sensor, fake_gpu_sensor, fake_gpu_fan_output, fake_case_fan_output, monkeypatch
):
    """Out-of-range temps are held as last-good for 30 wall seconds, then escalate."""
    import nvidia_fan_control.control_loop as cl

    now = [0.0]
    monkeypatch.setattr(cl.time, "monotonic", lambda: now[0])

    fake_cpu_sensor.set_default(50)
    fake_gpu_sensor.set_default(45)

    loop = ControlLoop(
        config=_config(),
        cpu_sensor=fake_cpu_sensor,
        gpu_sensor=fake_gpu_sensor,
        gpu_fan_output=fake_gpu_fan_output,
        case_fan_outputs=[fake_case_fan_output],
    )

    loop.tick()  # primes last-good for both

    # Garbage GPU reading; should reuse last-good (45)
    fake_gpu_sensor.set_default(-1)
    loop.tick()
    # Same outputs as the first tick, since last-good held.
    assert fake_gpu_fan_output.writes[-1] == fake_gpu_fan_output.writes[0]

    # Advance > 30 s while garbage continues; should escalate to 90 °C.
    now[0] = 31.0
    loop.tick()
    # gpu_temp now treated as 90 → gpu_fan = 100
    assert fake_gpu_fan_output.writes[-1] == 100


def test_loop_update_config_changes_live_curves(
    fake_cpu_sensor, fake_gpu_sensor, fake_gpu_fan_output, fake_case_fan_output
):
    """update_config() must change the curves the loop evaluates on its NEXT tick."""
    from nvidia_fan_control.config import CaseFanOutput as CaseFanOutputCfg
    from nvidia_fan_control.config import Config

    initial = _config()
    loop = ControlLoop(
        config=initial,
        cpu_sensor=fake_cpu_sensor,
        gpu_sensor=fake_gpu_sensor,
        gpu_fan_output=fake_gpu_fan_output,
        case_fan_outputs=[fake_case_fan_output],
    )

    fake_cpu_sensor.set_default(50)
    fake_gpu_sensor.set_default(60)
    loop.tick()
    initial_gpu_fan_write = fake_gpu_fan_output.writes[-1]

    # Swap to a config whose gpu_fan curve gives a clearly different output at 60°C.
    swapped = Config(
        poll_interval_seconds=initial.poll_interval_seconds,
        log_level=initial.log_level,
        cpu_sensor_path=initial.cpu_sensor_path,
        gpu_device_index=initial.gpu_device_index,
        gpu_fan_curve=[(40, 100), (85, 100)],  # always 100%
        cpu_case_curve=initial.cpu_case_curve,
        gpu_case_curve=initial.gpu_case_curve,
        case_fan_outputs=initial.case_fan_outputs,
    )
    loop.update_config(swapped)
    loop.tick()

    assert fake_gpu_fan_output.writes[-1] == 100
    assert fake_gpu_fan_output.writes[-1] != initial_gpu_fan_write
