# 队列插件职责与重构 / Queue architecture

更新：2026-11-27。本文描述当前代码边界和后续验收条件；旧的独立 DLL 草案不是当前方案。

## 需求边界

- 当前范围 A1、P1S，每台机器独立队列、耗材设置、执行记录；切换查看不停止其他机器。
- A1 可运行用户指定的独立换盘 3MF；P1S 每盘后人工换板确认。用户负责 3MF 与机器和机构的适用性，插件负责文件正确发送、任务顺序和不重复发送。
- 保留 Handy。复用 Orca 已加载的 Open Bamboo 库和会话，不读取凭据、不加载第二份库、不覆盖联网文件。
- 导入前配置耗材和份数；AMS/外挂及跨盘备用槽；缩略图、拖动排序、复制、删除；暂停队列不停止当前打印，指定盘后暂停；单次换盘试运行后停住。
- 简体中文默认，英语可切换。断线、锁屏后恢复必须核对原任务，不能自动重发。软件工作仍需要宿主运行，不能宣称睡眠/关机后本地队列持续调度。
- 零件跳过等控制以连接能力为准；标准接口不支持时保留 Handy 入口说明，不静默发送其他命令替代。

## 职责分工

| 层 | 负责 | 不负责 |
| --- | --- | --- |
| Open Bamboo | 登录会话、文件上传与发送、耗材参数转换、设备快照和事件、命令幂等回执 | 我们的队列排序、换盘时机、暂停策略 |
| 连接适配层 | 校验与归一化版本/能力/设备/耗材/回执，保留任务事件标识 | 推进队列或推断本盘成功 |
| 本地任务观察层 | 按设备、唯一提交标记、设备任务 key 跟踪开始/暂停/结束；记录缺口和冲突 | 把“看到完成”当成结束动作完成，或发下一盘 |
| 完成策略层 | 判定证据是否足够用于结束任务/自动衔接 | 上传文件、设置耗材或操纵页面 |
| 每机执行器 | 持久化提交意图、调用发送、执行模型与换盘序列、处理暂停与恢复 | 获取账号凭据或依赖上游 C++ 内存布局 |
| 页面 | 显示设备事实、队列进度和核对原因，收集操作意图 | 根据页面轮询或 100% 自行发送下一盘 |

模块：`open_bamboo_api.py`/`open_bamboo_commands.py` → `printer_connection.py` → `local_task_monitor.py`/`completion_policy.py` → `queue_engine.py`/`queue_fleet.py` → 页面。

## 四种不同状态

1. **命令已接受/发出**：来自 command receipt。只证明发送阶段。
2. **本次任务已运行**：唯一 task_tag 匹配，并观察到非空 opaque job_key 对应 printing/paused。
3. **本次任务已报告完成**：同一设备、观察会话、连接代次、任务 key 的运行→完成顺序。短任务可通过事件历史补齐，不能依赖轮询恰好看到运行状态。
4. **允许自动衔接**：任务归属、结束执行、设备新鲜在线空闲、错误和用户暂停策略全部满足。

Native job_id、设备 job_key、本地队列 job_id 是不同标识，禁止互相冒充。标准 job.get 作为另一份证据保留；本地观察不需要调用 command.get 或 job.get。

## 本次落地

- 保留标准 job.state / printer.status 中的 task_tag、job_key、状态、连接代次和本地接收序号，字段白名单不保存凭据或任意原始载荷。
- 新增独立的本地纯函数观察器。按设备隔离；同名不同 key、外部任务、实例/会话变更、连接代次变化、事件缺口会转为核对状态。历史有限且淘汰可检测。
- 本地观察结果保存到 active.local_monitor，并在完成日志中保留。即便 native job.get 查询失败，仍能记录已观察到的设备过程。
- 将标准接口的终态放行检查抽到 completion_policy.py；连接与本地观察均不能自行推进下一盘。
- 页面区分“已记录完成回报，等待核对”与“正在执行”，不会把本地观察记录当成自动续盘已开放。
- 保留旧桥接已用流程，以及 0.7.18a3 单次换盘行为。本次没有安装到 Orca、修改联网库或启动打印。

## 仍需验证，而不是仅改一个开关

