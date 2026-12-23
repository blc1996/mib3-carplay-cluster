# How It Works: From Root Boot Hook to Live CarPlay Cluster Streaming

> **Language:** English | [简体中文](how-it-works.zh-CN.md)

This page explains **how** `mib3-carplay-cluster` achieves persistent, RAM-only CarPlay Apple Maps streaming on a **2024+ SFD2-locked VW Golf Mk8 (MIB3 LG / MOI3)** — from getting root execution on boot without GEM access, to injecting into the live `carplay` process via `ptrace`, patching GOT/PLT call slots, dynamically discovering session offsets, and handing off the cluster video stream.

## End-to-End Architecture

```mermaid
flowchart TD
    A["1. One-Time SWDL Install (root via Service Mode)"] --> B["Copies kit to /data/moi3-modcenter/ and hooks /lge/app_rw/bt/prework_btapp.sh"]
    B --> C["2. Normal Boot (btapp.service with PermissionsStartOnly=yes)"]
    C --> D["bootcount >= 4 safe-mode check -> systemd-run --no-block moi3-cluster-manager"]
    D --> E["3. Staging & SMACK (cluster_manager.py -> up.sh -> run_inject.sh)"]
    E --> F["Copy mib3shim.so to /dev/shm/, chsmack common::lib, add /smack/load2 rules"]
    F --> G["4. Live Injection into carplay (no restart, RAM-only)"]
    G --> H["inject.py: ptrace + dlopen(/dev/shm/mib3shim.so)"]
    H --> I["inject_shim.py: patch GOT/PLT slots (3 AirPlay seams + 3 nav-text hooks)"]
    I --> J["target_env.py: single batched ptrace calling setenv() for 14 knobs"]
    J --> K["5. Runtime Streaming (type-111 alt screen)"]
    K --> L["discover_session_security_offsets() + decrypt H.264 AUs -> local socket"]
    L --> M["mib3clusterstream: RSI handover + MPEG-TS/RTP on eth0.3 (PCP 3, hop=255) -> Cluster"]
```

---

## 1. Getting Root Execution on Boot Without GEM or SFD2 Unlock

- **Why SFD2 does not block this:** On 2024+ VW vehicles, SFD2 gates *diagnostic coding and adaptations* (such as enabling the Green Engineering Menu in module `5F`). However, Service Mode **SWDL** (`Software update/versions`) still executes signed/compatible installer post-scripts as `root` (UID 0) directly on the head unit's Linux CPU.
- **Finding a root boot hook (`bridge.py`):** In [`contrib/mib3-lg-toolbox/bridge.py`](../contrib/mib3-lg-toolbox/bridge.py), `pick_hook()` and `service_runs_root()` inspect enabled `systemd` units for writable scripts under `/lge/app_rw/` that `systemd` runs as UID 0. On 2024+ Golf Mk8 firmware (`SW 1990`), `wlan_startup.sh` and `btapp_boot.sh` drop to unprivileged users, **but `btapp.service` declares `PermissionsStartOnly=yes` with `ExecStartPre=/bin/sh /lge/app_rw/bt/prework_btapp.sh`**. Because of `PermissionsStartOnly=yes`, `systemd` executes `prework_btapp.sh` as `root` *before* dropping privileges for the main Bluetooth daemon.
- **Safe, atomic installation:** `AppRW` temporarily remounts `/lge/app_rw` read-write, `atomic_replace()` writes a temp file preserving the original file mode, `uid`, `gid`, and SMACK extended attributes (`xattrs`), renames it into place, verifies readback, and remounts `/lge/app_rw` read-only.
- **Non-blocking launch & circuit breaker:** Inside `prework_btapp.sh`, the injected block (from [`contrib/mib3-lg-toolbox/modcenter.py`](../contrib/mib3-lg-toolbox/modcenter.py)):
  1. Increments `/data/moi3-modcenter/bootcount`. If **4 consecutive boots** fail to finish cleanly, it creates `/data/moi3-modcenter/safemode` and skips launching mods automatically.
  2. Launches `cluster_manager.py` asynchronously via `/usr/bin/systemd-run --quiet --no-block --unit=moi3-cluster-manager ... >/dev/null 2>&1 || :`, so Bluetooth startup is never delayed or broken even if something fails.

---

## 2. Why RAM-Only `ptrace` Injection (No Disk Patching, No Service Restart)

