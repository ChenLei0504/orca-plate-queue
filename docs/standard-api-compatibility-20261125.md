# Standard API comparison — 2026-11-25

## 中文结论

本轮使用提取自上游的实际 C++ 参数构造函数、云端请求构造函数及旧桥接映射片段，在隔离程序中运行。未加载 Orca 联网 DLL，未访问账号、云端打印服务或打印机。文件测试是与队列读取入口相同的文件打开表达式的独立复现，不是已安装插件的端到端测试。

对比版本：

- 已发布 `v2.5.12` / 插件 `0.2.64`：`abb8a723efc341a8e845d74d1fd93c6ae862fb6f`。
- PR #10 合并版本：`ddc99094c4e9d90fe33c0d80942fabe35e487d3d`。PR 于北京时间 2026-11-25 11:44 合并。
- 已发布 `v2.5.13` / 插件 `0.2.65`：`b3f388e81704df5b65616ca4a8d9f1221d203272`。
- 三个版本在本轮普通 AMS/外挂参数及路径测试中的结果一致。0.2.65 也仅完成源码隔离复现，未完成已安装 DLL 或打印机验收。

### AMS：槽位基本一致，但有具体参数差异

| 场景 | 比较结果 |
| --- | --- |
| 连续耗材编号，选择 AMS 第 4 槽 | `useAms`、`amsMapping`、`amsMapping2` 一致 |
| 两种耗材 / 第二台 AMS 的槽位 | 槽位转换一致 |
| 外挂耗材 | 外挂选择一致 |
| 上述场景的详细耗材信息 | 旧桥接传入材料类型、配置 ID、源色和目标色；新接口最终云端请求的 `amsDetailMapping` 为 `[]` |
| 只使用切片耗材编号 9（API source ID 8） | 旧桥接未使用项为 `255/255`，新接口为 `255/0`，与外挂标记相同 |
| 项目最后还有未使用的耗材项 | 新接口按最大已使用编号生成数组，原数组尾部未使用项不保留 |

这些是参数差异，不是“新接口一定进料失败”的实机结论。末尾未使用项是否必须保留也尚未确认。队列消费者目前阻止稀疏编号走新接口，普通连续编号可继续准备联调。

### Windows 路径：独立复现结果