本地观察现在是独立记录/诊断路径，不是新标准接口的自动续盘替代策略。当前标准完成策略仍要求 matched printer_report + quiescent=true + completed error_code=0 + 新鲜在线空闲。用户提供的作者回复已明确完成错误码语义；不将 null 转成 0。

要启用插件自己的完成策略，需要用本地观察记录与 A1/P1S 实际结束动作对照，证明端到端的顺序：模型运行→结束动作完成→完成回报→换盘运行→换盘结束动作完成→完成回报。覆盖短换盘、AMS 续料、暂停、失败、掉线、事件缺口、宿主重启和外部插入任务。状态有缺口时人工核对，不通过改名、100%、温度或延时猜测。

0.2.66 的事件来自合并后的 push_status，快照年龄不等于每个字段的独立更新时间；这也是本地记录不能直接宣称验证了结束执行的原因。此处无需假设“必须等作者完成整套队列”，但需要双方接口事实和实机证据。

## English

The queue owns per-printer scheduling, durable attempts, plate changes, pause policy, and recovery. Open Bamboo provides the existing session, transport, material mapping, observations and idempotent command receipts. Sending alone is insufficient: device identity and ordered job evidence are required.

The new local observer is independent of native receipt/job queries. It preserves opaque printer job keys, tags and ordered events, detects discontinuities and isolates devices. It records observations only; it does not certify end-G-code completion or authorize dispatch. Native terminal policy is isolated in completion_policy.py and remains enforced. A future local continuation policy requires supervised A1/P1S acceptance, not just a FINISH label.

## 单次换盘人工确认 / Operator review of a single swap test

本地记录到本次启动与完成后，页面提供“确认换盘已完成”。提交绑定设备与本次 request_id，后端重新核对完成记录、最新空闲状态及发送/控制是否结束；用户明确确认动作停止和 Handy 无待启动任务后，记录 operator_confirmed 并清除活动任务。队列保持暂停，待打印任务不变，不发送停止或后续打印指令。该确认不修改本地 end_execution_verified，也不伪造原生 quiescent 证据。新板就绪仍由下一次启动检查确认。

A single swap test can be ended through explicit operator review after its start and completion are observed. The request is bound to the device and attempt, rechecks fresh idle status, records operator_confirmed, and leaves the queue paused. It never dispatches another job or manufactures native quiescence evidence.

## 稀疏耗材测试包 / Sparse material preview

0.7.18a6 / 20261127.5 通过打包参数 sparse_materials=True 单独启用 STANDARD_SPARSE_PREVIEW；源码和稳定构建默认 False。测试包按标准接口的 used-materials 输入提交实际使用项，保留原始索引，不将来源编号 9 压缩为 1，不补造尾部耗材。仍校验编号范围/唯一性、完整类型、实际槽位在位、类型/颜色、文件散列及打印选项。映射数组及原始长度保留在本地发送记录，API 原生输出可能省略未使用尾项。

用户 plate 11 文件：项目耗材数 10，实际使用 id 9，G-code M620 S8A。使用 v2.5.14 离线参数构造函数复测：标准接口前 9 项与旧桥接一致，仅尾部第 10 项被省略，原文件 SHA256 不变。这是明确的受控兼容验证，未证明云端或实机接受省略尾项；不得据此宣称 AMS 实机或自动队列验收通过。需要 Open Bamboo 0.2.66 或更新版。原始 3MF 不打包、不修改、不自动发送。

The preview alone enables sparse source IDs and trailing-unused omission using the standard API's used-material list. Source IDs and slot checks remain intact. Offline builder comparison is not live acceptance. Stable builds retain the gate until the open trailing-length question is resolved.

## 本地运行状态用于显示 / Local running state for presentation

0.7.18a7 / 20261127.6：local_task_matches 要求新鲜在线快照、设备 id、连接代次、原任务标记和 opaque job_key 同时匹配，且本地曾记录启动。它仅用于本盘进度/暂停显示、标记队列任务正在打印，以及防止真实运行期间发生虚假的启动超时。不会填充原生 identity 或 standard_job_id，不影响控制权限或自动完成判定。未关联、断线、过期或其他任务不借用设备进度。侧栏的队列 monitoring 状态显示为队列运行中，不再因仍有 pending 任务误标为队列待开始。

Fresh locally matched observations drive display and liveness only. Native command identity and terminal-authority checks are unchanged. A device's generic printing state alone is never enough to assign progress to this attempt.

