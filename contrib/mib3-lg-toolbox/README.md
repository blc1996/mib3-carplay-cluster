# `MIB3-LG-Toolbox` Integration Scripts

> **Language:** English | [简体中文](README.zh-CN.md)

These two Python 2.7 scripts are adapted from **[bolo9823/MIB3-LG-Toolbox](https://github.com/bolo9823/MIB3-LG-Toolbox)** (MIT License) to add persistent, RAM-only startup of `mib3-carplay-cluster` on VW MIB3 (LG / MOI3) head units — including **2024+ SFD2-locked Golf Mk8 units without GEM access**.

> **Important:** This directory contains **only** the open-source Python scripts (`modcenter.py` and `bridge.py`). It intentionally does **not** redistribute any OEM firmware files, signatures (`Meta/`), SWDL payloads (`Data/`), or third-party `.pkg`/`.jar` bundles (`modcenter-store/`, `smartlink-store/`). Obtain the base Toolbox package directly from the upstream project.

## What Was Changed

### `bridge.py`
- Added `/lge/app_rw/bt/prework_btapp.sh` (via `btapp.service`) to `CANDIDATES`.
- On 2024+ Golf Mk8 firmware, `btapp.service` runs `ExecStartPre=/bin/sh /lge/app_rw/bt/prework_btapp.sh` with `PermissionsStartOnly=yes`, providing a root boot hook when `wlan_startup.sh` and `btapp_boot.sh` run unprivileged.

### `modcenter.py`
- Updated `install(usb)` to atomically copy `up.sh`, `bin/*`, and `src/*` from `<usb>/modcenter/` into `/data/moi3-modcenter/`.
- Updated the boot hook `BLOCK` (protected by the existing 4-boot safe-mode circuit breaker and `|| :` guard) to launch:
  ```sh
  /usr/bin/systemd-run --quiet --no-block --unit=moi3-cluster-manager \
      --property=Type=simple /usr/bin/python2.7 -B \
      /data/moi3-modcenter/src/control/cluster_manager.py run >/dev/null 2>&1 || :
  ```
- Added optional USB-triggered diagnostic dump helpers (`DEBUG_DUMP` during SWDL and `LIVE_DUMP` during normal boot, including optional `AF_PACKET` L2 header capture on `eth0` for cluster multicast debugging). Both are completely inactive unless you explicitly place those marker files on a USB stick.
- Fixed the boot-time wall-clock jump bug in `run()` by switching `t0`/`now` from `time.time()` to `br.mono_ms()/1000.0` (`CLOCK_MONOTONIC`), so CAN/GPS time sync jumps during boot never skip `bootcount` reset or agent attach.
- Added declarative opt-in/opt-out support for optional `startstop_off.jar` and `ptt_mode.jar` (each copied to `/data/moi3-modcenter/` if present on USB, removed if absent; attached ~20 s after `MIBMain` starts when enabled and not in safe mode).
- Extended `debug_dump()` with RAM/eMMC info in `sys_overview.txt`, `startstop.log`, `ptt_mode.log`, and `carplay_usb_diag.txt` (`dmesg`, USB/Hub, `iAP2d`/`ncm0`, `wlap`, and coredump diagnostics).

## Usage

1. Download [bolo9823/MIB3-LG-Toolbox](https://github.com/bolo9823/MIB3-LG-Toolbox) and copy the contents of **`MIB3-TOOLBOX-2.7-EN-INSTALL/`** (`Data/`, `Meta/`, `modcenter/`, `fix_hw_partnumber.sh`, etc.) to the root of a FAT32 USB drive.
2. Copy the two scripts from this directory over the base package's `modcenter/`:
   ```sh
   cp contrib/mib3-lg-toolbox/modcenter.py /path/to/usb/modcenter/
   cp contrib/mib3-lg-toolbox/bridge.py    /path/to/usb/modcenter/
   ```
3. Copy the cluster kit from the root of this repository into the USB drive's `modcenter/`:
   ```sh
   cp up.sh /path/to/usb/modcenter/
   cp -R bin src /path/to/usb/modcenter/
   ```
4. *(Optional)* To also enable RAM-only Auto Start-Stop default-OFF, copy `startstop_off.jar` into `modcenter/` on the USB drive (see [contrib/startstop-off/README.md](../startstop-off/README.md)):
   ```sh
   cp contrib/startstop-off/startstop_off.jar /path/to/usb/modcenter/
   ```
5. *(Optional)* To also remap short-press steering-wheel Voice (PTT) to cycle Driving Modes (while keeping long-press Siri), copy `ptt_mode.jar` into `modcenter/` on the USB drive (see [contrib/ptt-mode/README.md](../ptt-mode/README.md)):
   ```sh
   cp contrib/ptt-mode/ptt_mode.jar /path/to/usb/modcenter/
   ```
6. Follow the step-by-step installation guide in [docs/golf-mk8-guide.md](../../docs/golf-mk8-guide.md).
7. To understand how the boot hook acquires root privileges and feeds into `ptrace` injection, see [docs/how-it-works.md](../../docs/how-it-works.md).

## License & Attribution

- Original `modcenter.py` and `bridge.py`: **MIT License** — copyright **bolo9823 / MIB3-LG-Toolbox** contributors.
- See the [upstream repository](https://github.com/bolo9823/MIB3-LG-Toolbox) for the original source and license text.
