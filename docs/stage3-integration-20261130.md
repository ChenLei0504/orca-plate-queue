# 0.2.67 接入验证 / Integration with Open Bamboo 0.2.67

核对日期：2026-11-30。作者已合并 PR #11，原生库 v2.5.15 标签指向 `4212b9a86d07f34ddf0819006621a8c3a6be43c1`；关联实现为 `c6291e3`。作者确认插件 0.2.67 已合并、正在发布。核对时公开 GitHub 最新 Release 仍为 0.2.66，不能将“已合并”视为用户已安装。

- 作者回复：https://github.com/persano/open-bamboo-networking/pull/7#issuecomment-7268246092
- 关联接口：https://github.com/persano/open-bamboo-networking/pull/11
- 原生标签：https://github.com/persano/open-bamboo-networking/tree/v2.5.15

## 本次开发

新增完整 C JSON 适配器 → PrinterConnection → FleetConnection → QueueService 回归测试。两个模型之间插入一次独立换盘，核对三次不同提交标识、不同任务标记及 AMS → none → AMS 参数；最后一盘不换盘。旧 FINISH 或重复轮询不产生额外提交。

测试复现并修复完成查询后的缓存问题：此前 job.get 返回后，队列再次读取 snapshot 可能仍获得查询前的缓存。现在只要查询得到终态证据，就重新读取宿主快照并核对进程、会话、能力版本与提交范围。期间变忙、断线、状态过期或宿主重启，都不能凭原来的空闲缓存结束当前任务。

身份严格区分：按已合并源码，`job_id` 是发送回执的任务标识，`job_key` 是打印机的原生 `task_id`；二者不要求相等，不能相互替代。以实际 API 字段为准。

未改动自动推进条件：本次任务 completed、matched、printer_report、quiescent=true、数字 error_code=0、相同连接代次、查询后新鲜在线且空闲；用户没有暂停。仅凭 100%、设备侧“打印完成”或发送成功不推进。

## 安装和验证顺序

1. 当前任务结束后安装本测试 WHL，完整退出再启动 Orca。确认页头版本与测试包一致。无需安装连接组件 EXE，也不要覆盖 Open Bamboo DLL。
2. 等 Open Bamboo 0.2.67 实际可更新后安装并重启，确认插件列表版本。页面连接来源必须是 Open Bamboo 标准接口；如果仍走旧桥接，不能算本次标准接口验收。0.2.66 仍可验证显示和发送，但没有新版关联完成接口。
3. 第一次只用“试运行一次换盘”，不添加后续任务。选择自己确认适合 A1 和机构的 3MF，设置无需自动进料，关闭调平、流量校准、延时摄影。此入口即使自动继续开关开启，也只运行一次。
4. 在现场记录最后一次机械动作停止的时间，以及页面收到完成回报的时间。如果打印机已停止但仍等待关联，不重复发送；保存页面状态和两边版本。队列完成记录会保留接口 terminal.observed_at 与本地处理时间，供后续对照，不把本地处理时间当作精确运动结束时间。
5. 单次换盘通过后，再做有人看护的“短模型 A → 换盘 → 短模型 B”。只放两盘，确认每个任务只执行一次、换盘完成后才发送 B、最后 B 完成后不再换盘。这一步才验证自动衔接，不能用单次换盘成功代替。
6. 再验证“此盘完成后暂停”是否保留当前板、停止后续编排，以及 P1S 是否等待人工换板。A1 实际进料槽位和稀疏耗材尾项行为仍需现场核对。

测试包不操作打印机、不捆绑联网库、不自行安装。自动队列实机验收仍未完成；新接口与完整链路的离线测试通过，不等于夜间无人值守验证通过。

## English

As checked on 2026-11-30, PR #11 is merged. Native v2.5.15 points to `4212b9a86d07f34ddf0819006621a8c3a6be43c1`; the author reports plugin 0.2.67 publication in progress. The latest public plugin release was still 0.2.66 at the check. Install availability and the loaded library must be verified separately.

Full fake-C-host pipeline tests cover model → independent plate change → next model, one distinct submission per step, pause-after-plate, manual plate handling, and unrelated printers. A reproduced cache bug is fixed: terminal queries now force a post-query host snapshot and verify unchanged instance/session/capability context. Busy/stale/unavailable snapshots or a library restart cannot consume pre-query idle evidence. Receipt job_id and printer job_key remain distinct.

Install after the current task ends and restart Orca. Use the standard API connection with the actually installed 0.2.67 build. First run one supervised swap only and compare final physical motion time against completion reporting. Then validate two short models with one intervening swap, no duplicate dispatch, and no swap after the final model. Separately verify pause-after-plate and P1S manual plate confirmation. None of these local changes install a networking DLL or send a printer command. Live A1 acceptance and sparse-material feeding remain to be verified.
