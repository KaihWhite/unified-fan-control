# extras/gpu-tune — Context

Orthogonal helper: a systemd oneshot that applies NVIDIA GPU power/clock tuning
(persistence + power cap + max-clock lock) at boot. **Not part of the fan-control
daemon.** Same project, separate concern, separate lifecycle.

For the fan daemon, see the repo-root `CLAUDE.md` and `ARCHITECTURE.md`.

---

## Why this is separate from `nvidia-fan-control`

The fan daemon owns one thing well: temperature → fan duty. Bolting GPU tuning into
it would have meant:

- mixing two reload models (curve hot-reload vs. one-shot apply at boot),
- expanding the daemon's failure surface (a bad clock-lock value crashes nothing
  thermal, but if it lived in the daemon, a tuning bug would take fans down too),
- coupling fan-curve config to overclock config, which users tune on different
  cadences.

So this lives outside the daemon as a separate `oneshot` unit. The two units are
independent: each can be enabled, disabled, restarted, or removed without touching
the other.

---

## Files

```
extras/gpu-tune/
├── CLAUDE.md                       ← this file
├── nvidia-gpu-tune                 ← bash script, edited in-place to retune
└── nvidia-gpu-tune.service         ← systemd oneshot unit
```

The script holds the values; the unit just invokes the script. **Edit the script,
not the unit** — that way `daemon-reload` isn't needed when tweaking values.

---

## What the script does

```bash
nvidia-smi -i 0 -pm 1            # persistence mode on (driver stays resident)
nvidia-smi -i 0 -pl 320          # power cap (W)
nvidia-smi -i 0 -lgc 0,1900      # lock max graphics clock (MHz)
```

| Lever | Effect | Default values here |
|---|---|---|
| `-pm 1` | Driver stays resident; settings survive idle. Required for stable behavior of the next two. | always on |
| `-pl <W>` | Cap on board power. Driver drops voltage to stay under the cap → less heat for ~95 % perf. | `320` (stock 380, max 400) |
| `-lgc 0,<MHz>` | Lock max graphics clock. Forces a lower point on the V/F curve → real undervolt without `nvidia-settings`. | `1900` (stock boost ~2115) |

These three commands are the **Wayland-compatible** undervolt path. They use
`nvidia-smi` only — no X server, no Coolbits, no `nvidia-settings` dependency.

---

## What's deliberately NOT here

