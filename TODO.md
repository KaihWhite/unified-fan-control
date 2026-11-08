# TODO

Tracked follow-ups for `nvidia-fan-control`. This file is the single source of truth for known cosmetic / tuning issues — README and CLAUDE.md reference back here rather than duplicate the details.

For larger v1 scope cuts and architectural design boundaries (hot-reload limits, manual mode all-or-nothing, no metrics endpoint, etc.), see the "Known issues" table in `CLAUDE.md` and "Known limitations" in `README.md`.

---

## 1. Replace deprecated `pynvml` with `nvidia-ml-py`

**Severity:** Cosmetic — daemon works correctly; warning is logged once at startup.

**Observed:** First-boot journal entry:
> `The pynvml package is deprecated. Please install nvidia-ml-py instead. If you did not install pynvml directly, please report this to the maintainers of the package that installed pynvml for you.`

**Background:** NVIDIA renamed the upstream package from `pynvml` to `nvidia-ml-py`. The Python module name (`import pynvml`) is unchanged in both packages, and the API surface is identical — this is purely a packaging-level rename. We currently pin `pynvml>=11.5.0` for stability across distros that may ship different versions.

**Fix:**
- `pyproject.toml` — change the dependency from `pynvml>=11.5.0` to `nvidia-ml-py>=12`.
- `src/nvidia_fan_control/sensors/gpu.py` — same `import pynvml` line works (the new package keeps the module name), but verify after swapping.
- `src/nvidia_fan_control/outputs/gpu_fan.py` — same.
- `src/nvidia_fan_control/failsafe.py` — same.
- Reinstall the venv (`install.sh` rebuilds it cleanly) and re-run the test suite + a smoke restart.

API is unchanged — this is a rename of the upstream package, not a behavior change.

---

## 2. Re-evaluate `pwm1` minimum-duty floor

**Severity:** Watch — borderline, not currently failing.

**Observed:** At idle on the dev machine (case fans commanded to 20 %, floor lifts pwm1 to 35 %), `fan1` was reading **419 RPM** vs. its **703 RPM under BIOS at boot**. Spinning, but well below the BIOS-managed baseline and close to the stall threshold for this header.

**Stall-threshold testing on this machine** (the data point that motivated the 35 % floor):

| Channel | BIOS-baseline RPM | Daemon-controlled behavior | Floor in config |
|---|---|---|---|
| pwm1 / fan1 | 703 RPM | stalls at 20 %, spins at ≥ 40 % | **35 % — borderline** |
| pwm2 / fan2 | 783 RPM | spins reliably at 20 % | 20 % — solid |

The 35 % floor was chosen as a compromise between "loud enough to spin" and "quiet at idle". Under load the curve drives the duty above the floor, so this is only relevant at idle.

**What to do:**
- Re-check under load — open a GPU-heavy workload, then run:
  ```bash
  sg nvidia-fan-control -c "nvfanctl status" \
    && for f in fan1 fan2; do echo "  $f = $(cat /sys/class/hwmon/hwmon5/${f}_input) RPM"; done
  ```
- If `fan1` ever reads `0 RPM` while the daemon's commanded duty is at the floor, bump the per-output `min_duty_pct` for `pwm1` from `35` to `40`–`45` in `/etc/nvidia-fan-control.toml`.
- `min_duty_pct` is **not** covered by hot-reload (CLAUDE.md "Known issues" #1). After editing, run:
  ```bash
  sudo systemctl restart nvidia-fan-control
  ```

---

## 3. Verify zero-RPM on the dev machine's fans

**Severity:** Watch — feature is implemented and unit-tested, but the hardware behavior it depends on hasn't been confirmed on this machine.

**What needs confirming** (README "Zero-RPM case fans" has the commands):
- `pwm1` and `pwm2` actually stop at 0 % PWM. Some PWM fans keep a minimum speed at 0 % duty; if so, zero-RPM does nothing for that fan.
- Both restart from a standstill at `kick_duty_pct = 50`. `pwm1` stalls at 20 % and spins at ≥ 40 % when already running (see item 2); starting from a stop needs more. If the journal ever shows `reads 0 RPM after kick-start`, raise `kick_duty_pct` (hot-reloadable).
- NVMe temps (`hwmon2`, `hwmon3`) stay reasonable during long stops — with the case fans stopped and the GPU fans idle, case airflow comes only from the PSU and the AIO fan.
