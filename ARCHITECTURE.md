# Architecture

This document describes how `nvidia-fan-control` is built and the design choices behind it. For user-facing install / tune / troubleshoot guidance, see `README.md`. For agent / contributor onboarding context, see `CLAUDE.md`.

---

## Goals

- Control **both** the NVIDIA GPU's onboard fan and chassis case fans from a single coordinated process.
- Independently tunable curves per chip — recognize that "70 °C is hot for a CPU but fine for a GPU".
- Run **without an X server** — works under Wayland, headless, and before any user logs in.
- **Fail loud, fail safe** — every error path resolves toward more cooling, never less.
- One config file, one log stream, one mental model.

## Non-goals (v1)

- Multi-GPU per-device curves (single `device_index` in v1 schema).
- Per-output manual override (manual mode is all-or-nothing).
- Closed-loop tach feedback (open-loop PWM; the only tach read is a one-shot 0 RPM warning after a zero-RPM kick-start — see Known limitations in README).
- Prometheus / HTTP metrics endpoint (IPC `STATUS` returns parseable JSON; no first-class scrape).

---

## The three-curve model

The daemon evaluates three independent linear-interpolated temperature curves on every tick:

| Curve | Driven by | Affects |
|---|---|---|
| `gpu_fan` | GPU temperature | GPU's onboard fan (via NVML) |
| `cpu_case` | CPU temperature | Case fans (CPU's contribution) |
| `gpu_case` | GPU temperature | Case fans (GPU's contribution) |

Final case-fan duty is the **max** of the two case-curve outputs:

```
case_fan_duty = max(cpu_case(cpu_temp), gpu_case(gpu_temp))
```

This split is the central design choice. A single combined "system temp → case fan" curve forces you to pick a threshold that's a compromise between the two chips: too low and the CPU side over-cools the GPU; too high and the GPU side under-cools the CPU. Independent curves let each chip's contribution be tuned to its own thermal profile, and `max()` ensures the louder chip wins (you never under-cool the hotter chip in service of acoustics for the quieter one).

Each curve is a list of `(temp, duty)` anchors. Below the first anchor: returns first anchor's duty. Above the last anchor: returns last anchor's duty. Between anchors: linear interpolation. Anchors are stored as `tuple` (frozen) on the dataclass to prevent in-place mutation.

### Zero-RPM gate (optional)

When `[zero_rpm] enabled = true`, the case-fan duty passes through `_ZeroRpm` (in `control_loop.py`) before it is written. It's a three-state machine — `running`, `stopped`, `kick-start` — that only ever replaces the curve duty with 0 (stopped) or `max(kick_duty_pct, curve)` (kick-start):

```
running ──(cpu < cpu_stop AND gpu < gpu_stop, continuously stop_after_seconds)──▶ stopped
stopped ──(either chip ≥ stop + hysteresis, continuously start_after_seconds)──▶ kick-start
stopped ──(cpu ≥ cpu_start_now OR gpu ≥ gpu_start_now OR sensor failed OR disabled)──▶ kick-start  (same tick)
kick-start ──(kick_seconds elapsed)──▶ running   (one-shot read_rpm() check; warn on 0 RPM)
```

Design points:

- **Hysteresis + sustain timers, not a curve anchor at 0 %.** A `[T, 0]` anchor would toggle the fans every time a temperature crossed T, and frequent start/stop wears fans more than slow spinning. The gap between the stop and start thresholds, plus "continuously for N seconds" on both edges, is what makes stops long and restarts rare. Each timer resets as soon as its condition breaks.
- **Fail-loud still wins.** `_SensorState.failed` is true whenever a read resolves to the 90 °C substitute; a failure ends a stop on the same tick regardless of the start-now thresholds. Zero-RPM is a normal-operation choice, never a recovery action.
- **Disabling while stopped kick-starts.** A hot-reload that turns the feature off is handled as an immediate start, so a stopped fan never gets a sub-stall duty without a kick.
- **Mode changes reset the gate.** Leaving curve mode (manual/auto drove the fans meanwhile) and coming back starts in `running` with fresh timers.
- The GPU fan is not gated — it always follows `gpu_fan`.

---

## Single-process daemon

One Python process owns **everything**: sensor reads, curve evaluation, output writes, IPC, mode persistence, watchdog notifications.

The alternative considered was splitting GPU and case-fan control into separate processes (or one daemon per output type). That was rejected for v1 because:

- **Atomic state.** Mode changes (`auto` / `manual <pct>` / `curve`) take effect across all outputs simultaneously, with no per-output drift.
- **Single log stream + single config file** — easier to operate, easier to reason about.
- **Failure isolation is solved by `Restart=on-failure` + the failsafe** (see below). A crash in the GPU code path also affects case fans, but `ExecStopPost=` immediately reverts every output before systemd restarts the daemon.

Threading inside the process:

- **Main thread** runs the tick loop (`ControlLoop.tick()` every `poll_interval_seconds`).
- **IPC server** runs in a daemon thread, accepting connections on `/run/nvidia-fan-control.sock`.
- A `threading.Lock` protects `loop.tick()` and config swaps so a `RELOAD` over IPC (or a `SIGHUP`) cannot race a tick.
- `SIGHUP` sets a flag drained outside the lock — avoids signal-handler-reentry deadlock.

---

## Sensors and outputs as abstractions

All hardware access goes through small ABCs:

```
sensors/base.py       Sensor ABC, SensorReadError
sensors/cpu.py        CpuHwmonSensor (auto-discovers coretemp/k10temp/zenpower/cpu_thermal)
sensors/gpu.py        GpuNvmlSensor (lazy pynvml import)

outputs/base.py       Output ABC (+ optional read_rpm(), default None), OutputWriteError
outputs/case_fan.py   CaseFanPwmOutput (writes pwmN + pwmN_enable; captures the native pwmN_enable at
                      construction for revert(); read_rpm() reads fanN_input); load/save_native_enables(),
                      native_enable_key()/parse_native_enable_key()
outputs/gpu_fan.py    GpuNvmlFanOutput (NVML fan control, multi-fan iteration)
```

The control loop is written entirely against these ABCs. `tests/conftest.py` provides `FakeSensor` and `FakeOutput` for unit testing — every test in `tests/unit/` exercises real control-loop logic against fakes, no hardware required. Real implementations only run in integration tests (`tests/integration/test_hardware.py`, marked `@hardware` and skipped without a GPU) and in production.

---

## Fail-loud safety philosophy

The daemon's central safety property: **every error path resolves toward more cooling.**

| Failure | Response |
|---|---|
| Sensor read raises | Hold last good reading for up to 30 seconds. After that, treat the chip as 90 °C. |
| Sensor returns garbage (NaN, out of range) | Same as above. |
| Output write raises | Revert that single output to its native controller (BIOS for case fans, NVIDIA driver for GPU); skip it on subsequent ticks. |
| Daemon crashes | systemd `ExecStopPost=` runs the failsafe, reverting every output. `Restart=on-failure` brings the daemon back within ~3-5 seconds. |
| Daemon hangs | systemd watchdog fires at 10 s without a `WATCHDOG=1` notification, kills the daemon. Failsafe runs on stop. Restart follows. |

### Why "fail loud" when chips have thermal throttling?

Modern silicon throttles around 95-100 °C (CPU) / 83-88 °C (NVIDIA GPU) and emergency-shuts at ~110 °C. The chip itself almost always survives. But:

1. **Collateral hardware** (NVMe SSDs, DRAM, VRMs, capacitors) doesn't have the same protection and ages faster at high case temps.
2. **Thermal cycling stress** — repeatedly riding the throttle threshold ages BGA solder, die-attach material, and packaging far faster than steady-state operation.
3. **Throttling is silent failure** — a quietly throttled GPU during a long render produces garbage performance with no audible signal. Loud fans are the user's primary diagnostic that the daemon broke.
4. **VRM thermal protection is firmware-dependent** and not always graceful.

The 30-second grace period in `_SensorState` covers transient hiccups (NVML blip, momentary hwmon error); escalation after that covers sustained problems where fail-loud is the right behavior.

---

## Failsafe is a separate, standalone script

`src/nvidia_fan_control/failsafe.py` is invoked by the systemd unit's `ExecStopPost=`. It:

1. Loads the same config the daemon was using.
2. For every channel in `/var/lib/nvidia-fan-control/pwm_enable.json` (what the stopping daemon controlled) plus every `[[outputs.case_fans]]` entry in the current config, restores the channel's native `pwm{N}_enable` mode (BIOS regains control with its own programmed curve). The config alone isn't enough: it may have been edited — a fan removed — before the restart that triggered the failsafe.
3. For the GPU, calls `nvmlDeviceSetDefaultFanSpeed_v2` (NVIDIA driver regains control).

It runs on **every** stop — clean exit, `SIGTERM`, `kill -9`, watchdog kill, uncaught exception. It is also safe to invoke manually as a recovery tool:

```
sudo /usr/local/libexec/nvidia-fan-control-failsafe
```

The script is intentionally standalone (its own `__main__`, not coupled to the daemon's process). That way, even if the daemon's main module is broken or partially imported, the failsafe still runs from the same venv and reverts hardware.

---

## IPC: Unix-socket text protocol

`/run/nvidia-fan-control.sock`, mode `0o660`, owned `root:nvidia-fan-control`. Members of the group can talk to it without `sudo`.

Three commands, one line each:

| Request | Response |
|---|---|
| `STATUS` | JSON: current mode, last temps, computed duties, case-fan state (`case_fan_state`: running / stopped / kick-start, `case_fan_state_seconds`) |
| `MODE manual <pct>` / `MODE auto` / `MODE curve` | `OK` or `ERR <message>` |
| `RELOAD` | `OK` or `ERR <message>` |

The `nvfanctl` CLI is a thin client — it just writes a request and pretty-prints the response. Adding a new operation means adding one handler in `ipc.py` and one subcommand in `cli.py`.

The socket protocol is intentionally text-line, not JSON-RPC or protobuf. Keeps debugging trivial (`nc -U /run/nvidia-fan-control.sock`) and avoids a serialization dependency.

---

## Mode persistence

`/var/lib/nvidia-fan-control/mode` stores the current mode (and manual duty, if applicable) as a single line of text. The daemon writes it on every mode transition and reads it at startup. A reboot in `manual 60` mode comes back up in `manual 60`.

`/var/lib/nvidia-fan-control/pwm_enable.json` lists **every case-fan channel the daemon controls** with its **native** `pwm_enable` mode, or `null` if unknown (e.g. `{"nct6798/pwm1": 5, "nct6798/pwm2": 5}`). The daemon captures the modes at startup, before its first write switches a channel to manual, and rewrites the file atomically, so it always describes the current run; the standalone failsafe reads it to hand each listed channel back to the BIOS (a `null` channel is run at full speed instead — see the README's Failsafe behavior section). A channel already in manual at startup keeps its saved value; a wrong mode is never written, only `null`.

---

## Configuration model

`Config` is a frozen dataclass loaded from TOML by `config.py`. Curves are stored as `tuple[tuple[float, int], ...]` (immutable). Validation runs at load time and raises `ConfigError` with a precise field path on any malformed input.

Hot-reload (`nvfanctl reload` or `SIGHUP`) re-reads the file and atomically swaps **curve definitions and `[zero_rpm]` settings** under the loop's lock. Per-output settings (`min_duty_pct`, the `[[outputs.case_fans]]` list itself, `hwmon_name`, `pwm` number) are baked into `CaseFanPwmOutput` instances at startup and require a full `systemctl restart` to refresh. This is documented as a known limitation in the README; rebuilding outputs on reload would need careful handling of orphan-output reverts and is deferred to a future revision.

---

## Module map

```
src/nvidia_fan_control/
├── __main__.py        Daemon entry: wires sensors+outputs+loop+IPC, signal handling, sd_notify
├── cli.py             nvfanctl client (argparse + Unix-socket text protocol)
├── config.py          TOML loader + validation, frozen dataclasses
├── control_loop.py    ControlLoop.tick(), Mode state machine, _SensorState (30s last-good hold), _ZeroRpm (case-fan stop/kick gate)
├── curve.py           Pure linear interpolation between (temp, duty) anchors
├── failsafe.py        Standalone revert-all-fans script (ExecStopPost target)
├── ipc.py             Unix-socket server, text protocol handlers
├── sensors/           Sensor ABC + CPU hwmon + GPU NVML implementations
└── outputs/           Output ABC + case-fan PWM + GPU NVML implementations
```

Tests under `tests/unit/` exercise every module against fakes; `tests/integration/test_hardware.py` validates real NVML access (skipped without a GPU).

---

## NVML lifecycle notes

Both `GpuNvmlSensor.__init__` and `GpuNvmlFanOutput.__init__` call `nvmlInit()`. NVML is reference-counted, so the second call is harmless. Neither calls `nvmlShutdown()` — process exit cleans up. The standalone failsafe script does the same. This is deliberate: each subsystem owns its own init, and process lifetime is the cleanup boundary.

---

## Why no X / Coolbits / nvidia-settings

NVML provides everything `nvidia-settings` does for fan control (`nvmlDeviceSetFanSpeed_v2`, `nvmlDeviceSetDefaultFanSpeed_v2`) on driver ≥ 525, with no X server, no Coolbits, no logged-in graphical session. The proprietary driver loads at boot independent of any display server. This means the daemon can run from `multi-user.target` and start cooling well before any user logs in — including under Wayland, on headless servers, or during boot.
