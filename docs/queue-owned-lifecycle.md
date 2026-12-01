# 插件自主管理任务生命周期 / Queue-owned job lifecycle

本版将连接发送与任务编排分开。Open Bamboo 负责复用 Orca 的登录会话、发送文件和耗材映射、返回设备回报与发送回执；插件负责每台机器的任务关联、完成判断、换盘顺序、暂停和恢复。无需再安装独立联网服务或覆盖联网 DLL。


## 本次修复（2026-12-01） / Connection-generation compatibility

本次实机记录已有 matched/completed、error_code=0、quiescent=true，但快照使用 g1，terminal 使用 connection-1。上游 c6291e3 的 conn_generation() 与 job_result()/enrich_job_locked() 使用同一个 conn_seq，却输出不同前缀；此前严格字符串比较错误地阻止完成。

现在仅将确切格式 connection-<无前导零的 uint64> 规范为 g<同一数字>，同时保留 reported_connection_generation 原值。不接受不同数字、大小写变体、额外后缀、超范围或任意相似字符串。其余任务、会话、在线、空闲和完成证据检查保持不变。完整链路测试改为使用真实的两种格式，覆盖连续模型、换盘和不匹配编号。

已有任务若已进入核对状态，不会因安装包自动重发。安装需要重启，原生进程内关联证据可能丢失，旧任务仍须核对一次；后续正常任务不应每盘要求人工确认。请等当前任务结束后再安装，不要通过重复发送处理卡住的任务。

The printer snapshot and terminal proof used g1 and connection-1 for the same upstream counter. The adapter now normalizes only this verified uint64 alias, preserving the reported value. Different counters and unknown spellings remain blocked. Full-pipeline fixtures now reproduce the real wire formats. Existing held tasks are not automatically resent or resumed; restarting for installation may require one review of the old task.


## 完成路径协调修复 / Coordinating the two completion paths

a12 修复：本次实际记录中，原生完成时间紧跟发送，仅相隔约 2 秒；插件随后另行观察到本盘实际启动与完成。a11 将“存在原生 terminal”一律当作独立路径的阻挡条件，因此有正向完成回报却未绑定实机 job_id 时，两条路径互相阻挡。

现在，完整原生证据只有与当前设备任务一致才直接使用；正向但绑定不完整的完成回报不再阻挡插件根据本次运行历史独立判断。失败、取消、未知、错误码异常、quiescent=false 等仍阻挡。独立路径仍要求确认发送、本次运行期的真实开始→完成、同一设备任务与代次、重新读取的新鲜空闲状态及 5 秒稳定观察，不靠原生的旧完成回报推进。

同时修复两项边界：发送后仍处于初始空闲时，不能仅凭原生 completed 提前结束任务；短任务的开始和完成事件在同一轮读回时，仍能识别本次运行历史。保留原生 job_key 和 started_at 用于区分发送回执编号与设备任务身份。两种完成路径、短任务、旧回报和完整模型→换盘→下一模型均有回归测试。

This update prevents affirmative but incompletely bound native terminal reports from vetoing independently verified queue history. Negative/unknown evidence remains blocking. Initial idle plus a possibly old native completion cannot finish a new attempt. Start and finish events received in one poll after preparation establish runtime history without requiring a lucky intermediate snapshot. Native job_key and started_at are retained for diagnostics. Physical acceptance remains pending.

## 完成判断

两条路径都使用本次唯一提交标识，不能重发不确定的任务。

1. **原生关联路径**：完整、匹配的原生完成证据和查询后的新鲜空闲状态满足现有检查时，按队列设置继续。
2. **插件独立路径**：原生接口仅提供发送状态，或没有 job.get 能力时，插件使用自己记录的设备回报。必须在本次运行期间看到同一设备、同一连接代次、同一任务标记与设备任务编号开始打印，并随后明确回报 completed/FINISH。发送回执必须确认本次提交成功；查询之后重新读到同一任务完成、设备在线且空闲，再持续复核至少 5 秒、至少两次，才允许下一步。

