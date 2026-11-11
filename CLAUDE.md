# nvidia-fan-control — Project Context

This file orients a new agent (or contributor) to this codebase.

- For the user-facing install / tune / troubleshoot guide, see `README.md`.
- For the design overview (three-curve model, fail-loud philosophy, IPC protocol, module map), see `ARCHITECTURE.md`.
- For tracked follow-ups (known cosmetic / tuning issues), see `TODO.md`.

---

## What this project is

A system-scope Python systemd daemon that controls **both** the NVIDIA GPU's onboard fan (via NVML / `pynvml`) and chassis case fans (via Linux hwmon PWM sysfs), driven by independent linear-interpolated temperature curves.

Anchoring design choices:

- **No X dependency.** Uses NVML + sysfs only. Runs before login, works under Wayland or headless. Coolbits is NOT required.
- **Independent curves with max-output combine.** Case-fan duty = `max(cpu_curve(cpu_temp), gpu_curve(gpu_temp))`. Each chip gets a curve tuned to its own thermal profile (a CPU at 70 °C is hot; a GPU at 70 °C is fine — single-curve approaches treat them the same and over-cool).
- **Fail-loud safety.** Sensor failures escalate to "treat chip as 90 °C" → maximum fan duty, with a 30 s last-good hold for transient blips. Rationale: protect collateral hardware (NVMe, DRAM, VRMs) and give an audible diagnostic when the daemon breaks.
- **Failsafe on every stop.** `ExecStopPost=` invokes a standalone Python script that reverts every controlled fan back to its native controller (BIOS for case fans, NVIDIA driver for GPU). Runs even on `kill -9` or watchdog timeout.
- **Single-process daemon.** One Python process owns everything. Tradeoff vs split processes: simpler mental model, atomic state, single config file, single log stream. Failure isolation is solved by `Restart=on-failure` + failsafe.

Full rationale for each of these is in `ARCHITECTURE.md`.

---

## Code layout

```
nvidiaFanControl/
├── CLAUDE.md                      ← this file
├── README.md                      ← user-facing install/tune/troubleshoot guide
├── ARCHITECTURE.md                ← design overview
├── TODO.md                        ← tracked follow-ups
├── pyproject.toml                 ← Python package metadata, console_scripts, pytest config
├── install.sh                     ← system installer (creates venv at /opt, systemd unit, group)
├── uninstall.sh                   ← removes everything, runs failsafe first
├── src/nvidia_fan_control/
│   ├── __main__.py                ← daemon entry: wires sensors+outputs+loop+IPC, signals, sd_notify
│   ├── cli.py                     ← nvfanctl client (argparse + Unix-socket text protocol)
│   ├── config.py                  ← TOML loader + validation, frozen dataclasses (Config, CaseFanOutput)
│   ├── control_loop.py            ← ControlLoop.tick(), Mode state machine, _SensorState (last-good 30s hold), _ZeroRpm (case-fan stop/kick gate)
│   ├── curve.py                   ← pure linear interpolation between (temp, duty) anchors
│   ├── failsafe.py                ← standalone revert-all-fans, run by ExecStopPost; revert_case_fans() restores native modes for config ∪ saved channels
│   ├── ipc.py                     ← Unix-socket text protocol: STATUS / MODE / RELOAD
│   ├── sensors/
│   │   ├── base.py                ← Sensor ABC + SensorReadError
│   │   ├── cpu.py                 ← CpuHwmonSensor with auto-discovery
│   │   └── gpu.py                 ← GpuNvmlSensor (lazy pynvml import)
│   └── outputs/
│       ├── base.py                ← Output ABC + OutputWriteError, optional read_rpm() (default None)
│       ├── case_fan.py            ← CaseFanPwmOutput.from_config() (captures native pwm_enable), enable+pwm write, fanN_input read_rpm(), load/save_native_enables(), native_enable_key()/parse_native_enable_key()
│       └── gpu_fan.py             ← GpuNvmlFanOutput, multi-fan iteration
├── tests/
│   ├── conftest.py                ← FakeSensor, FakeOutput, 4 fixtures
│   ├── unit/                      ← 105 tests across all modules
│   └── integration/test_hardware.py  ← @hardware-marked, auto-skips without GPU
├── systemd/nvidia-fan-control.service
└── config/nvidia-fan-control.toml.example
```

---

## Architecture in 30 seconds

