# 原理解析：从 root 开机 hook 到实时 CarPlay 仪表投屏

> **语言:** [English](how-it-works.md) | 简体中文

本文简要说明 `mib3-carplay-cluster` 是**如何**在 **2024+ SFD2 锁定的 VW Golf Mk8（MIB3 LG / MOI3）** 上实现持久化、纯内存（RAM-only）CarPlay Apple Maps 仪表投屏的——从无 GEM 权限获取开机 root 执行，到通过 `ptrace` 注入运行中的 `carplay` 进程、修补 GOT/PLT 槽位、动态解析结构体偏移，再到接管并转发仪表视频流。

## 整体架构流程

```mermaid
flowchart TD
    A["1. 一次性 SWDL 安装（Service Mode 下以 root 运行）"] --> B["复制组件至 /data/moi3-modcenter/ 并 hook /lge/app_rw/bt/prework_btapp.sh"]
    B --> C["2. 正常开机启动（btapp.service 开启 PermissionsStartOnly=yes）"]
    C --> D["bootcount >= 4 安全模式检查 -> systemd-run --no-block moi3-cluster-manager"]
    D --> E["3. 暂存与 SMACK 赋权（cluster_manager.py -> up.sh -> run_inject.sh）"]
    E --> F["复制 mib3shim.so 到 /dev/shm/，chsmack common::lib，写入 /smack/load2 规则"]
    F --> G["4. 在线注入 carplay 进程（不重启服务、纯 RAM 运行）"]
    G --> H["inject.py：ptrace + dlopen(/dev/shm/mib3shim.so)"]
    H --> I["inject_shim.py：修补 GOT/PLT 槽位（3 个 AirPlay seam + 3 个导航文字 hook）"]
    I --> J["target_env.py：单次批量 ptrace 调用 setenv() 写入 14 个参数"]
    J --> K["5. 运行时推流（type-111 副屏）"]
    K --> L["discover_session_security_offsets() 动态捕获偏移 + 解密 H.264 AU -> 本地 socket"]
    L --> M["mib3clusterstream：RSI 切换 + MPEG-TS/RTP 经 eth0.3（PCP 3, hop=255）送往仪表"]
```

---

## 1. 无 GEM / 未解锁 SFD2 下如何获得开机 root 执行权限

- **为什么 SFD2 挡不住这条链路：** 在 2024+ 大众车型上，SFD2 限制的是*诊断编码与匹配通道*（例如在 `5F` 模块开启 GEM 工程菜单）。但工程模式下的 **SWDL**（`Software update/versions`）仍然会在车机 Linux CPU 上以 `root`（UID 0）身份执行兼容更新包的安装后脚本。
- **寻找 root 开机 hook（`bridge.py`）：** [`contrib/mib3-lg-toolbox/bridge.py`](../contrib/mib3-lg-toolbox/bridge.py) 中的 `pick_hook()` 与 `service_runs_root()` 会扫描已启用的 `systemd` 服务，寻找位于 `/lge/app_rw/` 下且由 `systemd` 以 UID 0 执行的可写脚本。在 2024+ Golf Mk8（`SW 1990`）固件上，`wlan_startup.sh` 和 `btapp_boot.sh` 都会降权为普通用户执行，**但 `btapp.service` 配置了 `PermissionsStartOnly=yes` 与 `ExecStartPre=/bin/sh /lge/app_rw/bt/prework_btapp.sh`**。因为 `PermissionsStartOnly=yes` 的存在，`systemd` 会先以 `root` 权限运行 `prework_btapp.sh`，之后才降权启动蓝牙主进程。
- **安全、原子化的写入：** `AppRW` 会临时将 `/lge/app_rw` 重新挂载为可写，`atomic_replace()` 先写入保留原始权限、属主/属组以及 SMACK 扩展属性（`xattrs`）的临时文件，重命名覆盖并回读校验，最后再重新挂载为只读。
- **非阻塞拉起与熔断保护：** 写入 `prework_btapp.sh` 的代码块（见 [`contrib/mib3-lg-toolbox/modcenter.py`](../contrib/mib3-lg-toolbox/modcenter.py)）会：
  1. 递增 `/data/moi3-modcenter/bootcount`。若**连续 4 次启动**均未正常完成，则创建 `/data/moi3-modcenter/safemode` 并自动跳过所有 Mod 的启动。
  2. 通过 `/usr/bin/systemd-run --quiet --no-block --unit=moi3-cluster-manager ... >/dev/null 2>&1 || :` 异步拉起 `cluster_manager.py`，确保即使出现异常也不会阻塞或拖垮蓝牙服务。

---

## 2. 为什么采用纯 RAM 的 `ptrace` 注入（不改磁盘文件、不重启服务）

