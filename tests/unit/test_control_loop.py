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


# ── zero-RPM (case fans stop while cool) ──
#
# Hand-derived curve values used below (curves from _config()):
#   cpu_case(34) = 20   cpu_case(55) = 35   cpu_case(90) = 100
#   gpu_case(40) = 20   gpu_case(76) = 75   gpu_fan(40) = 30

import dataclasses

from nvidia_fan_control.config import ZeroRpmConfig


def _zr_config(**overrides):
    zr = ZeroRpmConfig(
        enabled=True,
        cpu_stop_below_c=45,
        gpu_stop_below_c=50,
        start_hysteresis_c=5,
        stop_after_seconds=180,
        start_after_seconds=30,
        cpu_start_now_c=80,
        gpu_start_now_c=75,
        kick_duty_pct=50,
        kick_seconds=4,
    )
    return dataclasses.replace(_config(), zero_rpm=dataclasses.replace(zr, **overrides))


@pytest.fixture
def clock(monkeypatch):
    import nvidia_fan_control.control_loop as cl

    now = [0.0]
    monkeypatch.setattr(cl.time, "monotonic", lambda: now[0])
    return now


def _loop(config, cpu, gpu, gpu_fan, case_fan):
    return ControlLoop(
        config=config,
        cpu_sensor=cpu,
        gpu_sensor=gpu,
        gpu_fan_output=gpu_fan,
        case_fan_outputs=[case_fan],
    )


def _tick_at(loop, clock, t):
    clock[0] = t
    loop.tick()


def _stopped_loop(clock, cpu, gpu, gpu_fan, case_fan, config=None):
    """Return a loop that has just stopped the case fans at t=180 (cool since t=0)."""
    cpu.set_default(34)
    gpu.set_default(40)
    loop = _loop(config or _zr_config(), cpu, gpu, gpu_fan, case_fan)
    _tick_at(loop, clock, 0)
    _tick_at(loop, clock, 180)
    assert case_fan.writes[-1] == 0
    return loop


def test_zero_rpm_stops_case_fans_after_cool_for_stop_after_seconds(
    clock, fake_cpu_sensor, fake_gpu_sensor, fake_gpu_fan_output, fake_case_fan_output
):
    fake_cpu_sensor.set_default(34)
    fake_gpu_sensor.set_default(40)
    loop = _loop(_zr_config(), fake_cpu_sensor, fake_gpu_sensor,
                 fake_gpu_fan_output, fake_case_fan_output)

    _tick_at(loop, clock, 0)
    _tick_at(loop, clock, 178)
    _tick_at(loop, clock, 180)
    _tick_at(loop, clock, 182)

    assert fake_case_fan_output.writes == [20, 20, 0, 0]
    # GPU fan is not part of zero-RPM; it keeps following its curve.
    assert fake_gpu_fan_output.writes == [30, 30, 30, 30]


def test_zero_rpm_cool_timer_restarts_when_a_chip_warms_up(
    clock, fake_cpu_sensor, fake_gpu_sensor, fake_gpu_fan_output, fake_case_fan_output
):
    fake_cpu_sensor.set_default(34)
    fake_gpu_sensor.set_default(40)
    loop = _loop(_zr_config(), fake_cpu_sensor, fake_gpu_sensor,
                 fake_gpu_fan_output, fake_case_fan_output)

    _tick_at(loop, clock, 0)
    fake_gpu_sensor.set_default(50)  # at (not below) gpu_stop_below_c → not cool
    _tick_at(loop, clock, 100)
    fake_gpu_sensor.set_default(40)
    _tick_at(loop, clock, 102)       # cool again; 3-minute timer restarts here
    _tick_at(loop, clock, 280)
    _tick_at(loop, clock, 282)

    assert fake_case_fan_output.writes == [20, 20, 20, 20, 0]