```
   ┌──────────────────────────────────────────┐
   │ /etc/nvidia-fan-control.toml             │
   │   poll_interval_seconds, log_level       │
   │   sensors.cpu (auto-discover or path)    │
   │   sensors.gpu (NVML device index)        │
   │   curves: gpu_fan, cpu_case, gpu_case    │
   │   outputs.case_fans[]                    │
   │   zero_rpm (optional case-fan stop)      │
   └──────────────────────────────────────────┘
                    │
                    ▼  Config.load()
   ┌──────────────────────────────────────────┐
   │ ControlLoop.tick() — every poll_interval │
   │   cpu_temp = CpuHwmonSensor.read()       │
   │   gpu_temp = GpuNvmlSensor.read()        │
   │   gpu_fan_pct  = interpolate(gpu_curve)  │
   │   case_fan_pct = max(                    │
   │      interpolate(cpu_case, cpu_temp),    │
   │      interpolate(gpu_case, gpu_temp))    │
   │   case_fan_pct = _ZeroRpm.step(...)      │
   │      (→ 0 when stopped, kick on restart) │
   │   gpu_fan_output.write(gpu_fan_pct)      │
   │   for cf in case_fans: cf.write(...)     │
   └──────────────────────────────────────────┘
                    ▲
                    │
   ┌──────────────────────────────────────────┐
   │ /run/nvidia-fan-control.sock (0o660,     │
   │    root:nvidia-fan-control)              │
   │   STATUS / MODE manual<pct>|auto|curve   │
   │   RELOAD                                 │
   │ ← nvfanctl client                        │
   │ ← SIGHUP (systemctl reload)              │
   └──────────────────────────────────────────┘
```

Threading: main thread runs the tick loop; IPC server runs in a daemon thread. A `threading.Lock` protects `loop.tick()` and config swaps so SIGHUP/RELOAD can't race a tick. SIGHUP sets a flag drained outside the lock to avoid signal-handler reentry deadlock.

---

## Hardware findings on the dev machine

