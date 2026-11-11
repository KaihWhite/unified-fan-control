# nvidiaFanControl

Unified GPU + case fan control daemon for Linux. Replaces opaque BIOS fan curves and X-dependent NVIDIA fan tools with a single Python systemd service that drives:

- The **NVIDIA GPU's onboard fan** via NVML (the same library `nvidia-smi` uses)
- **Chassis case fans** via Linux hwmon PWM (`/sys/class/hwmon/.../pwm*`)

…using independent linear-interpolated temperature curves, no X server required.

```
gpu_temp ─→ gpu_fan_curve ─→ GPU fan
                              (via NVML)

cpu_temp ─→ cpu_case_curve ─┐
                            ├─→ max() ─→ case fans
gpu_temp ─→ gpu_case_curve ─┘            (via hwmon PWM)
```

Each curve is independently tunable, so you can encode "70°C is hot for a CPU but fine for a GPU" without one chip's threshold pushing fans aggressively for the other.

---

## Table of contents

- [Why this exists](#why-this-exists)
- [How it works](#how-it-works)
- [Prerequisites](#prerequisites)
- [Install](#install)
- [Configure](#configure)
  - [Find your hardware](#find-your-hardware)
  - [Schema reference](#schema-reference)
- [Tune your fans](#tune-your-fans)
- [Zero-RPM case fans (optional)](#zero-rpm-case-fans-optional)
- [Use](#use)
- [Modes](#modes)
- [Restart vs reload](#restart-vs-reload)
- [Failsafe behavior](#failsafe-behavior)
- [Troubleshooting](#troubleshooting)
- [Logs](#logs)
- [Uninstall](#uninstall)
- [Development](#development)
- [Known limitations](#known-limitations)
- [Architecture](#architecture)

---

## Why this exists

Most NVIDIA Linux fan-control tooling drives the GPU via `nvidia-settings` over X11, which means:

- Coolbits must be enabled in `xorg.conf`
- Doesn't work under Wayland or headless
- Needs a user-scope systemd unit tied to a logged-in graphical session
- Doesn't touch case fans — so opening up the GPU fan curve still leaves chassis airflow on BIOS auto

This daemon takes a different approach: NVML for the GPU, hwmon PWM sysfs for case fans, no X server in the loop. It runs at boot before any user logs in, works under any display server (or none), and controls both GPU and case fans in one coordinated process with curves tuned to each chip's thermal profile.

---

## How it works

A single Python process is started by systemd at `multi-user.target`. Every 2 seconds (configurable via `poll_interval_seconds`):

1. Reads CPU temperature from auto-discovered hwmon (`coretemp`, `k10temp`, `zenpower`, `cpu_thermal`) — or an explicit path you set in config
2. Reads GPU temperature via `pynvml`
3. Evaluates three independent curves:
   - **GPU fan curve** (driven by GPU temp only)
   - **Case-fan CPU contribution curve** (driven by CPU temp)
   - **Case-fan GPU contribution curve** (driven by GPU temp)
4. Writes case-fan duty as `max(cpu_case_curve, gpu_case_curve)` to every configured PWM channel — or 0 % while the optional [zero-RPM mode](#zero-rpm-case-fans-optional) has them stopped
5. Writes GPU fan duty via `nvmlDeviceSetFanSpeed_v2`
6. Writes mode state to `/var/lib/nvidia-fan-control/mode` (so a restart preserves your last manual/auto/curve choice)
7. Notifies systemd's watchdog (`WATCHDOG=1`)

A small `nvfanctl` CLI talks to the daemon over a Unix socket at `/run/nvidia-fan-control.sock` for runtime control: switching modes, querying status, reloading config without a restart.

**Failsafe:** any time the daemon stops (clean exit, SIGTERM, SIGKILL, crash, or watchdog timeout), an `ExecStopPost=` script runs that reverts every controlled fan to its native controller — case fans back to BIOS auto, GPU fan back to driver-managed. You will never end up with a fan stuck at 0% RPM because the daemon died.

---

## Prerequisites

### Required hardware

- **NVIDIA GPU with proprietary driver ≥ 525** (for `nvmlDeviceSetFanSpeed_v2`). Open-source `nouveau` is not supported.
- **Case fans wired to motherboard PWM headers** exposed via hwmon (most desktop motherboards with NCT67xx, IT87xx, or ASUS-specific super-IO chips). Laptops and pre-built systems where the BIOS locks fan control will not work.

### Required system software

- Linux with **systemd** (Pop!_OS, Ubuntu 22.04+, Debian 12+, Fedora 36+, Arch, openSUSE, etc.)
- **Python ≥ 3.10**
- **`lm-sensors`** package (provides hwmon kernel module support and `pwmconfig`)
- **NVIDIA proprietary driver ≥ 525**, installed and loaded
- **Coolbits is NOT required** — the daemon uses NVML directly, not `nvidia-settings`.

The daemon's Python dependencies (`pynvml`, `tomli` on Python 3.10) are installed **automatically** by `install.sh` into an isolated venv at `/opt/nvidia-fan-control/venv`. You do not install them by hand.

### Install required packages

#### Pop!_OS / Ubuntu / Debian

```
sudo apt update
sudo apt install -y python3 python3-venv python3-pip lm-sensors
```

NVIDIA driver: Pop!_OS ships it by default. On Ubuntu/Debian:

```
sudo ubuntu-drivers autoinstall    # Ubuntu — picks the recommended driver
# or:
sudo apt install -y nvidia-driver-535   # specific version
```

Reboot after a fresh driver install.

#### Fedora / RHEL / Rocky

```
sudo dnf install -y python3 python3-pip lm_sensors
```

NVIDIA driver: install via [RPMFusion's `akmod-nvidia`](https://rpmfusion.org/Howto/NVIDIA) (RPMFusion repos must be enabled).

#### Arch / Manjaro / EndeavourOS

```
sudo pacman -S --needed python python-pip lm_sensors nvidia
```

(`nvidia` for the driver; substitute `nvidia-lts` if you're on the LTS kernel.)

#### openSUSE Tumbleweed / Leap

```
sudo zypper install -y python3 python3-pip sensors
```

NVIDIA driver: see openSUSE's [NVIDIA documentation](https://en.opensuse.org/SDB:NVIDIA_drivers).

### Pre-flight verification

Before running `install.sh`, confirm everything is in place by running this block:

```bash
echo "--- Python (need ≥ 3.10) ---"
python3 --version

echo "--- NVIDIA driver (need ≥ 525) ---"
nvidia-smi --query-gpu=driver_version --format=csv,noheader 2>/dev/null \
    || echo "FAIL: nvidia-smi not found or no GPU detected"

echo "--- lm-sensors ---"
sensors --version 2>/dev/null | head -1 || echo "FAIL: sensors command not found"

echo "--- hwmon PWM channels exposed ---"
ls /sys/class/hwmon/*/pwm[0-9] 2>/dev/null \
    || echo "FAIL: no hwmon PWM channels found — your motherboard may not expose them, or the relevant kernel module isn't loaded"

echo "--- systemd ---"
systemctl --version | head -1 || echo "FAIL: systemd not detected"

echo "--- hwmon chip names (for the [[outputs.case_fans]] hwmon_name field) ---"
for f in /sys/class/hwmon/*/name; do echo "  $f → $(cat "$f")"; done
```

Every line should print real output (not `FAIL:`). If anything fails, install the corresponding package per your distro section above.

If `hwmon PWM channels` is empty but `lm-sensors` is installed, you may need to load a kernel module (e.g., `sudo modprobe nct6775` for NCT67xx chips) and add it to `/etc/modules-load.d/` to persist across reboots. Run `sudo sensors-detect` and follow its prompts — it'll figure out which modules your hardware needs.

---

## Install

```
sudo ./install.sh
```

The installer:

1. Creates a self-contained Python venv at `/opt/nvidia-fan-control/venv` and installs the package there
2. Symlinks `nvidia-fan-control` and `nvfanctl` into `/usr/local/bin/`
3. Installs a `nvidia-fan-control-failsafe` wrapper at `/usr/local/libexec/`
4. Installs a starter config at `/etc/nvidia-fan-control.toml` (only if missing — preserves user edits across reinstalls)
5. Installs and enables the systemd unit at `/etc/systemd/system/nvidia-fan-control.service`
6. Creates a `nvidia-fan-control` system group; offers to add your user
7. Starts the service

After install, **log out and back in** for your group membership to take effect (or use `sg nvidia-fan-control -c "<cmd>"` in the meantime).

The starter config controls `nct6798/pwm2` and `pwm3` by default, which won't match your hardware. You'll need to edit `/etc/nvidia-fan-control.toml` immediately after install — see [Configure](#configure) below. If the channels in the default config don't exist on your board, the daemon will refuse to start with an `OutputWriteError` (correct behavior — it won't silently pretend to control fans that aren't there).

---

## Configure

Edit `/etc/nvidia-fan-control.toml` to match your hardware.

### Find your hardware

List your hwmon chips:

```
for f in /sys/class/hwmon/*/name; do echo "$f → $(cat "$f")"; done
```

The chip name (e.g., `nct6798`, `it8688`, `nct6776`) goes into `hwmon_name`.

List PWM channels on the chip you picked:

```
ls /sys/class/hwmon/<your-hwmon>/pwm[0-9] 2>/dev/null
```

Each `pwmN` file is a controllable channel. Match them to physical fan headers via your motherboard manual — or by running `pwmconfig` (interactive — it spins each fan in turn so you can identify which is which by ear).

Confirm fans report RPMs:

```
for f in /sys/class/hwmon/<your-hwmon>/fan*_input; do echo "$f = $(cat "$f") RPM"; done
```

Channels reading 0 RPM at boot are likely unconnected — don't bother controlling them. Channels reading >1500 RPM consistently are likely AIO pumps or radiator fans — leave those for the AIO controller.

### Schema reference

```toml
[daemon]
poll_interval_seconds = 2          # 1 ≤ N ≤ 8 (systemd watchdog fires at 10s)
log_level = "info"                 # debug | info | warn | error

[sensors.cpu]
# Optional explicit sysfs path. If omitted, the daemon walks
# /sys/class/hwmon/*/name and picks the first match against:
#   coretemp (Intel), k10temp / zenpower (AMD), cpu_thermal
# path = "/sys/class/hwmon/hwmon4/temp1_input"

[sensors.gpu]
device_index = 0                   # NVML device index (0 = first GPU)

[curves]
# Each curve is a list of [temp_c, duty_pct] anchor points.
# Anchors must be strictly increasing in temp_c. Duty is 0–100.
# Below the first anchor: returns first anchor's duty.
# Above the last anchor: returns last anchor's duty.
# Between anchors: linear interpolation.

gpu_fan = [
    [40,  30],
    [60,  50],
    [75,  80],
    [85, 100],
]

cpu_case = [
    [45,  20],
    [65,  50],
    [80,  90],
    [90, 100],
]

gpu_case = [
    [50,  20],
    [65,  50],
    [78,  80],
    [85, 100],
]

[[outputs.case_fans]]
hwmon_name   = "nct6798"   # match /sys/class/hwmon/*/name
pwm          = 1           # writes to pwm1 + pwm1_enable
min_duty_pct = 30          # if 0 < curve_output < min_duty_pct, clamp UP to min_duty_pct
                           # (0 stays 0 — truly off)

[[outputs.case_fans]]
hwmon_name   = "nct6798"
pwm          = 2
min_duty_pct = 20

[zero_rpm]                 # optional; whole section may be omitted (= disabled)
enabled             = false
cpu_stop_below_c    = 45   # stop when CPU < this AND GPU < gpu_stop_below_c ...
gpu_stop_below_c    = 50
stop_after_seconds  = 180  # ... continuously for this long
start_hysteresis_c  = 5    # restart when either chip >= its stop temp + this ...
start_after_seconds = 30   # ... continuously for this long (short spikes ignored)
cpu_start_now_c     = 80   # restart immediately at these temps (or on sensor failure)
gpu_start_now_c     = 75
kick_duty_pct       = 50   # on restart, run at max(kick, curve) ...
kick_seconds        = 4    # ... for this long, then follow the curve
```

After any edit, see [Restart vs reload](#restart-vs-reload) for whether you need `nvfanctl reload` (curves, `[zero_rpm]`) or `sudo systemctl restart nvidia-fan-control` (output topology / `min_duty_pct`).

---

## Tune your fans

Most chassis fans need 20–40% PWM duty to start spinning ("stall threshold"). Below their threshold they stay at 0 RPM regardless of what you tell them. The daemon's `min_duty_pct` clamps any curve output above zero up to the floor — but you have to know what the floor is for each fan.

### Step 1 — find each fan's stall threshold

Set the daemon to manual mode and step through duty values, reading fan RPMs at each step:

```bash
for duty in 40 60 80 100; do
    nvfanctl mode manual $duty
    sleep 5
    echo "=== $duty% ==="
    for f in /sys/class/hwmon/<your-hwmon>/fan*_input; do
        echo "  $f = $(cat "$f") RPM"
    done
done
nvfanctl mode curve   # back to normal
```

For each fan, find the lowest duty where it spins reliably. That's its stall threshold. Set `min_duty_pct` slightly above it (e.g., observed 40% → set 45% for margin).

**Note:** manual mode is all-or-nothing — every controlled fan AND the GPU fan get the same duty during the test. You'll hear them all ramp up. That's fine; it's just how `manual` works in v1.

### Step 2 — identify pump or radiator fans

If a fan reads 1500+ RPM at boot and stays high regardless of GPU/CPU load, it's almost certainly an AIO pump or a radiator fan controlled by the AIO itself. **Do not include these in `[[outputs.case_fans]]`** — let the AIO manage them.

### Step 3 — iterate on curves

The starter curves are conservative. After tuning min_duty for each fan, adjust the `cpu_case` and `gpu_case` curve shapes to match your acoustic preferences:

- **More aggressive** (cooler chips, louder fans): lower temp anchors, higher duty values
- **Quieter** (higher temps tolerated, less fan noise): higher temp anchors, lower duty values

Edit `/etc/nvidia-fan-control.toml`, run `nvfanctl reload`, and watch with `nvfanctl status` while running a load. The reported `cpu_case=`, `gpu_case=`, and `→ max=` values let you verify the curve evaluation matches your intent.

### Step 4 — verify with workload

Run something thermally interesting (a game, a compile, a render) and watch:

```
watch -n 1 'nvfanctl status'
```

Compare the duties the daemon picks against fan RPM and chip temperatures. Tune until you're happy.

---

## Zero-RPM case fans (optional)

On a machine that spends most of its day idle, the case fans can stop entirely while both chips are cool — fewer run-hours on the bearings, less dust pulled in, and silence. It's off by default; turn it on with `enabled = true` in `[zero_rpm]` (see [Schema reference](#schema-reference)) and `nvfanctl reload`. Only the `[[outputs.case_fans]]` channels are affected; the GPU fan keeps following `gpu_fan`, and unmanaged channels (AIO pump/radiator) are never touched.

All managed case fans stop and start together; there's no per-fan opt-out. Check where each managed fan sits before turning it on. If some of them can't stop (see the check below), you can end up with an intake stopped while the other fans keep spinning. The case then pulls air in through unfiltered gaps, which means more dust, not less. It also loses the front airflow over the GPU and drives, which matters most when the GPU stops its own fans at idle. If the only fan that would stop is an intake, leave zero-RPM off.

How it behaves, with the default thresholds:

- **Stop:** CPU < 45 °C **and** GPU < 50 °C for 3 minutes straight → case fans go to 0 %.
- **Restart:** either chip ≥ 5 °C above its stop temperature (CPU ≥ 50 °C, GPU ≥ 55 °C) for 30 seconds straight. A 10-second build spike doesn't count — the 30 s window starts over whenever temps drop back.
- **Restart immediately:** CPU ≥ 80 °C, GPU ≥ 75 °C, or any sensor failure (after the usual 30 s last-good hold). Fail-loud still wins.
- **In between:** temperatures between the stop and restart thresholds keep whatever state the fans are in. That gap is what stops the fans from flapping on and off.
- **Kick-start:** a stopped fan needs more push to start than a spinning one needs to keep going, so a restart runs the fans at `max(kick_duty_pct, curve)` for `kick_seconds` before returning to the curve and `min_duty_pct` floors. After the kick, the daemon reads each fan's `fanN_input` and logs a warning if one still reads 0 RPM.

Before relying on it, check on your hardware that each fan really stops at 0 % PWM (some PWM fans keep a minimum speed) and restarts from a standstill at `kick_duty_pct`:

```bash
nvfanctl mode manual 0;  sleep 10; cat /sys/class/hwmon/<your-hwmon>/fan{1,2}_input   # expect 0
nvfanctl mode manual 50; sleep 4;  cat /sys/class/hwmon/<your-hwmon>/fan{1,2}_input   # expect > 0
nvfanctl mode curve
```

(`manual 0` also asks the GPU fan for 0 %. Many NVIDIA cards have a 30 % floor, so expect `write failed ... reverting` log lines while the GPU fan is handed back to the driver — harmless for this check.)

While fans are stopped, also keep an eye on NVMe temperatures (`/sys/class/hwmon/*/temp*_input` for `nvme`) — with the case fans and a zero-RPM GPU both idle, case airflow comes only from the PSU and any AIO fans.

---

## Use

```
nvfanctl status                  # current temps and fan duties
nvfanctl mode curve              # use the configured curves (default at startup)
nvfanctl mode manual 60          # fix all fans at 60%
nvfanctl mode auto               # hand control back to driver / BIOS
nvfanctl reload                  # reload /etc/nvidia-fan-control.toml (curves + [zero_rpm])
```

The selected mode persists across daemon restarts (saved to `/var/lib/nvidia-fan-control/mode`).

If you're not in the `nvidia-fan-control` group yet, prefix commands with `sg nvidia-fan-control -c "..."` or use `sudo`.

Example `status` output:

```
$ nvfanctl status
mode:          curve
cpu temp:      52.0°C
gpu temp:      48.0°C
gpu fan:       35%
case fans:     35%  (cpu_case=30, gpu_case=35 → max=35)
```

With zero-RPM enabled, the case-fans line also shows when the fans are stopped or kick-starting (`max=` is always the curve value, not what's written):

```
case fans:     stopped for 12m  (cpu_case=20, gpu_case=20 → max=20)
case fans:     50% kick-start  (cpu_case=35, gpu_case=20 → max=35)
```

---

## Modes

### `curve` (default)

The daemon evaluates the three curves on every tick and writes the resulting duties. This is the default mode at startup and the one you'll use 99% of the time.

### `manual <pct>`

The daemon ignores curves and writes `<pct>` to **all** controlled outputs every tick (GPU fan AND every case-fan PWM channel get the same value). Useful for:

- Testing / tuning (see [Tune your fans](#tune-your-fans))
- Temporarily pinning a known speed (e.g., `manual 100` during a stress test)

The `<pct>` is persisted, so if you reboot while in manual mode, the daemon comes back up in manual mode at the same duty.

### `auto`

The daemon stops writing. On the first tick after entering `auto`, it calls `revert()` on every output:

- GPU fan: `nvmlDeviceSetDefaultFanSpeed_v2` → driver-managed curve resumes
- Case fans: restores each channel's native `pwm{N}_enable` mode (see [Failsafe behavior](#failsafe-behavior)) → BIOS-managed curve resumes

Subsequent ticks no-op until you switch to a different mode. Use this when you want to compare your daemon's behavior against the stock BIOS/driver curves, or to "let go" temporarily without uninstalling.

---

## Restart vs reload

This is a real distinction worth understanding:

| Action | `nvfanctl reload` (or `systemctl reload`) | `systemctl restart` |
|---|---|---|
| Edit a curve's anchors | ✓ | ✓ (also works) |
| Change `poll_interval_seconds` | ✓ | ✓ |
| Change anything in `[zero_rpm]` | ✓ (a stopped fan kick-starts if you disable it) | ✓ |
| Add a new `[[outputs.case_fans]]` entry | ✗ — won't take effect | ✓ required |
| Remove an `[[outputs.case_fans]]` entry | ✗ — daemon keeps writing the old channel | ✓ required (the failsafe runs on stop and returns the channel to BIOS — it reverts every channel the stopping daemon controlled, not just those still in the edited config) |
| Change a `min_duty_pct` | ✗ — old value frozen on the output instance | ✓ required |
| Change `hwmon_name` or `pwm` on an existing entry | ✗ | ✓ required |

**Reload only updates curve evaluation and `[zero_rpm]` behavior.** Output topology (which channels are managed, with what minimum duty) is built into in-memory `CaseFanPwmOutput` instances at startup. To change them, you need a full restart so the daemon constructs fresh outputs from the new config.

This is a known limitation — see [Known limitations](#known-limitations).

---

## Failsafe behavior

The systemd unit declares:

```
ExecStopPost=/usr/local/libexec/nvidia-fan-control-failsafe
```

This script runs after **every** daemon stop, including:

- `systemctl stop nvidia-fan-control`
- `systemctl restart nvidia-fan-control`
- Daemon crash (uncaught exception)
- `kill -9` of the daemon process
- systemd's watchdog killing the daemon for failing to send `WATCHDOG=1` within `WatchdogSec=10`

What it does:

1. Loads the same config the daemon was using
2. For every case-fan channel the stopping daemon controlled — listed in `/var/lib/nvidia-fan-control/pwm_enable.json` — plus every `[[outputs.case_fans]]` entry in the config: restores the channel's **native** `pwm{N}_enable` mode, the value the BIOS had set, recorded by the daemon at startup (before it switches the channel to manual). The BIOS's own fan curve, still programmed in the chip, takes over again. Using the recorded list means a fan you removed from the config before `systemctl restart` is still handed back; channels in neither list are never touched.
3. For the GPU: calls `nvmlDeviceSetDefaultFanSpeed_v2` (NVIDIA driver regains control)

The native mode is chip- and BIOS-specific: for example, ASUS boards with an NCT6798 run their headers in mode `5` (SmartFan IV), while `2` on that chip is an unconfigured "thermal cruise" mode that can pin a fan at 100 % or 0 %. That's why it's recorded rather than assumed. If the native mode is unknown — the channel was already in manual mode at daemon startup and nothing was saved (it's recorded as `null`) — revert runs that fan at **full speed** instead, including after it's been removed from the config, and the daemon logs a warning at startup; a reboot lets it record the BIOS mode.

The daemon is configured with `Restart=on-failure RestartSec=2`, so a crash is followed by failsafe + automatic restart within ~3-5 seconds. During that gap, fans are on BIOS/driver — never stuck at 0%.

You can also invoke the failsafe manually as a recovery tool:

```
sudo /usr/local/libexec/nvidia-fan-control-failsafe
```

This is safe to run any time, even while the daemon is running — but the daemon will re-take control on its next tick.

### Why "fail loud" when chips have thermal throttling?

Modern silicon throttles around 95-100°C (CPU) / 83-88°C (NVIDIA GPU) and emergency-shuts at ~110°C. The chip itself almost always survives. But:

1. **Collateral hardware** (NVMe SSDs, DRAM, VRMs, capacitors) doesn't have the same protection and ages faster at high ambient case temps.
2. **Thermal cycling stress** — repeatedly riding the throttle threshold ages BGA solder, die-attach material, and packaging far faster than steady-state operation.
3. **Throttling is silent failure** — a quietly throttled GPU during a long render produces garbage performance with no audible signal that anything is wrong. Loud fans are the user's primary diagnostic that the daemon broke.
4. **VRM thermal protection is firmware-dependent** and not always graceful.

The 30-second grace period in `_SensorState` covers transient hiccups (NVML blip, momentary hwmon error); escalation after that covers sustained problems where fail-loud is the right behavior.

---

## Troubleshooting

### Service won't start

```
systemctl status nvidia-fan-control
journalctl -u nvidia-fan-control -n 50
```

Common causes:

- **`config error: ...`** — fix the indicated field in `/etc/nvidia-fan-control.toml`.
- **`OutputWriteError: hwmon X found at ... but pwmN missing`** — the `pwm` number in your config doesn't exist on that hwmon. Check `ls /sys/class/hwmon/*/pwm[0-9]` for what's actually present.
- **`OutputWriteError: no hwmon_name 'X' found`** — chip name typo. List actual names with `for f in /sys/class/hwmon/*/name; do cat "$f"; done`.
- **NVML init fails** — driver not loaded or wrong version. Confirm with `nvidia-smi`. The daemon needs driver ≥ 525.

### `nvfanctl: cannot connect to /run/nvidia-fan-control.sock`

Either the daemon isn't running (see above) or you're not in the `nvidia-fan-control` group. Check with `id`. If you're newly added (e.g., the installer just added you), log out and back in, or wrap commands in `sg nvidia-fan-control -c "..."`.

### `nvfanctl: permission denied opening /run/nvidia-fan-control.sock`

Same fix — group membership.

### A fan reports 0 RPM but the daemon says it's writing >0%

The fan's stall threshold is above your `min_duty_pct`. Step through manual mode at 40 / 60 / 80 / 100 to find where it actually starts spinning, then bump that channel's `min_duty_pct` and `sudo systemctl restart nvidia-fan-control` (per [Restart vs reload](#restart-vs-reload), `min_duty_pct` changes need a restart, not a reload).

If the fan stays at 0 RPM even at 100% duty, the fan is dead, the cable is bad, or the PWM-to-header mapping is non-standard on your motherboard. Remove that entry from config.

### Fans go quiet for ~10 seconds then loud, repeating

systemd watchdog killing the daemon. Probably `poll_interval_seconds` is too high (the validator caps at 8 because the watchdog fires at 10s). Set `poll_interval_seconds <= 8` in `/etc/nvidia-fan-control.toml`.

### "FutureWarning: The pynvml package is deprecated"

Cosmetic only. NVIDIA renamed the package to `nvidia-ml-py`. The functionality is identical and we use it via `import pynvml` for stability across versions. Safe to ignore.

### "I edited min_duty_pct and ran nvfanctl reload but the fan still stalls"

You hit the [Restart vs reload](#restart-vs-reload) limitation. `min_duty_pct` requires `sudo systemctl restart nvidia-fan-control` to take effect.

### After reboot, daemon starts but my user can't run nvfanctl

Group membership applies on next login. If you just installed and rebooted, your shell should now have the group. Confirm with `id | grep nvidia-fan`.

### How do I roll back to BIOS-managed fans temporarily?

```
nvfanctl mode auto      # daemon stops writing, reverts everything to BIOS / driver
```

To roll back permanently, [uninstall](#uninstall).

---

## Logs

```
systemctl status nvidia-fan-control      # current state, last few log lines
journalctl -u nvidia-fan-control -f      # live tail
journalctl -u nvidia-fan-control --since "1 hour ago"
```

Log levels are controlled by `daemon.log_level` in the config:

- `debug` — verbose; every tick logs sensor readings and curve outputs
- `info` (default) — quiet; logs startup, config reloads, mode changes
- `warn` — only warnings (sensor failures, config problems)
- `error` — only failures

WARNING-level events are always emitted regardless of level: sensor failures, output write failures, config reload failures.

---

## Uninstall

```
sudo ./uninstall.sh
```

Runs the failsafe once on the way out (so case fans return to BIOS), then prompts before deleting `/etc/nvidia-fan-control.toml` and `/var/lib/nvidia-fan-control/`. The `nvidia-fan-control` system group is also removable on prompt.

---

## Development

This is a Python project with a self-contained venv for development:

```
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
.venv/bin/pytest -q                              # 47 unit tests, runs anywhere
.venv/bin/pytest -m hardware                     # 1 integration test, requires NVIDIA GPU
```

The daemon can be run in a non-destructive mode for tuning or development:

```
.venv/bin/nvidia-fan-control --config /etc/nvidia-fan-control.toml --dry-run
```

This logs `[DRY-RUN] would set X = Y%` lines instead of actually writing to hardware, and doesn't save native fan modes to `/var/lib/nvidia-fan-control/pwm_enable.json` (see [Failsafe behavior](#failsafe-behavior)). Useful when iterating on curves without touching real fans.

For the architectural overview (three-curve model, fail-loud philosophy, IPC protocol, module map), read:

```
ARCHITECTURE.md
```

For agent / contributor onboarding context (project conventions, hardware findings on the dev machine, known issues), read:

```
CLAUDE.md
```

---

## Known limitations

- **Hot-reload is partial.** `nvfanctl reload` (and SIGHUP) re-read the config file but only the curve definitions and `[zero_rpm]` settings take effect on the next tick. Per-output config (`min_duty_pct`, the list of `[[outputs.case_fans]]` entries themselves) is built once at startup and requires `sudo systemctl restart nvidia-fan-control` to refresh. See [Restart vs reload](#restart-vs-reload).
- **Manual mode is all-or-nothing.** `nvfanctl mode manual 60` writes 60% to GPU fan AND every case-fan PWM. There's no per-output manual override in v1. The IPC protocol leaves room to extend this (e.g., `MODE manual gpu 80`) without breaking compatibility.
- **No metrics endpoint.** No Prometheus exporter or HTTP status endpoint. The IPC `STATUS` response is JSON, parseable if you need to scrape it from a monitoring agent — but there's no first-class scrape interface.
- **Single GPU support per `device_index`.** Multi-GPU setups would need per-device output entries, not currently in the schema.
- **No fan-tach feedback loop.** The daemon writes PWM duties open-loop. The only tach read is a one-shot check after a [zero-RPM](#zero-rpm-case-fans-optional) kick-start, which logs a warning if a fan still reads 0 RPM; there's no continuous detection of a stuck fan at 100% PWM but 0 RPM. Full tach-based detection is an open enhancement.
Tracked follow-ups (cosmetic + tuning) live in `TODO.md`.

---

## Architecture

For the design overview — three-curve model, fail-loud philosophy, single-process choice, IPC protocol, module map — see `ARCHITECTURE.md`.

For agent / developer onboarding context (project conventions, hardware findings on the dev machine, known issues), see `CLAUDE.md`.
