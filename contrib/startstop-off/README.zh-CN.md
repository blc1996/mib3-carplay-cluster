# 可选组件：自动启停默认关闭 Agent（`startstop_off.jar`）

> **语言:** [English](README.md) | 简体中文

这是一个**可选（默认关闭）、纯内存（RAM-only）**的 Java 8 Instrumentation Agent：挂载到车机 `de.vw.mib.MIBMain` 后，在每个点火周期自动关闭一次自动启停——**无需解锁 SFD2、不改编码、不修改磁盘上任何原厂 `.jar` 文件**。

已在 **2024 美规 VW Golf Mk8 GTI SE（零件号 `5H0035877D`，硬件 `H67`，软件 `1990`，SFD2 锁定，无 GEM）** 上端到端实车验证通过。

> **默认状态：不启用（需手动开启）。** 除非你显式把 `startstop_off.jar` 复制到 U 盘的 `modcenter/` 目录中，否则安装 CarPlay 仪表投屏时完全不会改动自动启停行为。

## 工作原理

1. 车机 `MIBMain` 进程启动约 20 秒后，[`contrib/mib3-lg-toolbox/modcenter.py`](../mib3-lg-toolbox/modcenter.py) 通过 HotSpot Attach（`SIGQUIT` → `/tmp/.java_pid<pid>`）挂载 `startstop_off.jar`。
2. Agent 仅使用纯 JDK 8 反射（不包含任何专有依赖）查找 `ServiceManager.bundleContext` → `ASLClientAPIRegistry`，并订阅两个内部接口：
   - `CarEcoViewOptionsAPI`（`updateEA`）— 检测自动启停就绪状态（`isStartStopSet=true`、`existent=true`、`available=true`、`restriction=0`），并在熄火/休眠（`true -> false`）时重置，为下次点火重新武装。
   - `CarShortcutMenuAPI`（`updateStartStopActivation`）— 监听当前自动启停是开启（`true`）还是关闭（`false`）。
3. 当确认启停已就绪且处于开启状态时，等待 1.5 秒后调用一次 `CarShortcutMenuAPI.requests().requestStartStopActivation(resp, false)`——与你在中控屏手动点“关闭启停”是同一条官方授权链路。

## 行为与安全保障

- **冷启动 + 休眠唤醒均生效**：既覆盖车机完全重启，也覆盖短时熄火休眠再点火（`MIBMain` 未重启）的场景。
- **不和驾驶员抢控制**：本点火周期内确认关闭成功后即标记完成；如果行车途中你**手动**重新打开启停，它不会再替你关回去，直到下次点火。
- **支持急停开关与安全模式**：一旦存在 `/data/moi3-modcenter/safemode`，或插入根目录含空文件 `mib3shim.disable` 的 FAT32 U 盘，立刻跳过不发送任何请求。
- **纯内存运行**：`Can-Redefine-Classes: false`、`Can-Retransform-Classes: false`，磁盘上原厂文件零修改。
- **受限日志**：状态变化与发送记录写入 `/data/moi3-modcenter/agent/startstop.log`（上限 1,000 行 / 128 KB）。

## 启用 / 关闭

### 启用（可选步骤）
在执行 SWDL 更新前，把 `startstop_off.jar` 复制到 FAT32 U 盘的 `modcenter/` 目录：

```sh
cp contrib/startstop-off/startstop_off.jar /path/to/usb/modcenter/
```

然后按正常流程运行 `MIB3OI_POST_SCRIPT` SWDL 更新并重启车机。启动后约 25–30 秒，车机屏幕上的自动启停图标应自动变为关闭（OFF）。

### 停用 / 卸载
- **临时暂停**：插入任意根目录带有空文件 `mib3shim.disable` 的 FAT32 U 盘。
- **彻底移除**：删掉 U 盘 `/path/to/usb/modcenter/startstop_off.jar`，重新运行一次 `MIB3OI_POST_SCRIPT` SWDL 更新（会自动删除车机上的 `/data/moi3-modcenter/startstop_off.jar`），然后重启即可。

## 从源码构建

默认使用 Docker（`amazoncorretto:8-alpine-jdk` 生成 Java 8 / classfile `52.0`），也可设置 `USE_LOCAL_JDK=1` 使用本机 JDK 8：

```sh
sh contrib/startstop-off/build.sh
# 或使用本机 JDK 8：
USE_LOCAL_JDK=1 sh contrib/startstop-off/build.sh
```

## 免责声明

**安装与使用风险自负。** 本组件按 **GPL-3.0-or-later** 许可证以**“原样”（AS IS）**提供，不附带任何担保。仅在 **2024 美规 VW Golf Mk8 GTI SE（`5H0035877D`，HW `H67`，SW `1990`）** 上完成实测，使用前请自行核实兼容性及当地法规与安全要求。
