# 可选组件：方向盘语音键短按切驾驶模式 Agent（`ptt_mode.jar`）

> **语言:** [English](README.md) | 简体中文

这是一个**可选（默认关闭）、纯内存（RAM-only）**的 Java 8 Instrumentation Agent：挂载到车机 `de.vw.mib.MIBMain` 后，将方向盘语音键（PTT）的**短按**改为**循环切换驾驶模式**——完全屏蔽原厂 VW 语音弹窗与提示音，同时**保留长按呼出 CarPlay Siri** 与 Siri 激活期间短按退出。无需解锁 SFD2、不改编码、不修改磁盘上任何原厂 `.jar` 文件。

已在 **2024 美规 VW Golf Mk8 GTI SE（零件号 `5H0035877D`，硬件 `H67`，软件 `1990`，SFD2 锁定，无 GEM）** 上端到端实车验证通过。

> **默认状态：不启用（需手动开启）。** 除非你显式把 `ptt_mode.jar` 复制到 U 盘的 `modcenter/` 目录中，否则方向盘语音键保持原厂行为。

## 工作原理

1. 车机 `MIBMain` 进程启动约 20 秒后，[`contrib/mib3-lg-toolbox/modcenter.py`](../mib3-lg-toolbox/modcenter.py) 通过 HotSpot Attach（`SIGQUIT` → `/tmp/.java_pid<pid>`）挂载 `ptt_mode.jar`。
2. Agent 仅使用纯 JDK 8 反射（不包含任何专有依赖），通过 `DSIServiceLocator` 注册两个 `DSIProxyInterceptor`：
   - `DSIKeyPanelListener[0]`（`updateKey2`、`kbd=4`、`keyId=50`、`valid=1`）— 仅拦截方向盘语音键（PTT），其他所有按键无条件放行。
   - `DSICarplay2Listener[0]`（`updateMode`、`AppStateID=3`）— 100% 透传观察者，实时跟踪 Siri（`owner=2`）与原生语音（`owner=1`）激活状态。
3. 按键行为：
   - **短按（`< 600 ms`）**：吞掉按下与松开（原生 VW 语音不弹出、无提示音、不压低音乐），并通过 `CarDrivingModeAPI$Requests.setCurrentProfile` 动态读取可用列表并循环切换（实测美规 GTI SE 顺序：**`Comfort (1) → Sport (3) → Custom (7) → Eco (5) → Comfort (1)`**），带 `350 ms` 防抖。
   - **长按（`≥ 600 ms`）**：复刻原厂时序向 `DSICarplay2` 发送 `requestSIRIAction(0 → 1)` 呼出 CarPlay Siri，松手发送 `requestSIRIAction(2)`。
   - **Siri / 原生语音激活期间**：原样放行 PTT 事件，确保短按可正常退出 Siri。

## 安全保障

- **急停开关与安全模式**：每次按键实时检查 `/data/moi3-modcenter/safemode` 与 U 盘 `mib3shim.disable`，触发时立即全量放行原厂逻辑。
- **Fail-open 设计**：拦截器内任何意外异常均默认返回 `Boolean.TRUE`（放行），避免方向盘按键卡死。
- **纯内存运行**：`Can-Redefine-Classes: false`、`Can-Retransform-Classes: false`，磁盘上原厂文件零修改。
- **受限日志**：按键动作与模式切换记录写入 `/data/moi3-modcenter/agent/ptt_mode.log`（上限 1,000 行 / 128 KB）。

## 启用 / 关闭

### 启用（可选步骤）
在执行 SWDL 更新前，把 `ptt_mode.jar` 复制到 FAT32 U 盘的 `modcenter/` 目录：

```sh
cp contrib/ptt-mode/ptt_mode.jar /path/to/usb/modcenter/
```

然后按正常流程运行 `MIB3OI_POST_SCRIPT` SWDL 更新并重启车机，开机等待约 30 秒即可生效。

### 停用 / 卸载
- **临时暂停**：插入任意根目录带有空文件 `mib3shim.disable` 的 FAT32 U 盘。
- **彻底移除**：删掉 U 盘 `/path/to/usb/modcenter/ptt_mode.jar`，重新运行一次 `MIB3OI_POST_SCRIPT` SWDL 更新（会自动删除车机上的 `/data/moi3-modcenter/ptt_mode.jar`），然后重启即可。

## 从源码构建

默认使用 Docker（`amazoncorretto:8-alpine-jdk` 生成 Java 8 / classfile `52.0`），也可设置 `USE_LOCAL_JDK=1` 使用本机 JDK 8：

```sh
sh contrib/ptt-mode/build.sh
# 或使用本机 JDK 8：
USE_LOCAL_JDK=1 sh contrib/ptt-mode/build.sh
```

## 免责声明

**安装与使用风险自负。** 本组件按 **GPL-3.0-or-later** 许可证以**“原样”（AS IS）**提供，不附带任何担保。仅在 **2024 美规 VW Golf Mk8 GTI SE（`5H0035877D`，HW `H67`，SW `1990`）** 上完成实测，使用前请自行核实兼容性及当地法规与安全要求。