def test_zero_rpm_ignores_short_spike_while_stopped(
    clock, fake_cpu_sensor, fake_gpu_sensor, fake_gpu_fan_output, fake_case_fan_output
):
    loop = _stopped_loop(clock, fake_cpu_sensor, fake_gpu_sensor,
                         fake_gpu_fan_output, fake_case_fan_output)

    fake_cpu_sensor.set_default(70)  # warm, but below cpu_start_now_c
    _tick_at(loop, clock, 200)
    _tick_at(loop, clock, 228)
    fake_cpu_sensor.set_default(34)
    _tick_at(loop, clock, 230)
    fake_cpu_sensor.set_default(70)  # second spike: its 30 s window starts over
    _tick_at(loop, clock, 232)
    _tick_at(loop, clock, 260)

    assert fake_case_fan_output.writes[-5:] == [0, 0, 0, 0, 0]


def test_zero_rpm_restarts_after_warm_for_start_after_seconds_with_kick(
    clock, fake_cpu_sensor, fake_gpu_sensor, fake_gpu_fan_output, fake_case_fan_output
):
    loop = _stopped_loop(clock, fake_cpu_sensor, fake_gpu_sensor,
                         fake_gpu_fan_output, fake_case_fan_output)

    fake_cpu_sensor.set_default(55)  # >= 45 + 5
    _tick_at(loop, clock, 200)
    _tick_at(loop, clock, 228)
    _tick_at(loop, clock, 230)  # warm for 30 s → kick at 50 %
    _tick_at(loop, clock, 232)  # still inside the 4 s kick
    _tick_at(loop, clock, 234)  # kick over → curve value

    assert fake_case_fan_output.writes[-5:] == [0, 0, 50, 50, 35]


def test_zero_rpm_starts_immediately_when_hot_and_kick_never_lowers_curve(
    clock, fake_cpu_sensor, fake_gpu_sensor, fake_gpu_fan_output, fake_case_fan_output
):
    loop = _stopped_loop(clock, fake_cpu_sensor, fake_gpu_sensor,
                         fake_gpu_fan_output, fake_case_fan_output)

    fake_gpu_sensor.set_default(76)  # >= gpu_start_now_c
    _tick_at(loop, clock, 200)

    # Starts on the very first hot tick; curve (75) is above the kick (50).
    assert fake_case_fan_output.writes[-1] == 75


def test_zero_rpm_sensor_failure_starts_immediately(
    clock, fake_cpu_sensor, fake_gpu_sensor, fake_gpu_fan_output, fake_case_fan_output
):
    # Start-now thresholds above the 90 °C failure substitute, so only the
    # failure itself can trigger the immediate start.
    cfg = _zr_config(cpu_start_now_c=110, gpu_start_now_c=110)
    loop = _stopped_loop(clock, fake_cpu_sensor, fake_gpu_sensor,
                         fake_gpu_fan_output, fake_case_fan_output, config=cfg)

    fake_cpu_sensor.fail_for(99)
    _tick_at(loop, clock, 200)  # inside 30 s last-good hold → still 34 °C
    _tick_at(loop, clock, 231)  # hold expired → failure → start now

    assert fake_case_fan_output.writes[-2:] == [0, 100]


def test_zero_rpm_between_stop_and_start_thresholds_stays_stopped(
    clock, fake_cpu_sensor, fake_gpu_sensor, fake_gpu_fan_output, fake_case_fan_output
):
    loop = _stopped_loop(clock, fake_cpu_sensor, fake_gpu_sensor,
                         fake_gpu_fan_output, fake_case_fan_output)

    fake_cpu_sensor.set_default(49)  # not cool (>= 45) but not warm (< 50)
    for t in range(200, 1400, 100):
        _tick_at(loop, clock, t)

    assert set(fake_case_fan_output.writes[2:]) == {0}


def test_zero_rpm_disabled_never_stops(
    clock, fake_cpu_sensor, fake_gpu_sensor, fake_gpu_fan_output, fake_case_fan_output
):
    fake_cpu_sensor.set_default(34)
    fake_gpu_sensor.set_default(40)
    loop = _loop(_config(), fake_cpu_sensor, fake_gpu_sensor,
                 fake_gpu_fan_output, fake_case_fan_output)

    for t in range(0, 3600, 600):
        _tick_at(loop, clock, t)

    assert set(fake_case_fan_output.writes) == {20}