- **No OEM files modified:** The root filesystem, `carplay`, `libAirPlay.so`, and navigation binaries are never touched on disk. Everything injected lives strictly in `/dev/shm`, `/tmp`, and process memory — a reboot completely resets the runtime state (and plugging in a USB stick with `mib3shim.disable` stops it immediately).
- **Why not `LD_PRELOAD` + restart:** On MIB3, restarting `carplay.service` triggers a head-unit reboot. Live `ptrace` injection loads the shim into the already-running `carplay` process with zero restarts.
- **SMACK mandatory access control:** The head unit runs Linux SMACK. Before injecting, [`src/inject/run_inject.sh`](../src/inject/run_inject.sh):
  - Labels `/dev/shm/mib3shim.so` as `common::lib` via `chsmack` so `carplay` (running as `carplay::app`) is allowed to map it.
  - Writes additive in-memory access rules to `/smack/load2` granting `carplay::app` access to `common::bin` and `_`.
  - Deletes any pre-existing `/tmp/mib3shim.log` before injection so the shim creates it itself under the `carplay::app` label (a root-created file would inherit `common::bin`, silently leaving the log empty).

---

## 3. Inside the 3-Stage Live Injection

Once [`src/control/cluster_manager.py`](../src/control/cluster_manager.py) sees `carplay`, `multi-screen-server`, and the local RSI endpoint (`127.0.0.1:49600`) running, it invokes `up.sh`, which runs three Python 2.7 steps in [`src/inject/`](../src/inject/):

### Stage 1: `inject.py` — `ptrace` + `dlopen`
- Attaches to **every thread** in `/proc/<pid>/task` (`carplay` is multi-threaded; attaching only the main thread risks catching stray stops).
- Resolves `dlopen` inside `carplay` by comparing the load base of `libdl-2.23.so` in itself vs `/proc/<pid>/maps` (glibc 2.23 keeps `dlopen` in `libdl`, not `libc`).
- Writes `"/dev/shm/mib3shim.so\0"` to a safe scratch region on the target's `[stack]` via `/proc/<pid>/mem`.
- Sets AArch64 registers (`X0 = path_ptr`, `X1 = RTLD_NOW`, `PC = dlopen`, **`LR = 0`**). Because the stack is non-executable (`rw-`), putting a `BRK` stub there would fault with `SEGV_ACCERR`; setting `LR = 0` lets `dlopen` trap cleanly back to the tracer upon return.
- Restores the original registers and detaches all threads. `mib3shim.so` is now mapped inside `carplay`, but inert until its call slots are patched.

### Stage 2: `inject_shim.py` — GOT/PLT Slot Patching
A late-`dlopen()`'d library lands **last** in dynamic symbol lookup order, so normal ELF interposition would never run — every call would still hit the real LG/Apple functions. `inject_shim.py` solves this by computing the exact `R_AARCH64_JUMP_SLOT` addresses from the on-disk ELF headers plus live `/proc/<pid>/maps` bases, overwriting those GOT pointers via `/proc/<pid>/mem`, and **reading every slot back to verify**:

- **3 AirPlay seams** (advertising the second display, shaping `/info`, and intercepting session setup):
  - `AirPlayInfoArrayAddScreenDisplay` (GOT in `libCarPlayAppFramework.so`)
  - `AirPlayCopyServerInfo` (GOT in `libAirPlay.so`)
  - `AirPlayReceiverSessionSetup` (GOT in `libAirPlay.so`)
- **3 `carplay` nav-text hooks** (`connect`, `send`, `close` -> `mib3_nt_connect` / `mib3_nt_send` / `mib3_nt_close` from `mib3navtext.c`):
  - `carplay` is built with `BIND_NOW` + `PIE`, so its GOT slots already hold resolved addresses (from `libpthread-2.23.so` cancellable wrappers on glibc <= 2.33). Patching them drops redundant text guidance messages sent to `simplenav` over `/tmp/Simple_Socket`.
  - The shim exports them under `mib3_nt_*` names so the shim's own helper sockets never recurse through the gate.

### Stage 3: `target_env.py` — Batched `setenv()`
Instead of attaching 14 separate times (20–45 s), `target_env.py` attaches **once** via `ptrace` and calls glibc's `setenv()` for all 14 `MIB3_SHIM_*` knobs (such as URL, FPS, safe area, and sink mode). Using `setenv()` rather than `putenv()` is critical because `setenv()` copies strings onto the heap, whereas `putenv()` would keep a dangling pointer into temporary stack scratch memory.

