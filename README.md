<p align="center"><img src="docs/images/icon.png" width="88" alt="Orca Plate Queue"></p>

# Orca Plate Queue · 打印队列

**多台打印机，各自按序打印。 / Independent queues for multiple printers.**

OrcaSlicer 的 A1 / P1S 打印队列插件。使用 Open Bamboo 已建立的连接，支持逐盘耗材配置、A1 自动换盘，以及中英文界面，保留 Bambu Handy 的云端操作方式。

An OrcaSlicer queue plugin for A1 / P1S, using the existing Open Bamboo connection. Includes per-plate filament mapping, A1 plate-change workflows and a Chinese / English UI, while retaining Bambu Handy cloud access.

[中文](#中文) · [English](#english) · [下载 / Releases](https://github.com/ChenLei0504/orca-plate-queue/releases) · [反馈 / Issues](https://github.com/ChenLei0504/orca-plate-queue/issues)

| 项目 / Item | 当前版本 / Current |
| --- | --- |
| 队列 / Queue | **0.7.20 · 20261202.2** |
| 平台 / Platform | **Windows x64** |
| 联网 / Networking | Open Bamboo **0.2.66+**，以实际加载库的能力为准 / capabilities of the loaded library apply |
| 宿主 / Host | 支持插件的 OrcaSlicer / OrcaSlicer with plugin support |

![队列总览 / Queue overview](docs/images/overview.png)

截图用于说明主要布局，来自演示数据；部分按钮文案可能与新版不同。 / Screenshots illustrate the layout using demo data; wording may differ in the current release.

## 中文

### 能做什么

- A1 / P1S 分别管理任务、份数、排序和耗材；切换页面不影响其他机器的队列。
- 导入单盘切片 `.gcode.3mf`，查看缩略图并配置 AMS / AMS Lite 或外挂耗材。保留切片原有耗材编号，支持稀疏编号；不会重写用户 G-code。
- A1 可在两盘之间发送用户提供的独立换盘 3MF；P1S 完成后等待人工换板确认。最后一盘保留，不再换盘。
- 设置“本盘完成后暂停”或在后续某盘设置暂停点，当前盘正常打印。
- 跟踪本插件发送的任务，核对本盘完成和设备空闲后继续。不会仅凭发送成功、100% 或其他任务的完成状态推进队列。
- 简体中文 / English 切换；默认简体中文。

零件跳过、暂停和停止等操作按联网库实际能力开放；不支持的能力不会伪装成成功。外挂槽的元数据不代表已实际进料。

### 安装与升级

1. 在 Windows x64 的 Orca 中安装、启用 **Open Bamboo 0.2.66 或更新版本**，完成它要求的联网库更新，再重启 Orca。
2. 在 Orca 首页登录 Bambu Cloud，确认设备能正常连接。
3. 从 [Releases](https://github.com/ChenLei0504/orca-plate-queue/releases) 下载 `Orca_Plate_Queue_win_x86_64.whl`，在 Orca 插件管理中选择本地安装。按宿主提示授权，重启后启用打印队列。
4. 页面版本应为 **0.7.20 / 20261202.2**。核对打印机、喷嘴、耗材槽和换盘设置后加入任务。

标准接口方案**无需额外队列连接适配器**，不替换 Open Bamboo 的 DLL，不单独登录或读取账号凭据。安装包不含联网库、安装器或换盘文件。插件版本号不等于当前已加载的联网库版本，功能还需通过能力检测。

从 0.7.18、0.7.19 或 a12 升级只需更新队列 WHL。已有队列存储格式不变；请等当前队列结束后再更新，保留之前的安装包。重启后未核对的活动任务需要核对后恢复，勿重复加入已发送的任务。已安装旧桥接的用户仍可使用原路径，本版不会卸载或自动改造它。

### 耗材与换盘

![耗材设置 / Filament settings](docs/images/materials.png)

每盘选择主槽，可选同类型同颜色的备用槽；备用槽用于下一盘发送前重新选择，不修改打印机自身的自动续料设置。打印机在本盘中正常自动续料后，插件继续跟踪同一任务。耗材错误、任务冲突或缺少可靠完成记录仍需处理。

![换盘设置 / Plate-change settings](docs/images/swap.png)

A1：选择适合本机和换盘机构的文件，保存并校验，按需要开启换盘后自动继续。可先使用“试运行一次换盘”验证机构；单次试运行完成后不会自动开始模型队列。

**插件负责正确发送和编排任务；用户负责所选 3MF 是否适合自己的打印机及换盘机构。** 文件结构校验不等于 G-code 或机械适配认证。

### 运行与验证范围

- 电脑及 Orca 需要持续运行，关闭程序、睡眠或关机会影响本地调度。锁屏与系统睡眠不同。
- 网络恢复后核对原任务，不重新发送结果不确定的任务。重启、任务身份冲突或记录缺失可能需要人工核对。
- 0.7.20 修正任务结果冲突、停止确认和重连计时，延续 0.7.18 / a12 的换盘流程。用户已确认 A1 的“打印 → 换盘 → 下一盘”正常。其他机型、固件、机构和长时间无人值守运行不在这次实测结论内。
- macOS / Linux 尚未支持；不要将 Windows 包作为跨平台安装包使用。

[0.7.20 更新说明](docs/releases/v0.7.20.md)

## English

### Features

Independent A1 / P1S queues with copies, ordering, per-plate materials and thumbnails. Import sliced single-plate `.gcode.3mf` files and map original filament IDs, including sparse IDs, to AMS / AMS Lite or an external spool. The plugin does not rewrite user G-code.

A1 workflows can submit a separate user-supplied plate-change 3MF between models. P1S waits for manual plate replacement. The final plate stays in place. Pause after the current or a selected later plate without interrupting its print. Each printer's queue runs independently.

The queue tracks its own submissions and checks completion plus idle state before continuing. A send acknowledgement, 100% progress or a different job's completion is insufficient. Object skipping and print controls depend on the loaded library's capabilities. External-spool metadata does not prove filament is loaded.

### Install and update

1. In **Windows x64** OrcaSlicer with plugin support, enable **Open Bamboo 0.2.66 or later**, complete its networking-library update and restart Orca.
2. Sign in to Bambu Cloud in Orca and confirm printer connectivity.
3. Download `Orca_Plate_Queue_win_x86_64.whl` from [Releases](https://github.com/ChenLei0504/orca-plate-queue/releases). Install it locally through Orca's plugin manager, grant the requested host permissions and restart.
4. Verify **0.7.20 / 20261202.2**, then check the selected printer, nozzle, filament slots and plate-change settings.

The standard API uses Orca's already-loaded library and session. No separate queue adapter, DLL replacement or second login is required. Networking binaries, installers, credentials and plate-change files are not bundled. Capability detection determines available features; the plugin-list version alone cannot prove the library has updated.

Upgrade from 0.7.18, 0.7.19 or a12 by replacing only the queue WHL after running queues finish. Storage format is unchanged. Keep the previous package and reconcile unfinished tasks after restart without resending them. Existing legacy bridges remain supported and are not modified or removed automatically.

### Plate changes and operating limits

Choose and validate an A1 plate-change file suited to your printer and mechanism. A one-shot plate-change test ends without automatically starting the model queue. P1S requires manual replacement and confirmation. Backup filament slots are selected before the next plate; they do not alter the printer's own automatic-refill settings.

**The plugin is responsible for correct submission and sequencing. Users are responsible for choosing a 3MF suitable for their printer and plate-changing hardware.** Container validation is not G-code or mechanical certification.

Keep the computer and Orca running. Sleep, shutdown and application exit affect local scheduling. Reconnects reconcile the original job without blindly resending it; restarts, identity conflicts or missing records may require review.

The user confirmed the A1 print → plate change → next print sequence on a12, the basis of this release. This does not establish compatibility with all firmware, hardware or unattended endurance. macOS and Linux are not supported.

[0.7.20 release notes](docs/releases/v0.7.20.md)

## 开发 / Development

Runtime source is included in the wheel. To build the standard release from the repository:

```text
python -X utf8 build_plugin.py
python -X utf8 -m unittest discover -q
npm ci --prefix .ui-test-tools --ignore-scripts
node test_page.cjs
python -X utf8 build_public_release.py
python ci/publish_orcacloud.py --check-wheel public-release-0.7.20/Orca_Plate_Queue_win_x86_64.whl --tag v0.7.20
```

构建只写本地发布目录，不连接打印机或发布到云端；已有发布目录不会被覆盖。GitHub Release 发布时附上 WHL，现有发布工作流会校验并提交云市场。

The build writes local artifacts only, never contacts printers or publishes. Existing output is not overwritten. Attach the WHL when publishing a GitHub Release; the repository workflow validates it before submitting to Orca Cloud.

AGPL-3.0-or-later. See [LICENSE](LICENSE) and [NOTICE](NOTICE). Independent community project; no official endorsement by Bambu Lab, OrcaSlicer or Open Bamboo.
