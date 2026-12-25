# Golf Mk8（MQB Evo）适配与持久化指南

> **语言:** [English](golf-mk8-guide.md) | 简体中文

本分支扩展了 **[aslaniar/mib3-carplay-cluster](https://github.com/aslaniar/mib3-carplay-cluster)**，使其可运行于搭载 **MIB3 LG / MOI3** 的 **大众 Golf Mk8（MQB Evo）** 车机——包括 **2024+ SFD2 锁定且无法进入 GEM（工程菜单）** 的车辆。

关于 root 开机 hook、SMACK 标签、`ptrace` 注入以及 GOT/PLT 修补的底层原理，请参阅 **[原理解析](how-it-works.zh-CN.md)**。

已在 **2024 美规 VW Golf Mk8 GTI SE（MIB3 LG / MOI3，SFD2 锁定）** 上完成无线 CarPlay、日夜模式自动切换以及方向盘缩放按键的端到端实车验证。

| 双屏夜间模式 | 仪表盘特写 |
| :---: | :---: |
| ![Golf Mk8 dual-screen CarPlay cluster in night mode](images/golf8-dual-screen-night.jpg) | ![Golf Mk8 Digital Cockpit Pro showing Apple Maps in night mode](images/golf8-cluster-night.jpg) |

---

## 实测车型与固件版本

| 字段 | 数值 |
| :--- | :--- |
| **车型** | 2024 美规 VW Golf Mk8 GTI SE（MQB Evo，MIB3 LG / MOI3，SFD2 锁定，无 GEM） |
| **设备零件号（Device part number）** | `5H0035877D` |
| **硬件版本（Hardware）** | `H67` |
| **软件版本（Software）** | `1990` |
| **控制单元硬件（Control unit hardware）** | `H49` |
| **控制单元软件（Control unit software）** | `2103` |
| **导航数据库（Navigation database）** | `22.12` |

---

## MQB Classic 与 MQB Evo（Golf Mk8）技术差异与修复

上游 `mib3-carplay-cluster` 基于 MQB Classic（Passat/Arteon `R8830L_MU0883`）开发。要在 Golf Mk8 上稳定出图，本分支包含以下关键修复：

| 模块 | MQB Classic（上游） | Golf Mk8 / MQB Evo（本分支） | 关键原因 |
| :--- | :--- | :--- | :--- |
| **仪表 VLAN 与推流端点** | 写死 `ff14::2:4%eth0.5:42800` | 运行时自动探测（`eth0.3` vs `eth0.5`）并查询实时 RSI `/displaymanagement/streamParameters`（`ip`/`ipAddress` 与 `port`） | Golf Mk8 的 `multi-screen-server` 往 VLAN 3（`%eth0.3`）推流，而非 VLAN 5。 |
| **802.1Q VLAN 优先级** | 未设置（`pcp=0`） | `setsockopt(SO_PRIORITY=3)` | 对齐原厂 `multi-screen-server` 出口 QoS 映射（`vlan_tci=0x6003`，`pcp=3`，`vid=3`）。 |
| **IPv6 组播跳数（Hop Limit）** | 写死 `IPV6_MULTICAST_HOPS=1` | **`IPV6_MULTICAST_HOPS=255`** | **最核心修复。** Golf Mk8 网关把 `ff14::2:4` 转发给 Digital Cockpit Pro 时会将 Hop Limit 减 1，导致 `hop=1` 的包在三层被直接丢弃；原厂发送的是 `hop=255`。 |
| **RTP 与 TS 时钟** | 90 kHz RTP 时间戳；接管时重新起算 `seq`/`PTS` | **1 kHz 单调毫秒 RTP 时间戳**，每个 IDR 前插入 PAT+PMT+PCR，并预继承原厂 `seq` 与 `PCR`/`PTS`（`--seed-seq` / `--seed-pts`） | 与原厂 `TransportStream::process` 线格式一致，避免接管时出现时钟跳变。 |
| **RSI 切换与 Oracle 探测** | `DELETE` 导航 surface；对关闭的 `54321` 端口最多等待 6 s | 使用 `POST /displaymanagement/renderingSurfaces/<id> {"streamParameters":{}}`（保留 `navi-kombi-renderingsurface`，自动回退 `DELETE`）；`54321` 关闭时快速退出 | 交回原厂地图更平滑，接管总耗时更快（从 7.5 s+ 缩短到 ~4 s）。 |
| **Shim Session 偏移** | 硬编码 `MU0883` 的 `pairVerifySession`（`0x478`）与 `aesKey`（`0x268`） | **运行时动态捕获**（`src/shim/mib3shim.c` 的 `discover_session_security_offsets()`）：扫描 `AirPlayReceiverSessionSetHomeKitSecurityContext` 与 `AirPlayReceiverSessionSetSecurityInfo` 的实时 AArch64 指令（仅作 fallback 保留 `0x478` / `0x268`） | 自动适配不同 MIB3 固件版本（如 `0883` vs `1990`）的 `AirPlayReceiverSession` 结构体布局差异，无需手动逆向或重新编译。 |
| **Shim 稳定性** | 将 `displayList` 当作 `CFArrayRef`；把非零默认值当 `OSStatus *` 传给 `CFDictionaryGetInt64`；`command_set_night_mode()` 传错会话指针 | 解引用 `CFMutableArrayRef *inArray`；调用 `CFDictionaryGetInt64` 前先检查 key 是否存在；修复 `command_set_night_mode()` 参数 | 修复 2024 款固件连接 CarPlay 后立即崩溃/断连的问题，并让独立仪表夜间模式稳定可用。 |
| **安全区与夜间模式** | 宽安全区 `0,10,1280,400`；仪表日夜严格跟随车灯总线 | 调优安全区 **`VA2 = 416,56,448,336`**（`classification=2`）+ 独立 **`MIB3_SHIM_NIGHT=1`** 仪表始终深色 | 全局路线视图下完整避开 Digital Cockpit Pro 左右双圆盘与上下栏；白天仪表也可保持深色地图且不影响中控屏。 |
| **Shim 环境变量注入** | 串行执行 14 次 `target_env.py` `ptrace` 附加（耗时 20–45 s） | `target_env.py` **单次批量 `ptrace` 附加** + `/dev/shm/pathb_knobs.pid` 去重 | 消除 `up.sh` 45 s 超时以及无线 CarPlay 抢跑导致的 `fps=15` 和 `601×297` 左半屏 `safeArea` 回退。 |
| **U 盘功能开关** | Opt-in（需存在 `mib3shim.enable`） | **默认启用；通过 `mib3shim.disable` 关闭**（`mib3shim.so` 与 `cluster_manager.py` 双重检查） | 日常使用无需插 U 盘，同时保留即时物理急停开关。 |
| **持久化与安全性** | 每次启动手动运行 `sh up.sh` | `src/control/cluster_manager.py` + `contrib/mib3-lg-toolbox/`（通过 `prework_btapp.sh` root hook） | 每次启动自动拉起，附带 4 次启动安全模式熔断与 PID 变化自动重注；原厂 CarPlay 与导航二进制完全不动（纯 RAM 运行）。 |

---

## 安装与持久化（无需 GEM / 无需解锁 SFD2）

本仓库**不分发**任何原厂固件文件、签名或 SWDL 载荷。如需配合 **[bolo9823/MIB3-LG-Toolbox](https://github.com/bolo9823/MIB3-LG-Toolbox)** 实现开机自启：

### 1. 准备 FAT32 U 盘

1. 下载 **[bolo9823/MIB3-LG-Toolbox](https://github.com/bolo9823/MIB3-LG-Toolbox)**，将 **`MIB3-TOOLBOX-2.7-EN-INSTALL/`** 目录内的文件（`Data/`、`Meta/`、`modcenter/`、`fix_hw_partnumber.sh` 等）复制到 **FAT32** U 盘根目录。
2. 覆盖写入 [`contrib/mib3-lg-toolbox/`](../contrib/mib3-lg-toolbox/) 中的两个开源集成脚本：
   ```sh
   cp contrib/mib3-lg-toolbox/modcenter.py /path/to/usb/modcenter/
   cp contrib/mib3-lg-toolbox/bridge.py    /path/to/usb/modcenter/
   ```
3. 将本仓库的仪表投屏组件复制到 U 盘的 `modcenter/` 目录：
   ```sh
   cp up.sh /path/to/usb/modcenter/
   cp -R bin src /path/to/usb/modcenter/
   ```
4. *（可选）* 如需同时启用**自动启停默认关闭**（默认不启用，详见 [`contrib/startstop-off/README.zh-CN.md`](../contrib/startstop-off/README.zh-CN.md)）：
   ```sh
   cp contrib/startstop-off/startstop_off.jar /path/to/usb/modcenter/
   ```
   以后如需关闭，从 U 盘 `modcenter/` 中删除 `startstop_off.jar` 并重新运行一次 SWDL 即可彻底移除。
5. *（可选）* 如需同时启用**方向盘语音键短按切驾驶模式**（默认不启用，保留长按 Siri，详见 [`contrib/ptt-mode/README.zh-CN.md`](../contrib/ptt-mode/README.zh-CN.md)）：
   ```sh
   cp contrib/ptt-mode/ptt_mode.jar /path/to/usb/modcenter/
   ```
   以后如需关闭，从 U 盘 `modcenter/` 中删除 `ptt_mode.jar` 并重新运行一次 SWDL 即可彻底移除。
6. 安全弹出 U 盘（macOS/Linux 先执行 `sync`）。

> **说明：** 在 2024+ Golf Mk8 固件上，`bridge.py` 会将开机 hook 写入 `/lge/app_rw/bt/prework_btapp.sh`（借助 `btapp.service` 的 `PermissionsStartOnly=yes` 以 root 身份执行）。该 hook 受 `|| :` 和 4 次启动安全模式熔断保护。

### 2. 在车机上执行 SWDL 更新

1. 将 FAT32 U 盘插入车机 USB 口。
2. 长按电源/菜单键进入 **Service mode**，选择 **Software update/versions**。
   ![Service mode menu](images/install-01-service-mode.jpg)
3. 在 **Engineering** 菜单中选择 **Update**。
   ![Engineering update menu](images/install-02-engineering-update.jpg)
4. 选择 U 盘所在端口（`USB1` 或 `USB2`）。
   ![Media selection screen](images/install-03-media-selection.jpg)
5. 确认 `MIB3OI_POST_SCRIPT` 显示为 `Y`，点击 **Start update**。
   ![Update selection screen](images/install-04-select-update.jpg)
6. 在确认弹窗再次点击 **Start update**。
   ![Update confirmation screen](images/install-05-confirm-update.jpg)
7. 等待 `MIB3OI_POST_SCRIPT` 执行完成并显示 **`OK`**。
   ![Update summary OK](images/install-06-update-ok.jpg)
8. 重启车机。之后即可**拔掉 U 盘**——`moi3-cluster-manager` 会在每次正常启动时自动运行。

---

## 日常使用、技巧与急停开关

### 即时 U 盘急停开关（`mib3shim.disable`）
- 不插 U 盘时，仪表投屏功能**默认启用**。
- 如需临时关闭（例如送店保养或排查问题），在**任意 FAT32 U 盘**根目录新建一个空文件 `mib3shim.disable` 并插入车机即可。
- `cluster_manager.py` 与 `mib3shim.so` 都会检测 `/tmp/USB/PORT{1..8}/PART1/mib3shim.disable`：supervisor 会把仪表交回原厂地图并停止运行，shim 则把所有 CarPlay 调用原样透传。

### 日间 / 夜间模式
- `up.sh` 与 `src/control/pathb_daemon.sh` 默认设置 **`MIB3_SHIM_NIGHT=1`**，仅将**仪表盘 CarPlay 地图**强制为深色模式（在 `/info` 中上报 `nightMode=true` 并发送按仪表 UUID 定向的 `mapAppearanceUpdate`/`uiAppearanceUpdate`），完全不影响中控屏自身的日夜外观设置。
- 如需让仪表盘跟随车灯与光线传感器切换，将其改为 `MIB3_SHIM_NIGHT=0`（并在中控屏 CarPlay **设置 → 外观 → 自动** 中设为自动）。

### 转向导航 vs 全局路线（iOS 17.4+）
- Apple Maps 没有提供通过 URL 参数强制锁定仪表为 *车头朝上（Heading-Up）* 的选项。
- 在 **iOS 17.4+** 上，在 Apple Maps 中开始导航后，点击中控屏右上角的**双屏切换按钮**，即可把 *3D 车头朝上逐向导航* 切到仪表盘、*全局路线总览* 留到中控屏。

### 纯地图模式 vs 顶部转向横幅
`up.sh` 与 `src/control/pathb_daemon.sh` 默认使用纯地图模式（`MIB3_SHIM_FPS=30`，`MIB3_SHIM_NIGHT=1`，`VA2 = 0,0,1280,480,416,56,448,336`）：
```text
maps:/car/instrumentcluster/map?showETA=no&maneuverLayout=topAligned&showSpeedLimit=no
```
> **说明：** 在 `1280×480` 的 Digital Cockpit Pro 上，`416,56,448,336` 在全局路线视图下可完整避开左右双圆盘与上下栏，同时宽度 `>= 442 px` 保持 `classification=2`。稳态 `30 fps` 远低于发送端的 `2000 B/ms` 速率上限，可将 `drop` 保持为 `0`、延迟稳定在 `~400–470 ms`，避免 `60 fps` 突发码率导致的丢帧卡顿。
如需启用 Apple Maps 顶部转向横幅，去掉 `MIB3_SHIM_URL` 中的 `/map` 即可（例如 `maps:/car/instrumentcluster?showETA=no&maneuverLayout=topAligned&showSpeedLimit=no`）。也可按需切换 `showETA=yes` 与 `showSpeedLimit=yes`。

### 日志与诊断

车机运行时日志（均存储在 RAM 中，避免闪存磨损）：
- `/tmp/mib3shim.log` — shim hook 解析情况、动态捕获的 `AirPlayReceiverSession` 偏移与副屏流统计。
- `/tmp/kit/up.log` — `up.sh` 暂存、MD5 校验、注入及批量 `target_env.py` 输出。
- `/dev/shm/pathb_daemon.log`、`/dev/shm/pathb_sender.log`、`/dev/shm/pathb_deliver.log` — supervisor 端点探测、RSI 切换及发送端帧率/丢包统计。
- `/dev/shm/mib3-cluster-mgr/manager.log` — `cluster_manager.py` 生命周期事件、安全模式计数与 U 盘急停状态。
- `/data/moi3-modcenter/modcenter.log` — Mod Center 守护进程日志。
- `/data/moi3-modcenter/agent/startstop.log` — 可选自动启停 Agent 日志（仅启用时生成）。
- `/data/moi3-modcenter/agent/ptt_mode.log` — 可选方向盘语音键切驾驶模式 Agent 日志（仅启用时生成）。

在 root shell 下查看状态或打包日志：
```sh
sh /tmp/kit/pathbctl status
/usr/bin/python2.7 -B /data/moi3-modcenter/src/control/cluster_manager.py cmd logs
```

按需启用的 U 盘诊断标记文件（使用 `contrib/mib3-lg-toolbox/modcenter.py` 安装时可用；不存在时不生效）：
- **`DEBUG_DUMP`**：在 FAT32 U 盘根目录放置空文件 `DEBUG_DUMP` 并运行 SWDL，可在不修改 `/data/moi3-modcenter` 的前提下写入 `CLUSTER-DEBUG-<timestamp>/`。
- **`LIVE_DUMP`**：正常启动时插入根目录含空文件 `LIVE_DUMP` 的 FAT32 U 盘，会在约 35 s 与 105 s 时各采集一份 `CLUSTER-LIVE-<timestamp>/` 快照，包含 `--probe` 输出与原始 `eth0` L2 组播抓包（`eth0_42800.txt` / `eth0_42800.bin`）。

---

## 从源码构建

`bin/mib3shim.so` 与 `bin/mib3clusterstream` 均可使用 LLVM `clang` + `lld` 在 macOS 或 Linux 上交叉编译（无固件 rootfs 时会自动生成 `GLIBC_2.17` 链接桩）：

```sh
sh src/shim/build.sh     # -> bin/mib3shim.so      (MD5 81f69cd36c0b8d2ff99dcdbcf4df0430)
sh tools/build.sh        # -> bin/mib3clusterstream (MD5 1afba4cec3b1d72c12bc8409ac336873)
```

> **提示：** 重新编译后，请务必在以下**全部三个位置**更新 MD5 校验值：
> - `up.sh`（`SHIM_PIN` / `SENDER_PIN` / `WHEEL_PIN`）
> - `src/control/push_kit.sh`（`SHIM_WANT` / `SENDER_WANT` / `WHEEL_WANT`）
> - `src/inject/run_inject.sh`（`WANT_MD5`）

---

## 免责声明

**安装与使用风险自负。** 本软件按 **GPL-3.0-or-later**（`contrib/mib3-lg-toolbox/` 为 **MIT**）以**“原样”（AS IS）**提供，不附带任何明示或暗示的担保。它需要 root 权限，通过 `ptrace` 向运行中的 `carplay` 进程注入代码，并在配合 `contrib/mib3-lg-toolbox/` 使用时安装持久化开机 hook。本项目仅在 **2024 美规 VW Golf Mk8 GTI SE（零件号 `5H0035877D`，HW `H67`，SW `1990`，控制单元 HW `H49` / SW `2103`）** 上完成实测。你需自行承担车机稳定性、车辆质保、其他固件版本兼容性及行车安全方面的全部风险。
