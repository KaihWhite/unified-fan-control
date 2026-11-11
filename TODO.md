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

**Severity:** Watch — low; not failing.

**Observed:** At its 35 % floor `fan1` runs at ~410 RPM, vs. **703 RPM under BIOS at boot** — well below the BIOS baseline and near this header's stall point. With zero-RPM now disabled (item 3), fan1 sits at this floor whenever the machine is idle (398 RPM at 35 % on 2026-11-11). The supervised test (2026-11-08) showed fan1 **starts from a standstill at 35 %** (~353 RPM within 2 s, settling ~405), so the floor is adequate.

**Stall-threshold testing on this machine:**

| Channel | BIOS-baseline RPM | Daemon-controlled behavior | Floor in config |
|---|---|---|---|
| pwm1 / fan1 | 703 RPM | stalls at 20 % when running; starts from standstill at 35 %; stops at 0 % | 35 % — adequate |
| pwm2 / fan2 | 783 RPM | spins reliably at 20 %; **does not stop at 0 %** (built-in ~645 RPM minimum, the same speed as at 20 %) | 20 % — solid |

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

## 3. Zero-RPM: disabled on the dev machine

**Severity:** Parked — `enabled = false` in `/etc/nvidia-fan-control.toml` since 2026-11-11. Revisit after item 4.

**Confirmed on this machine (2026-11-08):** fan1 stops at 0 % and restarts from a standstill with the 50 % kick (0 → 543 RPM within 2 s); short spikes (4 or 20 threads × 10 s) don't wake the fans; sustained load restarts them after 30 s; a 16-minute stop showed no thermal side-effects (CPU 36–41 °C, GPU 36–37 °C, NVMe 30–33 °C). In three days of daily use it stopped fan1 within 3–6 minutes of each boot and restarted it once.

**Why it's off:** fan2 can't stop in PWM mode (item 2), so fan1 was the only fan it stopped — and fan1 is a **front intake**.
- **No audible gain.** At its 35 % floor fan1 runs ~400 RPM, the slowest fan in the case next to fan2 (~660), fan4 (~700, BIOS) and fan6 (~2200, likely the AIO).
- **It takes airflow where it's needed.** The RTX 3080 stops its own fans at idle (NVML reports 0 % actual vs. 30 % target), so the front intakes carry the air over the GPU heatsink, NVMe, VRMs and DRAM — only the GPU of those is monitored.
- **It pulls in more dust.** With an intake stopped and the other fans running, the case runs at negative pressure and draws air through unfiltered gaps.

**Before re-enabling:** only worth it once item 4 shows a fan that can stop and that you'd want stopped (an exhaust, not an intake). `[zero_rpm]` gates every `[[outputs.case_fans]]` channel together, so stopping exhausts while intakes keep running would need a per-fan opt-out (not implemented). If it's re-enabled, also watch:
- A 20-thread `yes` burst peaked at 72 °C, 8 °C under `cpu_start_now_c = 80`. AVX-heavy builds run hotter; if their short bursts cross 80 °C the fans will wake on everyday spikes — raise `cpu_start_now_c` (hot-reloadable) if `journalctl -u nvidia-fan-control | grep "case fans starting (cpu"` shows that happening.
- `reads 0 RPM after kick-start` in the journal → raise `kick_duty_pct`.
- `nvfanctl status` says `stopped` while a fan that can't stop still spins at its minimum. Showing per-fan RPM (`Output.read_rpm()`) in STATUS would make that honest.

---

## 4. Identify fan headers; re-test pwm4

**Severity:** Tuning — deferred.

- fan1 is a front intake (confirmed by the owner, 2026-11-11). The rest of the channel → physical header mapping is inferred, not verified. On Asus NCT6798 boards channel 2 is often `CPU_FAN`, where AIO radiator fans usually connect — so fan2 may be the radiator fan rather than a case fan. Confirm via the BIOS Monitor page (RPM per named header) or by checking the cables before changing fan2 (e.g. switching it to DC/voltage mode so it can stop).
- pwm4 was dropped in May as "only spins at 100 %", but under BIOS control on 2026-11-08 it ran at 62 % duty → 785 RPM and tracked duty changes. Re-test it with the stop/restart/floor checks; if it passes, add it to `[[outputs.case_fans]]`.