- **不修改任何原厂文件：** 根文件系统、`carplay`、`libAirPlay.so` 以及导航程序在磁盘上完全保持原样。所有注入内容仅存在于 `/dev/shm`、`/tmp` 和进程内存中——重启车机即完全复原（插入含 `mib3shim.disable` 的 U 盘也可即时停用）。
- **为什么不用 `LD_PRELOAD` + 重启：** 在 MIB3 上，重启 `carplay.service` 会触发整台车机重启。使用 `ptrace` 在线注入可以直接把 shim 加载进已经运行的 `carplay` 进程，零重启。
- **Linux SMACK 强制访问控制：** 车机启用了 SMACK。在注入前，[`src/inject/run_inject.sh`](../src/inject/run_inject.sh) 会完成三件事：
  - 使用 `chsmack` 将 `/dev/shm/mib3shim.so` 标记为 `common::lib`，允许标签为 `carplay::app` 的 `carplay` 进程映射它。
  - 向 `/smack/load2` 写入内存访问规则，允许 `carplay::app` 访问 `common::bin` 和 `_`。
  - 删除已存在的 `/tmp/mib3shim.log`，让 shim 自行以 `carplay::app` 标签创建日志文件（若由 root 预先创建，文件标签会是 `common::bin`，导致日志静默为空）。

---

## 3. 三阶段在线注入详解

当 [`src/control/cluster_manager.py`](../src/control/cluster_manager.py) 检测到 `carplay`、`multi-screen-server` 与本地 RSI 接口（`127.0.0.1:49600`）全部就绪后，会调用 `up.sh`，依次执行 [`src/inject/`](../src/inject/) 中的三个 Python 2.7 步骤：

### 阶段 1：`inject.py` — `ptrace` + `dlopen`
- 附加到 `/proc/<pid>/task` 下的**全部线程**（`carplay` 是多线程进程，只附加主线程可能收到其他线程的意外停顿）。
- 通过对比自身与 `/proc/<pid>/maps` 中 `libdl-2.23.so` 的加载基址，算出 `carplay` 进程内 `dlopen` 的真实地址（glibc 2.23 的 `dlopen` 位于 `libdl` 而非 `libc`）。
- 通过 `/proc/<pid>/mem` 把字符串 `"/dev/shm/mib3shim.so\0"` 写入目标进程 `[stack]` 上的安全暂存区。
- 设置 AArch64 寄存器（`X0 = path_ptr`、`X1 = RTLD_NOW`、`PC = dlopen`、**`LR = 0`**）。由于栈是不可执行的（`rw-`），在栈上放 `BRK` 指令会触发 `SEGV_ACCERR`；将 `LR` 设为 `0` 可以让 `dlopen` 返回时干净地触发故障交回给 tracer。
- 恢复原始寄存器并 detach 所有线程。此时 `mib3shim.so` 已映射进 `carplay` 地址空间，但在槽位修补前处于静默状态。

### 阶段 2：`inject_shim.py` — 修补 GOT/PLT 槽位
动态加载（`dlopen`）进来的 `.so` 排在符号解析顺序的**最后一位**，因此常规的 ELF 符号抢占不会生效——所有调用依然会落在原厂 LG/Apple 函数上。`inject_shim.py` 的做法是结合磁盘 ELF 头与实时 `/proc/<pid>/maps` 基址，计算出每个 `R_AARCH64_JUMP_SLOT` 的 GOT 槽位地址，通过 `/proc/<pid>/mem` 覆写指针，并**逐个回读校验**：

- **3 个 AirPlay 核心 seam**（宣告第二块仪表副屏、修改 `/info` 描述、拦截会话建立）：
  - `AirPlayInfoArrayAddScreenDisplay`（位于 `libCarPlayAppFramework.so` 的 GOT）
  - `AirPlayCopyServerInfo`（位于 `libAirPlay.so` 的 GOT）
  - `AirPlayReceiverSessionSetup`（位于 `libAirPlay.so` 的 GOT）
- **3 个 `carplay` 导航文字过滤 hook**（`connect`、`send`、`close` → `mib3navtext.c` 中的 `mib3_nt_connect` / `mib3_nt_send` / `mib3_nt_close`）：
  - `carplay` 启用了 `BIND_NOW` + `PIE`，其 GOT 槽位内已存有解析好的地址（glibc ≤ 2.33 下指向 `libpthread-2.23.so` 的可取消包装函数）。替换它们可以丢弃发往 `/tmp/Simple_Socket`（`simplenav`）的冗余文字导航记录。
  - Shim 以 `mib3_nt_*` 名称导出这些函数，防止 shim 自己的辅助 socket 递归进入过滤逻辑。

### 阶段 3：`target_env.py` — 批量调用 `setenv()`
相比过去连续附加 14 次（耗时 20–45 s），`target_env.py` 现在只通过 `ptrace` 附加**一次**，便在目标进程内调用 glibc 的 `setenv()` 写入全部 14 个 `MIB3_SHIM_*` 参数（如 URL、FPS、safe area 与 sink 模式）。这里必须用 `setenv()` 而不是 `putenv()`，因为 `setenv()` 会把字符串复制到堆内存，而 `putenv()` 只保存栈上临时地址，随后就会变成悬垂指针。