def test_zero_rpm_disabled_by_reload_while_stopped_restarts_with_kick(
    clock, fake_cpu_sensor, fake_gpu_sensor, fake_gpu_fan_output, fake_case_fan_output
):
    loop = _stopped_loop(clock, fake_cpu_sensor, fake_gpu_sensor,
                         fake_gpu_fan_output, fake_case_fan_output)

    loop.update_config(_config())  # zero-RPM disabled
    _tick_at(loop, clock, 200)
    _tick_at(loop, clock, 204)

    assert fake_case_fan_output.writes[-2:] == [50, 20]


def test_zero_rpm_mode_change_discards_stopped_state(
    clock, fake_cpu_sensor, fake_gpu_sensor, fake_gpu_fan_output, fake_case_fan_output
):
    loop = _stopped_loop(clock, fake_cpu_sensor, fake_gpu_sensor,
                         fake_gpu_fan_output, fake_case_fan_output)

    loop.set_mode(Mode.manual(60))
    _tick_at(loop, clock, 200)
    loop.set_mode(Mode.curve())
    _tick_at(loop, clock, 202)

    # Fans were spinning at 60 % in manual; curve mode resumes running, not stopped.
    assert fake_case_fan_output.writes[-2:] == [60, 20]


def test_zero_rpm_status_reports_case_fan_state(
    clock, fake_cpu_sensor, fake_gpu_sensor, fake_gpu_fan_output, fake_case_fan_output
):
    loop = _stopped_loop(clock, fake_cpu_sensor, fake_gpu_sensor,
                         fake_gpu_fan_output, fake_case_fan_output)
    _tick_at(loop, clock, 900)
    s = loop.status()
    assert s["case_fan"] == 0
    assert s["case_fan_state"] == "stopped"
    assert s["case_fan_state_seconds"] == 720  # stopped at t=180
    assert s["cpu_case"] == 20 and s["gpu_case"] == 20

    fake_gpu_sensor.set_default(76)
    _tick_at(loop, clock, 902)
    s = loop.status()
    assert s["case_fan_state"] == "kick-start"
    assert s["case_fan"] == 75

    _tick_at(loop, clock, 906)
    assert loop.status()["case_fan_state"] == "running"


def _kick_and_finish(loop, clock, gpu):
    gpu.set_default(76)          # hot → immediate kick at t=200
    _tick_at(loop, clock, 200)
    _tick_at(loop, clock, 204)   # kick over


def test_zero_rpm_warns_when_case_fan_reads_zero_rpm_after_kick(
    clock, caplog, fake_cpu_sensor, fake_gpu_sensor, fake_gpu_fan_output, fake_case_fan_output
):
    loop = _stopped_loop(clock, fake_cpu_sensor, fake_gpu_sensor,
                         fake_gpu_fan_output, fake_case_fan_output)
    fake_case_fan_output.rpm = 0

    _kick_and_finish(loop, clock, fake_gpu_sensor)

    warnings = [r for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1
    assert "fake-case-fan" in warnings[0].getMessage()
    assert "0 RPM" in warnings[0].getMessage()


@pytest.mark.parametrize("rpm", [645, None])
def test_zero_rpm_no_warning_when_fan_spins_or_has_no_tach(
    clock, caplog, rpm, fake_cpu_sensor, fake_gpu_sensor, fake_gpu_fan_output, fake_case_fan_output
):
    loop = _stopped_loop(clock, fake_cpu_sensor, fake_gpu_sensor,
                         fake_gpu_fan_output, fake_case_fan_output)
    fake_case_fan_output.rpm = rpm

    _kick_and_finish(loop, clock, fake_gpu_sensor)

    assert [r for r in caplog.records if r.levelname == "WARNING"] == []