5 秒是队列的稳定观察窗口，不是对任意 3MF 的运动结束证明，也不会伪造原生 quiescent=true、job_id 或错误码。任务记录明确区分 native_correlated 与 queue_device_history 两种决定来源。用户负责所选 3MF 是否适合自己的打印机及换盘机构；插件负责正确发送和编排，并核对收到的执行回报。

原生明确报告失败、取消、unknown、身份冲突或终态证据不满足条件时，不用独立路径覆盖。传输错误、账号变化、回执不匹配也不能当作“不支持 job.get”跳过。command.get 发送回执仍是必需接口；并非只要发送成功就自动续盘。

## 中断与其他机器

- 每台机器独立保存任务身份，其他机器的 FINISH 不结束当前盘。
- 100%、空闲、仅同名、旧 FINISH、只有发送成功，均不能构成独立完成判断。
- 断线或过期状态会清除稳定计时；连接代次、会话或事件历史中断需要重新核对。
- 运行中缺料暂停、随后同一任务恢复打印，可以继续跟踪。明确完成后又回报运行则视为冲突，不能平滑成成功。
- 重启不恢复自动运行，也不从存档恢复独立完成授权或稳定计时。用户恢复监控时，只有仍在执行的同一任务能够重新建立运行基线；旧完成状态不自动推进。
- 指定盘后暂停、手动换板、换盘后等待确认和最后一盘保留规则不变。单次换盘测试永远只运行一次。

## 安装与现场验证

本包版本 **0.7.18a12 / 20261201.2**。先让当前打印完成，再本地安装 WHL、完整重启 Orca，并核对页头版本。包不自行安装，不含账号、联网 DLL、换盘 3MF 或用户队列数据。

Open Bamboo **0.2.66** 可测试独立路径，不必等 0.2.67 的原生完成关联能力。作者发布 0.2.67 后，完整原生证据仍优先使用。连接来源应显示标准接口；如果仍连接旧桥接，测试结果不代表新路径。

先现场运行一次换盘，观察物理动作停止与页面“正在确认完成”的时间关系；完成后应结束试运行且保持队列暂停。然后现场测试“短模型 A → 换盘 → 短模型 B”，核对每项只执行一次、板就位后才启动 B、最后一盘不再换盘。再验证“此盘完成后暂停”和 P1S 人工换板。不要从单次发送成功推断整条队列已验收。

稀疏耗材预览保持启用：源编号不压缩，但标准接口可能省略未使用尾项，仍需核对实际 AMS 进料槽。新完成策略已经通过离线链路测试，A1 机构和实际文件的全流程仍待现场验证。

## English

Open Bamboo supplies the existing Orca session, dispatch, material mapping, printer reports and durable dispatch receipts. The queue owns per-printer scheduling and job lifecycle tracking. No additional service or networking DLL replacement is required.

Complete native correlation remains preferred. When lifecycle querying is unavailable or only describes dispatch, the independent policy requires a confirmed receipt, an observed start followed by an explicit FINISH/completed report for the exact printer, connection generation, unique task tag and native job key, and fresh online idle status re-read after the query. The state must remain eligible for at least five seconds across at least two checks. This interval is a queue policy, not proof that arbitrary G-code has physically stopped. It does not fabricate native quiescence or error values; the journal identifies the decision source.

Explicit native negative/conflicting evidence is never overridden. Unknown dispatch, transport/session errors, stale or foreign jobs and incomplete history cannot advance the queue. An unsupported or absent job.get is optional; command.get dispatch receipts remain required. Restart requires operator review and a new live attachment, never reuse of a persisted completion grant. Pause-after-plate, manual plate handling, one-shot swap and final-plate retention still apply.

Install 0.7.18a12 / 20261201.2 after the active print finishes and fully restart Orca. Open Bamboo 0.2.66 can exercise the independent path; there is no need to wait for 0.2.67. First supervise one swap, then two short models with exactly one swap between them. Confirm final motion and plate placement before progressing. Offline regression tests are not physical A1 acceptance. Sparse-material feeding still needs verification.