The original dev machine: Pop!_OS, ASUS PRIME Z690-P WIFI D4, NCT6798 super-IO chip at `/sys/class/hwmon/hwmon5` (BIOS runs its headers in `pwmN_enable = 5`, SmartFan IV), RTX 3080 (2 fans, 30 % minimum), AIO CPU cooler, Intel i5-13600K (coretemp at hwmon4). Zero-RPM is disabled there: the only fan it could stop was fan1, a front intake, for no audible gain (`TODO.md` #3). fan1 is confirmed as a front intake; the rest of the channel → physical header mapping is inferred from RPMs, not verified (`TODO.md` #4).

| Channel | Tach at boot (BIOS) | Behavior under daemon control | Verdict |
|---|---|---|---|
| pwm1 / fan1 | 703 RPM | stalls at 20 % when running; starts from standstill at 35 %; stops at 0 % | front intake; floor 35 % (~400 RPM at idle) |
| pwm2 / fan2 | 783 RPM | spins fine at 20 %; does **not** stop at 0 % (built-in ~645 RPM minimum) | floor 20 %; zero-RPM can't stop it in PWM mode |
| pwm3 | (channel does not exist) | — | omitted from config |
| pwm4 / fan4 | 708 RPM | May sweep: only spun at 100 % duty (0 RPM at 80 %). Later under BIOS: 62 % duty → 785 RPM, tracking duty changes | **not in config** — May conclusion now doubtful; re-test pending (`TODO.md` #4) |
| pwm5, pwm7 | 0 RPM | — | unconnected |
| pwm6 / fan6 | 2216 RPM | left untouched | likely AIO pump or radiator fan; deliberately not in config |

CPU sensor auto-discovers as `coretemp` or `k10temp` depending on chip family. GPU is NVIDIA at NVML index 0 (2 fans).

These findings are specific to the dev machine. On a different motherboard or fan setup, expect to repeat the stall-threshold sweep documented in README's "Tune your fans" section.

---

## Known issues

For tracked follow-ups (cosmetic warnings, fan-tuning watch items), see `TODO.md` — that file is the single source of truth for known issues.

The items below are larger v1 scope cuts and design boundaries (not bugs to fix soon — judgment calls baked into the architecture):

| ID | Description | Location |
|---|---|---|
| 1 | **Hot-reload is partial.** `nvfanctl reload` / SIGHUP only updates curve definitions and `[zero_rpm]` settings. Per-output `min_duty_pct` and the `[[outputs.case_fans]]` list are built into `CaseFanPwmOutput` instances at startup and require full `systemctl restart` to refresh. Either rebuild outputs on reload (carefully — need to revert dropped outputs) or update the docs/log message to be explicit. | `__main__.py reload_config()`, `control_loop.py update_config()` |
| 2 | IPC `_handle()` has no recv-size limit. A misbehaving local client could hang the IPC thread (won't affect main fan control loop because it runs in a separate thread). Suggested fix: cap at 4096 bytes. | `ipc.py _handle()` |
| 3 | CPU sensor discovery failure produces a raw Python traceback to stderr instead of the cleaner `print(f"config error: {e}", file=sys.stderr); return 1` pattern used for config errors. Wrap `_build_loop()` with a sensor/output error catch. | `__main__.py main()` |
| 4 | `_safely_write()`'s "write fails → revert" double-failure log path is not unit-tested. `FakeOutput.reject_writes()` exists but isn't exercised by any control-loop test. | `tests/unit/test_control_loop.py` |
| 5 | No config `schema_version` field. Future breaking schema changes will produce confusing `ConfigError` messages instead of clean version-mismatch errors. | `config.py` |
| 6 | No fan-tach feedback loop. The daemon writes PWM open-loop and doesn't notice if a fan is at 100 % PWM but 0 RPM (mechanical failure). The only tach read is `Output.read_rpm()`, checked once after a zero-RPM kick-start (log-only warning). Continuous `fanN_input` monitoring would let it warn/escalate on stuck fans. Not in v1. | `outputs/case_fan.py`, `control_loop.py _warn_on_stalled_case_fans()` |
| 7 | Manual mode is all-or-nothing (`MODE manual 60` writes to GPU + every case fan). The IPC protocol has room to extend (`MODE manual gpu 80`) without breaking compatibility, but no v1 use case demanded it. | `ipc.py _handle_mode()`, `control_loop.py Mode` |
| 8 | No Prometheus / HTTP metrics endpoint. STATUS over IPC returns JSON parseable by a monitor, but there's no scrape endpoint. Worth revisiting if you want Grafana visibility. | new module |

---

## Conventions used

- **TDD discipline.** Every implementation task started with a failing test, then minimal implementation. Verified RED → GREEN explicitly. All commits keep the test suite at 100 % green. The control_loop test using `monkeypatch` on `time.monotonic` is the trickiest example.
- **Atomic commits.** One logical change per commit. Commit messages follow conventional-commit style: `feat(scope):`, `fix(scope):`, `docs:`, `chore:`.
- **Fail-loud safety philosophy.** Every error path resolves toward more cooling. Specifically: sensor read failure → 90 °C substitute, garbage temp → 30 s last-good then 90 °C, output write failure → revert that output and skip it. Never sleep a fan as a recovery action. Zero-RPM stopping is a normal-operation choice, never a recovery action: any sensor failure (`_SensorState.failed`) ends a stop on the same tick.
- **Revert restores the native `pwm_enable`, never a hardcoded mode.** Automatic modes (2+) are chip-specific; on the dev board `2` is an unconfigured thermal-cruise mode (pwm1 → 100 %, pwm2 → 0 %) while the BIOS uses `5`. The daemon records every channel it controls, with its mode (or `null` if unknown), at startup, *before* the first write, in `/var/lib/nvidia-fan-control/pwm_enable.json`; the failsafe reverts every channel in that file **plus** every configured one — the config may have been edited (a fan removed) before the restart, so it alone can't say what the stopping daemon controlled. Unknown mode → revert is manual 100 % (not `0`, which the next startup would record as native).
- **Output / Sensor abstractions.** ABCs let the control loop be tested against `FakeSensor` / `FakeOutput` without touching real hardware. Real implementations only run in integration tests or production. The fakes in `tests/conftest.py` script readings, schedule failures, and record writes for assertion.
- **No X11 / Coolbits dependency.** A central design choice. Reverting it would mean re-introducing `nvidia-settings`, X session detection, etc. — don't.
- **NVML init/shutdown is process-lifetime.** Both `GpuNvmlSensor.__init__` and `GpuNvmlFanOutput.__init__` call `nvmlInit()` (NVML's ref-counted, so the second call is harmless). Neither calls `nvmlShutdown()`. Process exit cleans up. The failsafe script also calls `nvmlInit` and exits without `nvmlShutdown` — same reasoning.
- **Configs are dataclasses with `frozen=True`.** Curves are stored as tuples (not lists) to prevent in-place mutation.

---

## Quick verification commands

```bash
# Run full test suite (any machine; hardware test auto-skips without GPU)
.venv/bin/pytest -q

# After install.sh has run on the target machine:
systemctl status nvidia-fan-control
journalctl -u nvidia-fan-control -f

# Live status (without sudo):
nvfanctl status                                # if logged in after group add
sg nvidia-fan-control -c "nvfanctl status"     # before next login

# Tune curves without touching hardware:
sudo /opt/nvidia-fan-control/venv/bin/nvidia-fan-control \
     --config /etc/nvidia-fan-control.toml --dry-run

# Manual recovery — revert all fans to native controllers:
sudo /usr/local/libexec/nvidia-fan-control-failsafe
```
