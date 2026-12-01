# Open Bamboo 0.2.66 独立复测 / Independent retest

日期：2026-11-26。固定版本：native v2.5.14，`508e51002cc0fe9129a2a7022f24aac01e9156de`，包含修复提交 `37f80ef3668dec0c786069f59bbc95893bfd266b`。

## 已完成的验证

使用上游实际参数构造函数、云端请求构造函数、`os::open_path` 头文件和完整 `slurp_file` 函数编译离线探针。没有加载 Orca 的联网 DLL、调用账号或启动打印。

| 项目 | 结果 |
| --- | --- |
| AMS 第 4 槽、两种耗材、第二台 AMS、外挂、稀疏源编号 9 | 五个场景与旧桥接完全一致，包括详细耗材信息 |
| 最后还有未使用耗材项 | 仍缺少尾部未使用项；接口无法从仅含已用耗材的输入推导原长度 |
| ASCII、中文、非本代码页字符、emoji、长路径及扩展前缀 | 8/8 新版路径打开测试通过 |
| 上述路径的实际 `slurp_file` 内容读取 | 8/8 读回完整原始字节 |
| 旧窄字符打开方式（回归对照） | 仍有 6/8 失败，与新实现区分明确 |

本次路径测试执行的是上游 `os::open_path` 及完整 `slurp_file`，同时核对 SHA256 与 ZIP 入口确实使用该转换。没有执行完整 SHA256、ZIP 解压/CRC、MD5、FTPS 上传流程，也没有验证 UNC 网络共享。不能据此声称完整上传或实机打印验收通过。作者报告的原生测试结果另见其回复，不计入我们的独立测试数量。

结果检查器会继续返回 `differences_remain`，因为尾部耗材长度问题仍在；这不是路径修复失败。稀疏提交限制暂不解除。本盘完成关联仍是上游待办，不能用发送成功、100% 或空闲替代。

## 复现

```powershell
python tools/compare_standard_api.py --upstream-dir C:/work/open-bamboo-networking --revision 508e51002cc0fe9129a2a7022f24aac01e9156de --legacy-source native/queue_commands.inc --msvc-root C:/tools/msvc --output C:/work/probe-0266
python tools/assess_standard_api_probe.py C:/work/probe-0266
```

先将上游源码固定到该提交。工具记录源文件 SHA256，遇到未经审核的读取表达式会停止。兼容旧窄字符版本；新旧结果可以比较。分享 ZIP 中使用根目录的 `compare_standard_api.py`、`assess_standard_api_probe.py`、`legacy-mapping.inc`。

下一步是安装库能力、A1/P1S 状态及有人看守的单盘验证；自动续盘验收仍需本盘完成关联。当前稳定桥接、已安装队列和打印机未改动。

## Suggested reply (not posted)

Thanks — we independently reran the probe against the released v2.5.14 tag (`508e510`), including your `37f80ef` fixes.

All five cases (`ams_4`, `ams_two_materials`, `second_ams`, `external`, `sparse_source_9`) now match the legacy builder, including the final cloud detail mapping. Only the trailing-unused case differs, as expected. We are retaining the sparse-submission gate until that contract question is resolved.

We updated the guarded probe to use the actual `os::open_path` header and extracted `slurp_file` implementation. All eight local path cases passed both opening and exact-content reads, including Chinese, characters outside ACP 936, emoji and paths over 260 characters. The old narrow-open controls still fail in six cases. We checked the SHA256/ZIP entry-point expressions, but did not execute the complete hash/ZIP/MD5/FTPS paths or test a UNC share. This is compiled source-level verification, not installed-library or printer acceptance.

Our queue still requires correlated terminal evidence before advancing. We will retain the existing bridge for daily use while preparing supervised A1/P1S acceptance. Thanks for addressing these findings so quickly.

## Sources

- [Author reply](https://github.com/persano/open-bamboo-networking/pull/7#issuecomment-7169369046)
- [Fix commit](https://github.com/persano/open-bamboo-networking/commit/37f80ef3668dec0c786069f59bbc95893bfd266b)
- [Plugin 0.2.66](https://github.com/persano/open-bambu-networking-plugin/releases/tag/v0.2.66)