---

## 4. Dynamic Offset Discovery, Decryption & Cluster Handover

1. **Dynamic `AirPlayReceiverSession` offset discovery (`src/shim/mib3shim.c`):**
   - To decrypt the phone's type-111 H.264 stream, the shim needs `pairVerifySession` and `aesKey` inside the opaque `AirPlayReceiverSession` struct.
   - Instead of relying solely on upstream's hardcoded `0x478` / `0x268` offsets from `MU0883`, `discover_session_security_offsets()` inspects live AArch64 instructions inside `libAirPlay.so` at runtime:
     - Scans `AirPlayReceiverSessionSetHomeKitSecurityContext` for matching `ldr Xt, [Xn, #imm]` + `str Xt, [Xn, #imm]` on the same base register (`session_pair_verify_offset`).
     - Scans `AirPlayReceiverSessionSetSecurityInfo` for adjacent `add Xd, Xn, #imm12` + `add Xd, Xn, #(imm12 + 0x10)` instructions (`session_aes_key_offset`, 16-byte key + 16-byte IV).
     - Falls back to `0x478` / `0x268` only if a pattern is not found, and logs the discovered offsets to `/tmp/mib3shim.log`.
2. **Out-of-process streaming (`pathb_daemon.sh` + `bin/mib3clusterstream`):**
   - The shim decrypts H.264 access units and forwards them over a local socket to `bin/mib3clusterstream`, keeping MPEG-TS muxing and networking safely outside `carplay`.
   - `pathb_daemon.sh` auto-detects the cluster VLAN (`eth0.3` on Golf Mk8 vs `eth0.5` on MQB Classic) and queries local RSI (`http://127.0.0.1:49600/displaymanagement/streamParameters`) for the multicast destination and UDP port.
   - On stream start, it detaches the OEM nav surface (`POST /displaymanagement/renderingSurfaces/<id> {"streamParameters":{}}`), seeds `seq`/`PCR`/`PTS` from the OEM stream, and paces MPEG-TS/RTP packets onto `eth0.3` with `SO_PRIORITY=3` (PCP 3) and **`IPV6_MULTICAST_HOPS=255`** so the MQB Evo gateway forwards them to the Digital Cockpit Pro.
   - `bin/mib3wheel` watches steering-wheel zoom events via read-only RSI.
   - When CarPlay disconnects — or a USB drive containing `mib3shim.disable` is inserted — the supervisor releases the stream and hands the cluster back to the OEM map.

---

## 5. Optional RAM-Only Auto Start-Stop Default-OFF (`startstop_off.jar`)

Because tapping the Start-Stop icon on the touchscreen sends an authorized message from the head unit's Java HMI (`de.vw.mib.MIBMain`) rather than requiring diagnostic coding, disabling Auto Start-Stop on boot does **not** need SFD2 unlock or any on-disk `.jar` edits:

1. **Opt-in HotSpot Attach**: If the user copies [`contrib/startstop-off/startstop_off.jar`](../contrib/startstop-off/README.md) into `modcenter/`, `modcenter.py` sends `SIGQUIT` to `MIBMain`, connects to its HotSpot Attach UNIX socket (`/tmp/.java_pid<pid>`), and loads the agent ~20 seconds after HMI startup (skipped if absent or in `safemode`).
2. **OSGi & `ASLClientAPI` reflection**: The agent resolves `ServiceManager.bundleContext` → `ASLClientAPIRegistry` using pure JDK 8 reflection (`setAccessible(true)` for package-private `*Impl`/`*Bridge` classes) and subscribes to:
   - `CarEcoViewOptionsAPI` (`updateEA`) to detect when Start-Stop becomes ready (`existent=true`, `available=true`, `restriction=0`) and re-arm across sleep/wake ignition cycles (`true -> false`).
   - `CarShortcutMenuAPI` (`updateStartStopActivation`) to track current ON/OFF state.
3. **One-shot per cycle + kill-switch**: Once Start-Stop is ready and ON, it waits 1.5 s and invokes `CarShortcutMenuAPI.requests().requestStartStopActivation(resp, false)`. After confirming OFF, it marks the cycle done (never fighting manual re-enables) and honors `mib3shim.disable` and `safemode`.

---

Back to: **[README](../README.md)** | **[Golf Mk8 Guide](golf-mk8-guide.md)** | **[MIB3-LG-Toolbox Integration](../contrib/mib3-lg-toolbox/README.md)**
