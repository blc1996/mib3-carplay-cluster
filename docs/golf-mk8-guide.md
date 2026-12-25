# Golf Mk8 (MQB Evo) Support & Persistence Guide

> **Language:** English | [简体中文](golf-mk8-guide.zh-CN.md)

This fork extends **[aslaniar/mib3-carplay-cluster](https://github.com/aslaniar/mib3-carplay-cluster)** to work on **VW Golf Mk8 (MQB Evo)** head units running **MIB3 LG / MOI3** — including **2024+ SFD2-locked vehicles with no GEM (Green Engineering Menu) access**.

For a deep dive into how the root boot hook, SMACK labeling, `ptrace` injection, and GOT/PLT patching work, see **[How It Works](how-it-works.md)**.

Tested end-to-end on a **2024 US-spec VW Golf Mk8 GTI SE (MIB3 LG / MOI3, SFD2-locked)** with wireless CarPlay, night/day appearance switching, and steering-wheel zoom.

| Dual-Screen Night Mode | Instrument Cluster Close-Up |
| :---: | :---: |
| ![Golf Mk8 dual-screen CarPlay cluster in night mode](images/golf8-dual-screen-night.jpg) | ![Golf Mk8 Digital Cockpit Pro showing Apple Maps in night mode](images/golf8-cluster-night.jpg) |

---

## Tested Vehicle & Firmware

| Field | Value |
| :--- | :--- |
| **Vehicle** | 2024 US-spec VW Golf Mk8 GTI SE (MQB Evo, MIB3 LG / MOI3, SFD2-locked, no GEM) |
| **Device part number** | `5H0035877D` |
| **Hardware** | `H67` |
| **Software** | `1990` |
| **Control unit hardware** | `H49` |
| **Control unit software** | `2103` |
| **Navigation database** | `22.12` |

---

## MQB Classic vs MQB Evo (Golf Mk8) Technical Fixes

Upstream `mib3-carplay-cluster` was developed on MQB Classic (Passat/Arteon `R8830L_MU0883`). Getting it to render reliably on Golf Mk8 required the following fixes, all included in this fork:

| Area | MQB Classic (Upstream) | Golf Mk8 / MQB Evo (This Fork) | Why It Mattered |
| :--- | :--- | :--- | :--- |
| **Cluster VLAN & endpoint** | Hardcoded `ff14::2:4%eth0.5:42800` | Runtime auto-detection (`eth0.3` vs `eth0.5`) + live RSI `/displaymanagement/streamParameters` lookup (`ip`/`ipAddress` & `port`) | Golf Mk8's `multi-screen-server` streams to VLAN 3 (`%eth0.3`), not VLAN 5. |
| **802.1Q VLAN Priority** | Not set (`pcp=0`) | `setsockopt(SO_PRIORITY=3)` | Matches OEM `multi-screen-server` egress QoS mapping (`vlan_tci=0x6003`, `pcp=3`, `vid=3`). |
| **IPv6 Multicast Hop Limit** | Hardcoded `IPV6_MULTICAST_HOPS=1` | **`IPV6_MULTICAST_HOPS=255`** | **Critical fix.** On Golf Mk8, the gateway forwards `ff14::2:4` to the Digital Cockpit Pro and decrements Hop Limit by 1. `hop=1` packets were dropped at L3 before reaching the cluster. OEM sends `hop=255`. |
| **RTP & TS Clocking** | 90 kHz RTP timestamp; fresh `seq`/`PTS` on takeover | **1 kHz monotonic ms RTP timestamp**, PAT+PMT+PCR on every IDR, plus pre-park OEM `seq` & `PCR`/`PTS` seeding (`--seed-seq` / `--seed-pts`) | Matches OEM `TransportStream::process` wire format and avoids clock discontinuity on takeover. |
| **RSI Handover & Oracle** | `DELETE` nav surface; waited up to 6 s on closed port `54321` | `POST /displaymanagement/renderingSurfaces/<id> {"streamParameters":{}}` (preserving `navi-kombi-renderingsurface`, auto-falling back to `DELETE`); fast exit when port `54321` is closed | Cleaner handover back to OEM maps and faster takeover (~4 s total instead of 7.5 s+). |
| **Shim Session Offsets** | Hardcoded `pairVerifySession` (`0x478`) and `aesKey` (`0x268`) offsets from `MU0883` | **Dynamic runtime capture** (`discover_session_security_offsets()` in `src/shim/mib3shim.c`) inspecting live AArch64 instructions of `AirPlayReceiverSessionSetHomeKitSecurityContext` and `AirPlayReceiverSessionSetSecurityInfo` (keeping `0x478` / `0x268` only as fallbacks) | Automatically adapts to `AirPlayReceiverSession` struct layout differences across MIB3 firmware trains (e.g., `0883` vs `1990`) without manual disassembly or recompiling. |
| **Shim Stability** | `displayList` treated as `CFArrayRef`; nonzero default passed as `OSStatus *` to `CFDictionaryGetInt64`; `command_set_night_mode()` passed wrong session pointer | Dereference `CFMutableArrayRef *inArray`; check key existence before `CFDictionaryGetInt64`; fix `command_set_night_mode()` session arg | Prevented immediate CarPlay disconnect/crash on 2024 firmware and enabled crash-free per-cluster night mode. |
| **Safe Area & Night Mode** | Wide `0,10,1280,400` box; cluster appearance tied strictly to headlight bus state | Tuned **`VA2 = 416,56,448,336`** (`classification=2`) + **`MIB3_SHIM_NIGHT=1`** per-cluster Always-Dark override | Clears both circular Digital Cockpit Pro gauges and top/bottom bars in Overview mode, and keeps the cluster map dark in daylight without changing the center screen. |
| **Shim Env Injection** | 14 sequential `target_env.py` `ptrace` attaches (20–45 s) | **Single batched `ptrace` attach** in `target_env.py` + `/dev/shm/pathb_knobs.pid` deduplication | Eliminated `up.sh` 45 s timeouts and the wireless CarPlay race that caused stale `fps=15` and fallback `601×297` left-half `safeArea`. |
| **USB Feature Flag** | Opt-in (`mib3shim.enable` required) | **Enabled by default; opt-out via `mib3shim.disable`** (enforced in both `mib3shim.so` and `cluster_manager.py`) | Allows unplugging the USB stick for daily use while keeping an instant hardware kill-switch. |
| **Persistence & Safety** | Manual `sh up.sh` per boot | `src/control/cluster_manager.py` + `contrib/mib3-lg-toolbox/` (via `prework_btapp.sh` root hook) | Automatic startup on every boot with a 4-boot safe-mode circuit breaker and PID-change auto-reinject. OEM CarPlay/nav binaries remain completely untouched (RAM-only). |

---

## Installation & Persistence (No GEM / No SFD2 Unlock)

This repository does **not** redistribute any OEM firmware files, signatures, or SWDL payloads. To install persistently using **[bolo9823/MIB3-LG-Toolbox](https://github.com/bolo9823/MIB3-LG-Toolbox)**:

### 1. Prepare the FAT32 USB Drive

1. Download **[bolo9823/MIB3-LG-Toolbox](https://github.com/bolo9823/MIB3-LG-Toolbox)** and copy the contents of **`MIB3-TOOLBOX-2.7-EN-INSTALL/`** (`Data/`, `Meta/`, `modcenter/`, `fix_hw_partnumber.sh`, etc.) to the root of a **FAT32** USB drive.
2. Overlay the two open-source integration scripts from [`contrib/mib3-lg-toolbox/`](../contrib/mib3-lg-toolbox/):
   ```sh
   cp contrib/mib3-lg-toolbox/modcenter.py /path/to/usb/modcenter/
   cp contrib/mib3-lg-toolbox/bridge.py    /path/to/usb/modcenter/
   ```
3. Copy this repository's cluster kit into `modcenter/` on the USB drive:
   ```sh
   cp up.sh /path/to/usb/modcenter/
   cp -R bin src /path/to/usb/modcenter/
   ```
4. *(Optional)* To also enable **Auto Start-Stop default-OFF** (opt-in, disabled unless copied; see [`contrib/startstop-off/README.md`](../contrib/startstop-off/README.md)):
   ```sh
   cp contrib/startstop-off/startstop_off.jar /path/to/usb/modcenter/
   ```
   Removing `startstop_off.jar` from `modcenter/` and re-running SWDL removes it cleanly from the unit.
5. *(Optional)* To also remap **short-press Steering-Wheel Voice (PTT) → Cycle Driving Mode** (opt-in, preserves long-press Siri; see [`contrib/ptt-mode/README.md`](../contrib/ptt-mode/README.md)):
   ```sh
   cp contrib/ptt-mode/ptt_mode.jar /path/to/usb/modcenter/
   ```
   Removing `ptt_mode.jar` from `modcenter/` and re-running SWDL removes it cleanly from the unit.
6. Eject the USB drive safely (`sync` first on macOS/Linux).

> **Note:** On 2024+ Golf Mk8 firmware, `bridge.py` installs the boot hook into `/lge/app_rw/bt/prework_btapp.sh` (executed as root via `btapp.service`'s `PermissionsStartOnly=yes`). The hook is protected by `|| :` and the 4-boot safe-mode circuit breaker.

### 2. Run the SWDL Update on the Head Unit

1. Plug the FAT32 USB drive into the car's USB port.
2. Enter **Service mode** (long-press the power/menu button), then select **Software update/versions**.
   ![Service mode menu](images/install-01-service-mode.jpg)
3. In the **Engineering** menu, select **Update**.
   ![Engineering update menu](images/install-02-engineering-update.jpg)
4. Select the USB port containing the drive (`USB1` or `USB2`).
   ![Media selection screen](images/install-03-media-selection.jpg)
5. Confirm `MIB3OI_POST_SCRIPT` is marked `Y`, then tap **Start update**.
   ![Update selection screen](images/install-04-select-update.jpg)
6. Tap **Start update** again on the confirmation prompt.
   ![Update confirmation screen](images/install-05-confirm-update.jpg)
7. Wait for `MIB3OI_POST_SCRIPT` to finish with **`OK`**.
   ![Update summary OK](images/install-06-update-ok.jpg)
8. Reboot the head unit. You can now **unplug the USB drive** — `moi3-cluster-manager` runs automatically on every normal boot.

---

## Daily Usage, Tips & Kill-Switch

### Instant USB Kill-Switch (`mib3shim.disable`)
- With no USB drive plugged in, the cluster lane is **enabled by default**.
- To temporarily disable it (e.g., before a dealer visit or troubleshooting), create an empty file named `mib3shim.disable` in the root of **any FAT32 USB drive** and plug it in.
- Both `cluster_manager.py` and `mib3shim.so` detect `/tmp/USB/PORT{1..8}/PART1/mib3shim.disable`: the supervisor releases the cluster back to the OEM map and stops, and the shim passes all CarPlay calls through untouched.

### Day / Night Mode
- By default, `up.sh` and `src/control/pathb_daemon.sh` set **`MIB3_SHIM_NIGHT=1`**, forcing the **instrument cluster CarPlay map** into dark mode (`nightMode=true` in `/info` plus per-cluster `mapAppearanceUpdate`/`uiAppearanceUpdate`) independently of the center screen's appearance setting.
- To make the cluster follow the car's headlights and ambient light sensor instead, set `MIB3_SHIM_NIGHT=0` (and keep CarPlay **Settings → Appearance → Automatic** on the main screen).

### Turn-by-Turn vs Route Overview (iOS 17.4+)
- Apple Maps does not expose a head-unit URL parameter to lock the cluster to *Heading-Up*.
- On **iOS 17.4+**, start a route in Apple Maps and tap the **display-swap button in the upper-right corner** on the center screen to swap *3D Heading-Up Turn-by-Turn* onto the instrument cluster and *Route Overview* onto the center screen.

### Map-Only vs Maneuver Banner
By default, `up.sh` and `src/control/pathb_daemon.sh` use map-only mode (`MIB3_SHIM_FPS=30`, `MIB3_SHIM_NIGHT=1`, `VA2 = 0,0,1280,480,416,56,448,336`):
```text
maps:/car/instrumentcluster/map?showETA=no&maneuverLayout=topAligned&showSpeedLimit=no
```
> **Note:** On the `1280×480` Digital Cockpit Pro, `416,56,448,336` clears both circular gauges and the top/bottom bars in Overview mode while staying `>= 442 px` wide to preserve `classification=2`. Steady `30 fps` stays well below the sender's `2000 B/ms` wire-rate ceiling, keeping `drop=0` and latency flat (`~400–470 ms`) instead of stuttering under `60 fps` bursts.
To enable the Apple Maps top maneuver banner instead, remove `/map` from `MIB3_SHIM_URL` (e.g., `maps:/car/instrumentcluster?showETA=no&maneuverLayout=topAligned&showSpeedLimit=no`). You can also toggle `showETA=yes` and `showSpeedLimit=yes`.

### Logging & Diagnostics

On-unit runtime logs (stored in RAM to avoid flash wear):
- `/tmp/mib3shim.log` — shim hook resolution, dynamically discovered `AirPlayReceiverSession` offsets, and alt-stream stats.
- `/tmp/kit/up.log` — `up.sh` staging, MD5 checks, injection, and batched `target_env.py` output.
- `/dev/shm/pathb_daemon.log`, `/dev/shm/pathb_sender.log`, `/dev/shm/pathb_deliver.log` — supervisor endpoint discovery, RSI handover, and sender frame/loss counters.
- `/dev/shm/mib3-cluster-mgr/manager.log` — `cluster_manager.py` lifecycle events, safe-mode boot count, and USB kill-switch state.
- `/data/moi3-modcenter/modcenter.log` — Mod Center daemon log.
- `/data/moi3-modcenter/agent/startstop.log` — optional Auto Start-Stop agent log (when enabled).
- `/data/moi3-modcenter/agent/ptt_mode.log` — optional PTT → Driving Mode agent log (when enabled).

From a root shell, inspect status or bundle logs with:
```sh
sh /tmp/kit/pathbctl status
/usr/bin/python2.7 -B /data/moi3-modcenter/src/control/cluster_manager.py cmd logs
```

Opt-in USB diagnostic marker files (when installed with `contrib/mib3-lg-toolbox/modcenter.py`; inactive unless present):
- **`DEBUG_DUMP`**: Place an empty `DEBUG_DUMP` file on a FAT32 USB root and run SWDL to write `CLUSTER-DEBUG-<timestamp>/` without modifying `/data/moi3-modcenter`.
- **`LIVE_DUMP`**: Place an empty `LIVE_DUMP` file on a FAT32 USB root during normal boot to collect two `CLUSTER-LIVE-<timestamp>/` snapshots (at ~35 s and ~105 s), including `--probe` output and raw `eth0` L2 multicast captures (`eth0_42800.txt` / `eth0_42800.bin`).

---

## Building from Source

Both `bin/mib3shim.so` and `bin/mib3clusterstream` cross-compile cleanly on macOS or Linux with LLVM `clang` + `lld` (using generated `GLIBC_2.17` link stubs when no firmware rootfs is present):

```sh
sh src/shim/build.sh     # -> bin/mib3shim.so      (MD5 81f69cd36c0b8d2ff99dcdbcf4df0430)
sh tools/build.sh        # -> bin/mib3clusterstream (MD5 1afba4cec3b1d72c12bc8409ac336873)
```

> **Note:** After rebuilding, update the MD5 pins in **all three places**:
> - `up.sh` (`SHIM_PIN` / `SENDER_PIN` / `WHEEL_PIN`)
> - `src/control/push_kit.sh` (`SHIM_WANT` / `SENDER_WANT` / `WHEEL_WANT`)
> - `src/inject/run_inject.sh` (`WANT_MD5`)

---

## Disclaimer

**Install and use at your own risk.** This software is provided **AS IS**, without warranty of any kind, express or implied, under the **GPL-3.0-or-later** license (and **MIT** for `contrib/mib3-lg-toolbox/`). It requires root privileges, injects into the live `carplay` process via `ptrace`, and installs a persistent boot hook when used with `contrib/mib3-lg-toolbox/`. Only tested on a **2024 US-spec VW Golf Mk8 GTI SE (Device `5H0035877D`, HW `H67`, SW `1990`, Control Unit HW `H49` / SW `2103`)**. You assume all risk regarding head-unit stability, vehicle warranty, compatibility with other firmware trains, and safe driving.
