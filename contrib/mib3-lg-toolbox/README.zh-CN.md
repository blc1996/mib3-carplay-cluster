# `MIB3-LG-Toolbox` 集成脚本

> **语言:** [English](README.md) | 简体中文

本目录下的两个 Python 2.7 脚本改编自 **[bolo9823/MIB3-LG-Toolbox](https://github.com/bolo9823/MIB3-LG-Toolbox)**（MIT 许可证），用于为 VW MIB3（LG / MOI3）车机——包括 **2024+ SFD2 锁定且无 GEM 权限的 Golf Mk8**——提供持久化、纯内存（RAM-only）的 `mib3-carplay-cluster` 开机自启。

> **重要说明：** 本目录**仅包含**开源 Python 脚本（`modcenter.py` 与 `bridge.py`），**不会**分发任何原厂固件文件、签名（`Meta/`）、SWDL 载荷（`Data/`）或第三方 `.pkg`/`.jar` 包（`modcenter-store/`、`smartlink-store/`）。请直接从上游项目获取基础 Toolbox 包。

## 修改内容

### `bridge.py`
- 在 `CANDIDATES` 中新增 `/lge/app_rw/bt/prework_btapp.sh`（所属 `btapp.service`）。
- 在 2024+ Golf Mk8 固件上，`btapp.service` 配置了 `PermissionsStartOnly=yes` 与 `ExecStartPre=/bin/sh /lge/app_rw/bt/prework_btapp.sh`，因此在 `wlan_startup.sh` 和 `btapp_boot.sh` 均已降权运行的情况下，仍可提供一个 root 开机 hook。

### `modcenter.py`
- 更新 `install(usb)`，将 `<usb>/modcenter/` 下的 `up.sh`、`bin/*` 与 `src/*` 原子复制到 `/data/moi3-modcenter/`。
- 更新开机 hook `BLOCK`（受原有的 4 次启动安全模式熔断与 `|| :` 保护），启动命令为：
  ```sh
  /usr/bin/systemd-run --quiet --no-block --unit=moi3-cluster-manager \
      --property=Type=simple /usr/bin/python2.7 -B \
      /data/moi3-modcenter/src/control/cluster_manager.py run >/dev/null 2>&1 || :
  ```
- 新增按需触发的 U 盘诊断导出辅助逻辑（SWDL 阶段的 `DEBUG_DUMP` 以及正常启动阶段的 `LIVE_DUMP`，支持可选的 `eth0` `AF_PACKET` L2 组播头抓包）。只有当你显式在 U 盘根目录放置相应标记文件时才会生效。
- 修复 `run()` 中的开机时钟跳变 bug：将 `t0`/`now` 从 `time.time()` 改为单调时钟 `br.mono_ms()/1000.0`（`CLOCK_MONOTONIC`），防止 CAN/GPS 校时跳变导致跳过 `bootcount` 清零与 agent 挂载。

## 使用方法

1. 下载 [bolo9823/MIB3-LG-Toolbox](https://github.com/bolo9823/MIB3-LG-Toolbox)，将 **`MIB3-TOOLBOX-2.7-EN-INSTALL/`** 目录内的文件（`Data/`、`Meta/`、`modcenter/`、`fix_hw_partnumber.sh` 等）复制到 FAT32 U 盘根目录。
2. 用本目录中的两个脚本覆盖基础包的 `modcenter/` 目录：
   ```sh
   cp contrib/mib3-lg-toolbox/modcenter.py /path/to/usb/modcenter/
   cp contrib/mib3-lg-toolbox/bridge.py    /path/to/usb/modcenter/
   ```
3. 将本仓库根目录下的投屏组件复制到 U 盘的 `modcenter/` 目录：
   ```sh
   cp up.sh /path/to/usb/modcenter/
   cp -R bin src /path/to/usb/modcenter/
   ```
4. 按照 [docs/golf-mk8-guide.zh-CN.md](../../docs/golf-mk8-guide.zh-CN.md) 中的分步安装指南完成操作。
5. 如需了解开机 hook 如何获取 root 权限并与 `ptrace` 注入衔接，请参阅 [docs/how-it-works.zh-CN.md](../../docs/how-it-works.zh-CN.md)。

## 许可证与署名

- 原始 `modcenter.py` 与 `bridge.py`：**MIT 许可证** — 版权归 **bolo9823 / MIB3-LG-Toolbox** 贡献者所有。
- 原始源码与许可证全文请参阅[上游仓库](https://github.com/bolo9823/MIB3-LG-Toolbox)。
