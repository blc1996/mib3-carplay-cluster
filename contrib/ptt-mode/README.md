# Optional: Steering-Wheel Voice Button (PTT) → Cycle Driving Mode (`ptt_mode.jar`)

> **Language:** English | [简体中文](README.zh-CN.md)

An **optional, opt-in, RAM-only** Java 8 Instrumentation Agent that attaches to `de.vw.mib.MIBMain` and remaps **short-press** of the steering-wheel Voice button (PTT) to **cycle Driving Modes** — suppressing native VW voice assistant prompts/tones while **preserving long-press CarPlay Siri** (and short-press Siri dismissal). No SFD2 unlock, no coding changes, and no OEM `.jar` patching on disk.

Tested end-to-end on a **2024 US-spec VW Golf Mk8 GTI SE (Device `5H0035877D`, HW `H67`, SW `1990`, SFD2-locked, no GEM)**.

> **Default state:** **Disabled (opt-in only).** Unless you explicitly copy `ptt_mode.jar` into your USB drive's `modcenter/` directory, the steering-wheel Voice button retains stock behavior.

## How It Works

1. `contrib/mib3-lg-toolbox/modcenter.py` attaches `ptt_mode.jar` to `MIBMain` via HotSpot Attach (`SIGQUIT` → `/tmp/.java_pid<pid>`) roughly 20 seconds after the HMI process starts.
2. Using pure JDK 8 reflection (no proprietary libraries bundled), the agent registers two `DSIProxyInterceptor` hooks via `DSIServiceLocator`:
   - `DSIKeyPanelListener[0]` (`updateKey2`, `kbd=4`, `keyId=50`, `valid=1`) — intercepts steering-wheel Voice (PTT) presses while passing every other button straight through.
   - `DSICarplay2Listener[0]` (`updateMode`, `AppStateID=3`) — pass-through observer tracking whether Siri (`owner=2`) or native speech (`owner=1`) is currently active.
3. Press behavior:
   - **Short-press (`< 600 ms`)**: Swallows press/release (native VW voice never opens, zero tone or audio duck) and cycles available driving profiles via `CarDrivingModeAPI$Requests.setCurrentProfile` (reads live availability dynamically; on the tested GTI SE: **`Comfort (1) → Sport (3) → Custom (7) → Eco (5) → Comfort (1)`**). Includes a 350 ms debounce.
   - **Long-press (`≥ 600 ms`)**: Sends `DSICarplay2.requestSIRIAction(0 → 1)` to launch CarPlay Siri, and `requestSIRIAction(2)` on release (matching OEM timing).
   - **While Siri / native speech is active**: Passes PTT straight through so short-press cancels Siri normally.

## Safety Guarantees

- **Kill-switch & safe mode**: Checks `/data/moi3-modcenter/safemode` and USB `mib3shim.disable` dynamically on every PTT press; when active, passes all presses straight through to OEM logic.
- **Fail-open**: Any unexpected exception inside the interceptor defaults to returning `Boolean.TRUE` (pass-through) so steering-wheel buttons can never get stuck.
- **Pure RAM-only**: `Can-Redefine-Classes: false`, `Can-Retransform-Classes: false`, zero OEM files modified on disk.
- **Bounded logging**: Writes key actions and profile switches to `/data/moi3-modcenter/agent/ptt_mode.log` (capped at 1,000 lines / 128 KB).

## Enable / Disable

### Enable (opt-in)
Before running the SWDL update, copy `ptt_mode.jar` into `modcenter/` on your FAT32 USB drive:

```sh
cp contrib/ptt-mode/ptt_mode.jar /path/to/usb/modcenter/
```

Then run the normal `MIB3OI_POST_SCRIPT` SWDL update and reboot. Wait ~30 s after boot before testing.

### Disable / Remove
- **Temporarily pause**: Plug in any FAT32 USB drive with an empty `mib3shim.disable` file in the root.
- **Remove permanently**: Delete `ptt_mode.jar` from `/path/to/usb/modcenter/`, re-run the `MIB3OI_POST_SCRIPT` SWDL update (which removes `/data/moi3-modcenter/ptt_mode.jar`), and reboot.

## Building from Source

Requires Docker (uses `amazoncorretto:8-alpine-jdk` to target Java 8 / classfile `52.0`), or a local JDK 8 with `USE_LOCAL_JDK=1`:

```sh
sh contrib/ptt-mode/build.sh
# or with a local JDK 8:
USE_LOCAL_JDK=1 sh contrib/ptt-mode/build.sh
```

## Disclaimer

**Install and use at your own risk.** Provided **AS IS**, without warranty of any kind, under **GPL-3.0-or-later**. Only tested on a **2024 US-spec VW Golf Mk8 GTI SE (`5H0035877D`, HW `H67`, SW `1990`)**. Always verify compatibility and legal/safety requirements in your jurisdiction before use.
