# MIB3 CarPlay Cluster

> **语言:** [English](README.md) | 简体中文

这是一个让 Apple CarPlay 在大众 Digital Cockpit（全液晶仪表）内与中控屏**同时运行**的 Mod：它会接管原车车机发往仪表的地图视频流，替换为 iPhone 生成的 CarPlay 副屏（Alt Screen）地图流并显示在仪表盘上。

> **免责声明：** **安装与使用风险自负。** 本软件通过 root/`ptrace` 向运行中的车机进程（`carplay`）注入代码，并可选安装开机 hook。仅在下方列出的软硬件版本上完成实测——详见[免责声明](#免责声明)。

## Golf Mk8 / MQB Evo 分支亮点

本分支新增了完整的 **大众 Golf Mk8（MQB Evo，MIB3 LG / MOI3）** 支持——已在 **2024 美规 Golf Mk8 GTI SE（零件号 `5H0035877D`，硬件 `H67`，软件 `1990`，控制单元硬件 `H49` / 软件 `2103`，SFD2 锁定，无 GEM 权限）** 上实测通过：

| 双屏夜间模式 | 仪表盘特写 |
| :---: | :---: |
| ![](docs/images/golf8-dual-screen-night.jpg) | ![](docs/images/golf8-cluster-night.jpg) |

相对上游 [`aslaniar/mib3-carplay-cluster`](https://github.com/aslaniar/mib3-carplay-cluster) 的主要改进：

- **Golf Mk8 / MQB Evo 网络适配**：自动探测 `eth0.3`（VLAN 3）与 RSI 推流端点，设置 `SO_PRIORITY=3`（802.1Q PCP 3）与 **`IPV6_MULTICAST_HOPS=255`**（MQB Evo 网关转发组播包所必需），采用 1 kHz 单调毫秒 RTP 时间戳、每个 IDR 前插入 PAT+PMT+PCR，以及从原厂流继承 `seq`/`PCR`/`PTS`。
- **动态捕获 `AirPlayReceiverSession` 偏移**：不再仅依赖上游基于 `MU0883` 硬编码的 `0x478`（`pairVerifySession`）和 `0x268`（`aesKey`）结构体偏移，[`src/shim/mib3shim.c`](src/shim/mib3shim.c) 中的 `discover_session_security_offsets()` 会在运行时扫描 `AirPlayReceiverSessionSetHomeKitSecurityContext` 与 `AirPlayReceiverSessionSetSecurityInfo` 的实时 AArch64 指令来动态解析这两个偏移（仅在匹配失败时回退到 `0x478` / `0x268`），以提升跨 MIB3 固件版本的兼容性。
- **更快、更干净的接管切换**：使用保留渲染表面的 RSI 解绑请求（`POST {"streamParameters":{}}`，失败自动回退 `DELETE`），调试端口 `54321` 关闭时快速退出，并将 **`target_env.py` 合并为单次 `ptrace` 批量注入**（一次附加即可写入全部 14 个参数，稳态 30 fps 零丢帧）。
- **Shim 崩溃修复与 U 盘急停开关**：修复了 `AirPlayInfoArrayAddScreenDisplay` 中 `CFMutableArrayRef *` 解引用问题和 `dictionary_read_integer` 中 `CFDictionaryGetInt64` 默认参数 bug。默认启用，插上根目录含 **`mib3shim.disable`** 的任意 FAT32 U 盘即可即时关闭。
- **无 GEM 持久化开机启动**：新增 [`src/control/cluster_manager.py`](src/control/cluster_manager.py)（4 次启动安全模式熔断、PID 变化自动重注、U 盘急停开关）以及开源的 [`contrib/mib3-lg-toolbox/`](contrib/mib3-lg-toolbox/) 集成脚本（`prework_btapp.sh` root 开机 hook）。本仓库不分发任何原厂固件或 SWDL 载荷。
- **可选自动启停默认关闭（`contrib/startstop-off/`）**：默认不启用（需手动 opt-in）的纯内存 Java 8 Agent，挂载到 `MIBMain` 后在每个点火周期自动关闭一次自动启停（无需 SFD2 解锁、不改磁盘 `.jar`、不抢手动开启、支持 `mib3shim.disable` 急停）。
- **Golf Mk8 仪表安全区优化与始终夜间模式（`MIB3_SHIM_NIGHT=1`）**：`VA2 = 416,56,448,336` 在全局路线视图下完整避开左右双圆盘及上下信息栏，同时保持 `classification=2`；`MIB3_SHIM_NIGHT=1` 可让仪表地图独立保持深色模式而不影响中控屏日夜切换（并修复了上游 `command_set_night_mode()` 的崩溃 bug）。
- **可选方向盘语音键（PTT）短按切驾驶模式（`contrib/ptt-mode/`）**：默认不启用（需手动 opt-in）的纯内存 Java 8 Agent，将短按语音键替换为循环切换驾驶模式（`Comfort → Sport → Custom → Eco → Comfort`），屏蔽原厂 VW 语音且保留长按 CarPlay Siri。

完整技术差异、安装实拍图与日常使用技巧请见 **[`docs/golf-mk8-guide.zh-CN.md`](docs/golf-mk8-guide.zh-CN.md)**；关于 root 开机 hook、`ptrace` 注入与 GOT/PLT 修补的底层原理请见 **[`docs/how-it-works.zh-CN.md`](docs/how-it-works.zh-CN.md)**。

---

本 Mod 已在实车上测试并日常行驶。原版 MQB Classic（Passat/Arteon）实拍图：
![](docs/images/cluster.JPG)

计划中的后续特性：
- 免 root 安装
- UI 选项（开关、转向卡片等）

## 工作组件

| | |
| --- | --- |
| **Shim** | 在运行中的 `carplay` 进程内拦截三个 CarPlay 库接口，向 iPhone 宣告第二块屏幕（type 111）作为仪表副屏，接收并解密视频流，再将 H.264 access units 送往本地 socket。 |
| **Sender** | 将每个 access unit 重新封装为 MPEG-TS 并按节奏发送到仪表盘的 RTP 组播地址，经由车载以太网传输。 |
| **Supervisor** | 常驻守护进程。手机开始推流时接管仪表盘 UDP 端口；会话结束时把端口还给原车系统。 |
| **Lifecycle Manager** | 可选组件（`src/control/cluster_manager.py`）：等待 `carplay` 与 RSI 就绪后调用 `up.sh`，在 PID 变化时自动重注，维护 4 次启动安全模式熔断，并响应 `mib3shim.disable`。 |

## 环境要求

**需要车机 root 权限。** Shim 通过 `ptrace` + `dlopen` + GOT 槽位修补加载到运行中的 `carplay` 进程内，这必须具备特权。

本仓库**不包含、不描述也不要求任何提权/获取 root 的方法**。`up.sh` 启动时会检查 root 权限，若不具备则直接退出。

实测机型：
- VW MIB3 (LG)，固件 train `MOI3_EU_VW_R8830L_MU0883`，零件号 `3G8919360AR`（上游，MQB Classic）。
- **2024 美规 VW Golf Mk8 GTI SE** — 零件号 `5H0035877D`，硬件 `H67`，软件 `1990`，控制单元硬件 `H49`，控制单元软件 `2103`，导航数据库 `22.12`（MIB3 LG / MOI3，MQB Evo，SFD2 锁定）（本分支）。

磁盘上的 CarPlay 与导航程序均未被修改：shim、sender 和 supervisor 全部严格运行在 RAM（`/tmp` 与 `/dev/shm`）中。如需通过 `MIB3-LG-Toolbox` 实现开机自动启动，请参阅 [`docs/golf-mk8-guide.zh-CN.md`](docs/golf-mk8-guide.zh-CN.md)。

## 目录结构

```
up.sh                  一键启动脚本（需要 root）
src/shim/              拦截层：三个 seam、type-111 宣告、接收解密与导航文字过滤（mib3navtext.c）
src/sender/            Path B 发送端：MPEG-TS 重封装与仪表组播发送
src/wheel/             方向盘缩放按键监听（只读 RSI）
src/control/           常驻 supervisor、cluster_manager.py、CLI 与 RSI 切换逻辑
src/inject/            针对运行中 carplay 的 ptrace + dlopen 加载器与批量 target_env.py
contrib/mib3-lg-toolbox/
                       开源的 modcenter.py / bridge.py 集成脚本（MIT）
contrib/startstop-off/ 可选（默认关闭）的纯内存自动启停默认关闭 Java agent（GPL-3.0-or-later）
contrib/ptt-mode/      可选（默认关闭）的纯内存方向盘语音键切驾驶模式 Java agent（GPL-3.0-or-later）
tools/                 分析工具：PES/TS 提取、SPS dump、AU 边界检查与报告
tests/                 测试台架、单元测试及 H.264 回放样本
bin/                   测试与 up.sh 校验 MD5 的预编译 aarch64 二进制
docs/                  Golf Mk8 指南、原理解析文档、中文译文与截图
```

## 从源码构建

车机运行 aarch64 架构及自带 glibc（≤ 2.23）且无 CRT，因此每个工具都有自己的 `_start`，使用 `-nostdlib` 链接到车机库（在无 `R8830L_ROOTFS` 时使用生成的 `GLIBC_2.17` 链接桩）。

预编译二进制位于 `bin/`。如需自行编译 `src`，请先安装 Clang 和 lld，然后执行：

```sh
sh src/shim/build.sh     # -> bin/mib3shim.so
sh tools/build.sh        # -> bin/mib3clusterstream, bin/mib3wheel
```

重新编译后，请同步更新 `up.sh`、`src/control/push_kit.sh` 与 `src/inject/run_inject.sh` 中的 MD5 校验值。

## 安装与运行

```sh
# 将本目录复制到中控台 U 盘，然后在 root shell 中执行：
sh up.sh
```

`up.sh` 会将组件暂存到 `/tmp/kit`，校验三个预编译二进制的 MD5，将 shim 注入运行中的 `carplay`，通过单次 `ptrace` 批量写入全部 14 个参数，并启动 supervisor（支持重复执行）。

```sh
sh /tmp/kit/pathbctl status     # 查看 supervisor 当前状态与原因
sh /tmp/kit/pathbctl release    # 将仪表盘交回原车地图
sh /tmp/kit/pathbctl stop       # 停止 supervisor
```

Golf Mk8（无 GEM / 未解锁 SFD2）的持久化开机自启步骤请见 **[`docs/golf-mk8-guide.zh-CN.md`](docs/golf-mk8-guide.zh-CN.md)**。

### 可选：自动启停默认关闭

此功能**默认不启用**。如需在使用 `MIB3-LG-Toolbox` 安装时启用，可在运行 SWDL 前手动将 `startstop_off.jar` 复制到 FAT32 U 盘的 `modcenter/` 目录：

```sh
cp contrib/startstop-off/startstop_off.jar /path/to/usb/modcenter/
```

工作原理、卸载方法与构建步骤请见 [`contrib/startstop-off/README.zh-CN.md`](contrib/startstop-off/README.zh-CN.md)。

### 可选：方向盘语音键短按切驾驶模式

此功能**默认不启用**。如需在使用 `MIB3-LG-Toolbox` 安装时启用，可在运行 SWDL 前手动将 `ptt_mode.jar` 复制到 FAT32 U 盘的 `modcenter/` 目录：

```sh
cp contrib/ptt-mode/ptt_mode.jar /path/to/usb/modcenter/
```

按键逻辑、卸载方法与构建步骤请见 [`contrib/ptt-mode/README.zh-CN.md`](contrib/ptt-mode/README.zh-CN.md)。

## 日志与诊断

所有运行时日志均位于内存中（无闪存磨损）：

- `/tmp/mib3shim.log` — shim hook 解析情况、动态捕获的 `AirPlayReceiverSession` 偏移与 CarPlay 副屏流统计。
- `/tmp/kit/up.log` — `up.sh` 暂存、MD5 校验、注入以及 `target_env.py` 输出。
- `/dev/shm/pathb_daemon.log`、`/dev/shm/pathb_sender.log`、`/dev/shm/pathb_deliver.log` — supervisor 端点探测、RSI 切换及发送端帧率/丢包统计。
- `/dev/shm/mib3-cluster-mgr/manager.log` — `cluster_manager.py` 生命周期事件、安全模式计数与 U 盘急停状态。
- `/data/moi3-modcenter/modcenter.log` — Mod Center 守护进程日志（使用 `contrib/mib3-lg-toolbox/` 时）。
- `/data/moi3-modcenter/agent/startstop.log` — 可选自动启停 Agent 日志（仅在启用 `startstop_off.jar` 时存在）。
- `/data/moi3-modcenter/agent/ptt_mode.log` — 可选方向盘语音键切驾驶模式 Agent 日志（仅在启用 `ptt_mode.jar` 时存在）。

快捷状态查看与日志打包：

```sh
sh /tmp/kit/pathbctl status
/usr/bin/python2.7 -B /data/moi3-modcenter/src/control/cluster_manager.py cmd logs
```

按需启用的 U 盘诊断标记（使用 `contrib/mib3-lg-toolbox/modcenter.py` 安装时可用；无需 SSH 或 GEM，默认不生效）：

- **`DEBUG_DUMP`**：在 FAT32 U 盘根目录放置空文件 `DEBUG_DUMP` 并运行 SWDL，可在不修改 `/data/moi3-modcenter` 的情况下导出 `CLUSTER-DEBUG-<timestamp>/`（含 `carplay_usb_diag.txt`，记录 `dmesg`、USB/Hub、`iAP2d`/`ncm0` 与 coredump 诊断信息）。
- **`LIVE_DUMP`**：在正常启动时插入根目录含空文件 `LIVE_DUMP` 的 FAT32 U 盘，会在约 35 s 与 105 s 时各采集一份 `CLUSTER-LIVE-<timestamp>/` 快照，包含 `--probe` 输出以及原始 `eth0` L2 组播抓包（`eth0_42800.txt` / `eth0_42800.bin`）。

## 致谢

感谢以下项目与作者为本项目提供基础或参考：

- **[aslaniar/mib3-carplay-cluster](https://github.com/aslaniar/mib3-carplay-cluster)** — 本分支基于的上游项目。
- **[bolo9823/MIB3-LG-Toolbox](https://github.com/bolo9823/MIB3-LG-Toolbox)** — `contrib/mib3-lg-toolbox/` 所适配的 MIT 许可 Mod Center 基础项目。
- **[luka-dev/mib2q-carplay-rgi](https://github.com/luka-dev/mib2q-carplay-rgi)** — 较老车机平台的可用实现，用作排查实现差异的参考对照。
- **[f-io/LIVI](https://github.com/f-io/LIVI)** — 仪表副屏显示列表与加密视频流格式的研究参考。
- **[omonob/MHI2-Carplay-Maps](https://github.com/omonob/MHI2-Carplay-Maps)** — 仪表接管 supervisor 设计、连接成功但无画面时的重试机制以及信息卡片几何布局参考。

本仓库不分发任何 LG、大众或 Apple 的专有代码。`libAirPlay.so`、`NmeSDK` 与 `carplay` 二进制均为专有文件，不在本仓库内。

## 免责声明

**安装与使用风险自负。** 本软件按**“原样”（AS IS）**提供，不附带任何明示或暗示的担保。它需要 root 权限，通过 `ptrace` 向运行中的 `carplay` 进程注入代码，并在配合 `contrib/mib3-lg-toolbox/` 使用时向车机安装开机 hook。本项目仅在上方列出的软硬件版本上完成实测（本分支：`5H0035877D`、HW `H67`、SW `1990`；上游：`3G8919360AR`、`MU0883`）。你需自行承担车机稳定性、车辆质保、法规合规以及行车安全方面的全部风险——驾驶时切勿仅依赖实验性仪表投屏。

## 许可证

GPL-3.0-or-later — 详见 `LICENSE`。`contrib/mib3-lg-toolbox/` 下的脚本保留上游 `bolo9823/MIB3-LG-Toolbox` 的 MIT 许可证。