---

## 4. 动态偏移解析、解密与仪表视频流切换

1. **动态捕获 `AirPlayReceiverSession` 安全偏移（`src/shim/mib3shim.c`）：**
   - 要解密 iPhone 发来的 type-111 H.264 视频流，shim 需要知道不透明结构体 `AirPlayReceiverSession` 中 `pairVerifySession` 与 `aesKey` 字段的偏移。
   - 本分支不再仅依赖上游基于 `MU0883` 硬编码的 `0x478` / `0x268`，而是通过 `discover_session_security_offsets()` 在运行时直接扫描 `libAirPlay.so` 中的 AArch64 机器码：
     - 扫描 `AirPlayReceiverSessionSetHomeKitSecurityContext`，寻找同基址寄存器、同偏移的 `ldr Xt, [Xn, #imm]` + `str Xt, [Xn, #imm]` 指令对，得到 `session_pair_verify_offset`。
     - 扫描 `AirPlayReceiverSessionSetSecurityInfo`，寻找相邻的 `add Xd, Xn, #imm12` 与 `add Xd, Xn, #(imm12 + 0x10)` 指令（16 字节 AES 密钥 + 16 字节 IV），得到 `session_aes_key_offset`。
     - 仅在指令特征未匹配到时才回退至 `0x478` / `0x268`，并将实际命中的偏移写入 `/tmp/mib3shim.log`。
2. **进程外推流与接管（`pathb_daemon.sh` + `bin/mib3clusterstream`）：**
   - Shim 解密 H.264 access unit 后经由本地 socket 交给独立的 `bin/mib3clusterstream` 进程，把 MPEG-TS 复用和网络发送隔离在 `carplay` 之外。
   - `pathb_daemon.sh` 自动识别仪表 VLAN（Golf Mk8 为 `eth0.3`，MQB Classic 为 `eth0.5`），并请求本地 RSI（`http://127.0.0.1:49600/displaymanagement/streamParameters`）获取真实组播地址和 UDP 端口。
   - 推流开始时，它向 RSI 发送 `POST /displaymanagement/renderingSurfaces/<id> {"streamParameters":{}}` 解绑原厂地图画面，继承原厂流的 `seq`/`PCR`/`PTS`，并以 `SO_PRIORITY=3`（PCP 3）及 **`IPV6_MULTICAST_HOPS=255`** 将 MPEG-TS/RTP 包发往 `eth0.3`，确保 MQB Evo 网关正常转发给 Digital Cockpit Pro。
   - `bin/mib3wheel` 通过只读 RSI 监听方向盘缩放按键事件。
   - CarPlay 断开连接或插入根目录含 `mib3shim.disable` 的 U 盘时，supervisor 会释放推流并将仪表盘交回原厂地图。

---

## 5. 可选纯内存自动启停默认关闭（`startstop_off.jar`）

在 Golf Mk8 上点击屏幕的“关闭自动启停”按钮本质上是由车机 Java HMI（`de.vw.mib.MIBMain`）发送的一条正常授权消息，因此不需要解锁 SFD2，也不需要修改磁盘上的原厂 `.jar` 文件：

1. **按需 HotSpot Attach（默认关闭）**：仅当用户显式将 [`contrib/startstop-off/startstop_off.jar`](../contrib/startstop-off/README.zh-CN.md) 复制到 U 盘的 `modcenter/` 目录后，`modcenter.py` 才会在 `MIBMain` 启动约 20 秒时向其发送 `SIGQUIT` 并连接 `/tmp/.java_pid<pid>` 挂载该 Agent（未启用或处于 `safemode` 时直接跳过）。
2. **OSGi 与 `ASLClientAPI` 反射调用**：Agent 仅用纯 JDK 8 反射（对包级私有的 `*Impl`/`*Bridge` 类调用 `setAccessible(true)`）拿到 `ServiceManager.bundleContext` → `ASLClientAPIRegistry`，并订阅两个接口：
   - `CarEcoViewOptionsAPI`（`updateEA`）：检测启停功能变为可用（`existent=true`、`available=true`、`restriction=0`），并在熄火休眠（`true -> false`）时重置以应对下次点火。
   - `CarShortcutMenuAPI`（`updateStartStopActivation`）：跟踪当前开关状态（开启/关闭）。
3. **每周期只关一次 + 急停保护**：确认就绪且处于开启状态后延迟 1.5 秒调用一次 `CarShortcutMenuAPI.requests().requestStartStopActivation(resp, false)`；确认关闭后标记本周期完成（不会与驾驶员手动重新开启抢控制），并遵守 `mib3shim.disable` 与 `safemode`。

---

返回：**[README](../README.zh-CN.md)** | **[Golf Mk8 适配指南](golf-mk8-guide.zh-CN.md)** | **[MIB3-LG-Toolbox 集成脚本](../contrib/mib3-lg-toolbox/README.zh-CN.md)**