| Tunable | Why omitted |
|---|---|
| Core clock offset (`GPUGraphicsClockOffset`) | `nvidia-settings` only → needs X11 + Coolbits. Dev machine is Wayland. |
| Memory clock offset (`GPUMemoryTransferRateOffset`) | Same as above — same blocker. |
| Overvolt offset (`GPUOverVoltageOffset`) | Same blocker, *and* the attribute only goes positive (can't undervolt with it), *and* Ampere/Ada often ignore it. |
| Per-GPU loop (multi-GPU) | Single-GPU dev machine. Trivial to add a `for GPU in 0 1; do ...` if needed. |
| `nvidia-persistenced` daemon | `-pm 1` is sufficient. Adopting `nvidia-persistenced` would mean ordering the unit `After=nvidia-persistenced.service` *and* dropping the `-pm` line. The current unit already has the `After=` (no-op if the daemon isn't installed). |

---

## Install / verify / revert

```bash
# Install (run from repo root):
sudo install -m 755 extras/gpu-tune/nvidia-gpu-tune          /usr/local/sbin/nvidia-gpu-tune
sudo install -m 644 extras/gpu-tune/nvidia-gpu-tune.service  /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now nvidia-gpu-tune.service

# Verify:
systemctl status nvidia-gpu-tune --no-pager
nvidia-smi -q -d POWER | grep -E 'Persistence Mode|Current Power Limit'
nvidia-smi --query-gpu=clocks.max.graphics --format=csv

# Retune (edit values in the script, then):
sudoedit /usr/local/sbin/nvidia-gpu-tune
sudo systemctl restart nvidia-gpu-tune

# Revert to stock (no reboot needed):
sudo systemctl disable --now nvidia-gpu-tune.service
sudo nvidia-smi -i 0 -pl 380       # restore default power
sudo nvidia-smi -i 0 -rgc          # release graphics-clock lock
sudo nvidia-smi -i 0 -pm 0         # turn off persistence
```

---

## Tuning workflow

1. **Set a power cap first.** It's the largest heat lever and the safest experiment
   (the driver does the voltage drop for you). Start at `320`, watch perf and temps
   under load. Drop to `300` / `280` if you want more headroom; raise to `350` if a
   benchmark loses too much.
2. **Then add a clock lock.** `1900` is a common 3080 sweet spot. Raise in 30 MHz
   steps until you see crashes or driver resets, then back off two steps.
3. **Stress test before committing.** A real workload (game, render, `gpu-burn 60`)
   is the only honest test. `glxgears`, idle desktop, and short CUDA samples all
   pass on configs that crash 10 minutes into a real game.
4. **Re-check fan behavior after retuning.** Lower power cap = lower temps = fans
   from `nvidia-fan-control` may sit lower than before. That's the intended
   coupling, but worth eyeballing in `nvfanctl status` after a load test.

A "good" 3080 undervolt looks like: ~5 % perf loss, ~15-25 % heat reduction, fans
30-40 % quieter under sustained load. If you see >10 % perf loss for the heat
savings, you've gone too far.

---

## Hardware findings (dev machine)

| Field | Value |
|---|---|
| GPU | NVIDIA GeForce RTX 3080 |
| Stock power limit | 380 W |
| Max power limit | 400 W |
| Min power limit | 100 W |
| Stock max boost (advertised) | 2115 MHz |
| Persistence mode at boot (untouched) | Disabled |
| Driver (nvidia-smi) | 595.58.03 |
| Driver (nvidia-settings binary) | 510.47.03 *(mismatch — older nvidia-settings, harmless for nvidia-smi-only path)* |
| Session | Wayland (Pop!_OS) |
| Coolbits | not configured |

The driver-version mismatch (smi 595 vs settings 510) doesn't affect this unit —
nothing here uses `nvidia-settings`. If you ever go down the X11 + offsets path,
update `nvidia-settings` first.

---

## Open questions / future work

| ID | Description |
|---|---|
| 1 | **Memory offset on Wayland.** Three paths: (a) switch to X11 session + user-scope systemd unit; (b) headless dummy `Xorg :1` with Coolbits=28 and a system-scope unit targeting `:1`; (c) direct NVML offset via `pynvml` (driver 525+ exposes `nvmlDeviceSetMemClkVfOffset`, but support varies by SKU/driver — needs experimentation on this card). Option (b) is the canonical answer if you want it persistent on Wayland. |
| 2 | **Per-fan-curve coupling.** No automated coordination between this unit and `nvidia-fan-control` curves. If you drop the power cap significantly, the GPU runs cooler and the existing curves may over-cool. Manual re-tune of `[curves.gpu_fan]` + `[curves.gpu_case]` in the daemon config is the current workaround. |
| 3 | **No `install.sh` integration.** Repo's main `install.sh` only installs the fan daemon. This unit is install-by-hand on purpose (orthogonal lifecycle). If `install.sh` ever grows a `--with-gpu-tune` flag, the script + unit copy steps above are what it would do. |
| 4 | **No stability check before applying.** A bad `MAX_GRAPHICS_CLOCK_MHZ` value (e.g. 2400) won't cause the unit to fail at boot — `nvidia-smi -lgc` accepts the value and the GPU just refuses to boost there. Symptoms appear under load. No good fix; this is inherent to open-loop clock locking. |

---

## Conventions

- **Edit the script, not the unit.** Restart, don't `daemon-reload`, after value changes.
- **One concern per unit.** Don't add fan logic, monitoring, or thermal throttling here — those belong in the daemon or new units.
- **Wayland-only commands.** If you find yourself reaching for `nvidia-settings`,
  stop and reconsider — that path is documented as future work, not the current
  scope. Adding it means choosing one of the three options in "Open questions" #1
  and implementing it deliberately.
- **Revert is `-pl 380` + `-rgc` + `-pm 0`.** Disabling the unit alone doesn't
  revert — the kernel module remembers the last `-pl` and `-lgc` until the driver
  is unloaded or these commands are run.
