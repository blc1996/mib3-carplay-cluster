# Optional: Auto Start-Stop Default-OFF Agent (`startstop_off.jar`)

> **Language:** English | [简体中文](README.zh-CN.md)

An **optional, opt-in, RAM-only** Java 8 Instrumentation Agent that attaches to `de.vw.mib.MIBMain` and automatically disables Auto Start-Stop once per ignition cycle — **no SFD2 unlock, no coding changes, and no OEM `.jar` patching on disk**.

Tested end-to-end on a **2024 US-spec VW Golf Mk8 GTI SE (Device `5H0035877D`, HW `H67`, SW `1990`, SFD2-locked, no GEM)**.

> **Default state:** **Disabled (opt-in only).** Unless you explicitly copy `startstop_off.jar` onto your USB drive's `modcenter/` directory, CarPlay cluster streaming runs without touching Start-Stop.

## How It Works

1. `contrib/mib3-lg-toolbox/modcenter.py` attaches `startstop_off.jar` to `MIBMain` via HotSpot Attach (`SIGQUIT` → `/tmp/.java_pid<pid>`) roughly 20 seconds after the HMI process starts.
2. Using pure JDK 8 reflection (no proprietary libraries bundled), the agent locates `ServiceManager.bundleContext` → `ASLClientAPIRegistry` and subscribes to:
   - `CarEcoViewOptionsAPI` (`updateEA`) — detects when Start-Stop becomes ready (`isStartStopSet=true`, `existent=true`, `available=true`, `restriction=0`), and detects ignition-off/sleep transitions (`true -> false`) to re-arm for the next trip.
   - `CarShortcutMenuAPI` (`updateStartStopActivation`) — monitors whether Start-Stop is currently ON (`true`) or OFF (`false`).
3. Once Start-Stop is ready and ON, the agent waits 1.5 s and invokes `CarShortcutMenuAPI.requests().requestStartStopActivation(resp, false)` — the exact same authorized call made when you tap the Start-Stop button on the screen.

## Behavior & Safety Guarantees

- **Cold boot + sleep/wake**: Works both after a full head-unit reboot and after brief ignition-off/sleep cycles where `MIBMain` stays resident.
- **Does not fight the driver**: Marks the current ignition cycle done once Start-Stop is confirmed OFF. If you manually turn Start-Stop back ON during the same drive, it leaves your choice alone until the next ignition cycle.
- **Kill-switch & safe mode**: Immediately skips sending any requests when `/data/moi3-modcenter/safemode` exists or a FAT32 USB drive containing `mib3shim.disable` is plugged in.
- **Pure RAM-only**: `Can-Redefine-Classes: false`, `Can-Retransform-Classes: false`, and zero OEM files modified on disk.
- **Bounded logging**: Logs state transitions and attempts to `/data/moi3-modcenter/agent/startstop.log` (capped at 1,000 lines / 128 KB).

## Enable / Disable

### Enable (opt-in)
Before running the SWDL update, copy `startstop_off.jar` into `modcenter/` on your FAT32 USB drive:

```sh
cp contrib/startstop-off/startstop_off.jar /path/to/usb/modcenter/
```

Then run the normal `MIB3OI_POST_SCRIPT` SWDL update and reboot. Within ~25–30 seconds, the Auto Start-Stop icon on the head unit should turn OFF automatically.

### Disable / Remove
- **Temporarily pause**: Plug in any FAT32 USB drive with an empty `mib3shim.disable` file in the root.
- **Remove permanently**: Delete `startstop_off.jar` from `/path/to/usb/modcenter/`, re-run the `MIB3OI_POST_SCRIPT` SWDL update (which removes `/data/moi3-modcenter/startstop_off.jar`), and reboot.

## Building from Source

Requires Docker (uses `amazoncorretto:8-alpine-jdk` to target Java 8 / classfile `52.0`), or a local JDK 8 with `USE_LOCAL_JDK=1`:

```sh
sh contrib/startstop-off/build.sh
# or with a local JDK 8:
USE_LOCAL_JDK=1 sh contrib/startstop-off/build.sh
```

## Disclaimer

**Install and use at your own risk.** Provided **AS IS**, without warranty of any kind, under **GPL-3.0-or-later**. Only tested on a **2024 US-spec VW Golf Mk8 GTI SE (`5H0035877D`, HW `H67`, SW `1990`)**. Always verify compatibility and legal/safety requirements in your jurisdiction before use.