环境：Windows x64，MSVC 14.29，`GetACP() = 936`。生成程序没有声明 longPathAware；对长路径同时测试了显式 `\\?\` 前缀，避免把宿主 manifest 影响与编码混为一谈。

| 文件路径 | UTF-8 字符串直接窄字符读取 | 先调用已有 native_narrow | 显式 UTF-8 → 原生宽路径并使用扩展前缀 |
| --- | --- | --- | --- |
| 短 ASCII | 成功 | 成功 | 成功 |
| 中文（含扩展前缀版本） | 失败 | 成功 | 成功 |
| `Userå` / `User🌸`（本机 ACP 936） | 失败 | 失败 | 成功 |
| 超 260 字符纯 ASCII，无扩展前缀 | 失败 | 失败 | 成功 |
| 同一长 ASCII 文件，显式扩展前缀 | 成功 | 成功 | 成功 |

8 个路径输入的宽路径扩展前缀对照均能读回原始字节，确认文件确实存在。普通中文输入只有约 69–71 UTF-8 字节（取决于测试目录），也读取失败，因此该项是编码问题，不是长度问题。

这不否定作者已经修复的配置、日志、证书目录入口。队列的 `parse_command` 直接保留 UTF-8 `file.path`，随后 `sha256_file_hex` 直接以窄字符字符串打开；PR #10 的 ZIP reader 也采用窄字符打开。已有 `native_narrow` 并未在这里调用。即使增加此调用，当前代码页无法表示的字符仍会丢失，所以建议作者考虑原生 Unicode 文件路径处理并覆盖扩展路径测试，而不是假定全体 Windows 都使用同一代码页。

## Reproduction

`tools/compare_standard_api.py` compiles extracted upstream definitions, not a Python reimplementation of their behavior. It uses the actual `BBL::PrintParams` header, actual JSON implementation, actual `build_print_params` and `build_task_body` definitions. The fake Agent only returns empty network address/access-code strings. No submit or network function is compiled or called. ABI tested: `0x020300`.

Use a checkout of one of the pinned revisions, Python 3 and an MSVC/Windows SDK layout containing `VC/Tools/MSVC` and `Windows Kits/10`:

```powershell
python tools/compare_standard_api.py --upstream-dir C:/work/open-bamboo-networking --revision ddc99094c4e9d90fe33c0d80942fabe35e487d3d --legacy-source native/queue_commands.inc --msvc-root C:/tools/msvc --output C:/work/queue-probe
```

The standalone attachment uses `compare_standard_api.py` and `legacy-mapping.inc` instead. Use a separate output directory for each revision. Output contains 6 mapping cases, 8 path cases, generated C++ and compilation log, plus source SHA-256s in `source-manifest.json`. The caller must check out the named revision; the tool records file hashes but does not modify or check out the upstream repository. Exit success means the probe completed and file-existence controls passed, not that all compared values are equal.

Tracked evidence lives under `verification/standard-api-20261125/{released,merged,released-0265}/`. JSON fixtures contain synthetic printer/material data. The shareable ZIP excludes binaries, accounts, logs from Orca, installed libraries and user 3MF files.

## Suggested author reply — not posted

We completed the isolated comparison on `abb8a72`, the PR #10 merge `ddc9909`, and released v2.5.13 / plugin 0.2.65 (`b3f388e`). This is compiled source-level reproduction, not a live-printer result.

For continuous source IDs, the selected AMS slot, flat mapping, rich slot mapping and `useAms` agree with our bridge, including external supply. Two differences remain:

1. `build_print_params` leaves `ams_mapping_info` empty, so the actual cloud body builder emits `amsDetailMapping: []` even though material type/profile/source and target colors were supplied. Our bridge forwards those fields. Could you confirm whether they should be forwarded here as well? We have not established that this difference causes a feed failure.
2. For sparse source IDs, unused entries become `{ams_id:255, slot_id:0}` rather than our bridge's unused `{255,255}`; trailing unused entries are dropped. Our consumer currently blocks sparse submissions. The attached output shows the exact differences, without claiming which representation the service requires.

For Windows paths, I reproduced the queue reader's narrow UTF-8 open expression on Windows x64 / ACP 936: a short Chinese path fails while a UTF-8-to-wide filesystem path reads the same bytes successfully. Your existing `native_narrow` fixes that Chinese case in isolation, but is not used by this queue file-path route. Characters not representable in ACP 936 still fail after that conversion. Explicit wide extended paths passed all 8 file-existence controls. This is separate from the already-fixed configuration/log/certificate entry points; it is not a claim that the complete released DLL was tested.

The attachment contains the probe, synthetic inputs and all three sets of results. We retained the existing bridge and sent no printer commands during these checks. We can continue supervised acceptance once the relevant build and completion correlation are available.

## Sources

- [PR #10](https://github.com/persano/open-bamboo-networking/pull/10)
- [Merged queue implementation](https://github.com/persano/open-bamboo-networking/blob/ddc99094c4e9d90fe33c0d80942fabe35e487d3d/src/queue_api.cpp)
- [Cloud body builder](https://github.com/persano/open-bamboo-networking/blob/ddc99094c4e9d90fe33c0d80942fabe35e487d3d/src/cloud_print.cpp)
- [Existing path conversion](https://github.com/persano/open-bamboo-networking/blob/ddc99094c4e9d90fe33c0d80942fabe35e487d3d/src/config.cpp)

## 作者确认与复测门槛 — 2026-11-25 21:07（北京时间）

[作者回复](https://github.com/persano/open-bamboo-networking/pull/7#issuecomment-7163317965)已确认：详细耗材信息缺失是遗漏；未使用项 `255/255` 与真实外挂 `255/0` 必须区分；Windows 队列 SHA256、ZIP、下游 MD5 和上传读取都需要 Unicode 路径修复。末尾未使用项长度是否必须保留仍未确定。以上是上游源码确认，不是实机验收。此前 Suggested author reply 保留为已发送讨论的历史背景。

新增结果检查工具：

```powershell
python tools/assess_standard_api_probe.py verification/standard-api-20261125/released-0265
```

退出码 1 表示仍有差异，2 表示证据缺失或无效。退出码 0 只说明被测的源码参数与文件打开表达式检查一致，不代表已安装 DLL、任务完成关联或打印机验收通过。当前 0.2.65 的预期结果是 1；`assessment.json` 记录具体差异。宽路径对照成功不能用来宣称上游读取入口已修复。

拿到作者修复提交后：

1. 固定完整提交号，保留源码哈希；若文件读取入口改变，先更新提取工具，使其测试新版实际使用的读取方式，不复用旧表达式结论。
2. 对比最终云端 `amsDetailMapping`、普通与外挂槽位、稀疏未使用项；末尾长度问题未确认前，继续限制稀疏提交。
3. 扩展验证到 SHA256、ZIP、MD5、上传四处读取，覆盖既有 8 个路径案例。当前探针尚未执行 MD5/上传的真实函数，不能视为这两项验收。
4. 单独核对任务关联：发送回执不是完成证据。断线、重启、他人任务及换盘任务均须对应本次提交，再允许进入下一盘。
5. 完成源码复测后，再检查安装库能力与监督下的 A1/P1S 实机结果。

不修改本机联网组件，不通过临时编码转换或改写原始 3MF 掩盖上游问题。