## 连接归一化与显式恢复 / Normalization and explicit reattachment

0.7.18a8 / 20261128.1 修复 PrinterConnection 对 observed_job 的遗漏。归一化只保留有长度限制的 job_key/task_tag/state，不放行任意原生字段。新增实际 OpenBambooCommands → PrinterConnection → FleetConnection → QueueService 的离线链路测试，覆盖过去测试直接注入设备对象而漏掉的字段过滤环节。

用户主动恢复监控时，可以在新鲜完整快照明确显示原任务正在打印/暂停，且唯一任务标记和已知设备 job_key 均匹配的前提下重建本地观察基线；归档旧记录并清除旧完成等待计时。此动作不派发命令、不自动重试、不重建原生控制身份、不产生完成证据。完成快照及外部任务不能触发这种重建。

Full normalization-chain tests now cover identity retention and explicit live reattachment. Generic device activity is insufficient. Operator reattachment never authorizes dispatch or treats an old terminal snapshot as a newly observed execution.

## 完成查询后的状态屏障 / Post-query snapshot barrier

2026-11-30：OpenBambooCommands.observe_submission 收到 terminal 后强制刷新宿主快照，检查 instance/session/capabilities_revision 与查询前一致，重新验证提交范围。队列随后的规范化 snapshot 使用该次查询后的数据，不再命中查询前的半秒缓存。缓存失效只影响读取，不发送打印控制。原生回执身份与设备 job_key 严格区分。

完整链路回归覆盖模型 A → 独立换盘 → 模型 B，以及重复回报、指定盘后暂停、人工换板、其他打印机完成、查询期间变忙/过期/重启/读失败。版本与现场步骤见 stage3-integration-20261130.md。模拟链路通过不是实机运动结束验收。

Terminal evidence forces a post-query snapshot with an unchanged instance, session and capability context. The full adapter/normalizer/fleet/queue tests exercise sequencing and adverse interleavings. No local observation substitutes for native terminal authority.

## 自主管理生命周期（当前策略） / Queue-owned lifecycle (current policy)

0.7.18a10 / 20261130.2：此前“本地观察仅用于显示、不能推进”的说明属于旧预览策略。现在由独立 completion_policy 判定，完整原生证据优先；缺少原生完成能力时，允许本次运行期间的连续任务历史 + 确认发送回执 + 明确 FINISH + 查询后同任务新鲜空闲 + 至少 5 秒两次稳定观察作为插件自己的继续依据。不是伪造原生 quiescent，也不是仅看设备空闲。原生明确负面/冲突证据仍阻止降级。

运行授权和稳定计时只在内存，不从数据库恢复；只保存审查决定和 UI 状态。完成日志新增 completion_decision.source 区分 native_correlated 与 queue_device_history。连接异常、失败、冲突、重启、人工暂停规则不变。详细责任边界与现场步骤见 queue-owned-lifecycle.md。

The new policy supersedes the earlier display-only local observation restriction. Runtime-only start evidence and idle-settling checks enable queue-owned completion, while explicit native contradictions remain blocking. Native evidence is never invented. See queue-owned-lifecycle.md for limits and acceptance steps.

## 连接代次格式兼容 / Generation alias compatibility

0.7.18a11 / 20261201.1：实机确认原生 completed 证据已经齐全，但 terminal 的 connection-1 与 snapshot/events 的 g1 被误当成不同连接。上游 c6291e3 两者同源 conn_seq。适配层仅规范确切 uint64 别名，保留原值，完成策略继续严格比较规范后的编号。不同计数和未知格式仍拒绝。测试修正为真实 wire shape，并增加拒绝变体的覆盖。页面展示具体阻挡原因，避免统一写成未结束执行。

## 正向回报与独立判断协调 / Affirmative receipt and owned-history coordination

a12：保留 job_key/started_at 并与当前设备任务核对。正向 matched/quiescent/error=0 完成回报在未绑定实机 job_id 时不再一律阻断独立完成策略；它本身也不授予独立完成权限。独立策略仍须观察到本次真实开始→完成并稳定空闲。初始 IDLE + 旧 completed 不能提前结束任务。由事件历史在一轮内首次观察到开始和完成，可以建立当前进程运行基线；重启后仅有旧完成记录仍不可复用。
