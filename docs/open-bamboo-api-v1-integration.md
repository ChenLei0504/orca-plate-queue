# Open Bamboo standard API integration

Development status: stage 2 observation and stage 3 command consumer with offline tests. This change is not installed on a printer host and is not a live-printer acceptance or a public release. Existing runtime version/build identifiers are unchanged.

## Connection and provider selection

The plugin binds `obn_queue_call_v1` and `obn_queue_free_v1` on the networking module Orca has already loaded. It uses the existing session, exposes no account credentials, installs no DLL, and leaves Orca callbacks intact.

A uniquely attached legacy bridge retains its status and command path. Only when no legacy bridge is attached does the standard API become the provider. The plugin never combines one provider's status with another provider's commands. An active task is pinned to its provider and durable submission scope. A provider/account change requires reconciliation, not automatic re-submission.

Stage 2 libraries remain read-only. The command consumer requires `command_protocol_revision = stage3-draft-1`, all required operations, and the advertised durable submission scope, retention policy and per-device lane limit. Per-device command and supply capabilities are checked again before submission. Unknown capabilities do not enable additional behavior.

## Queue-side command flow

1. Validate the frozen 3MF, printer/nozzle, material mapping and available capabilities.
2. Persist the submission scope, printer, task tag and unique idempotency key before calling `command.submit`.
3. Submit once. A missing/malformed reply or timeout leaves the attempt for reconciliation; it never creates a replacement key or automatically resends.
4. Query `command.get` with the persisted scope/key, then `job.get` with its correlated job ID. Restart recovery performs these queries only. Closing the queue does not issue legacy `cancel_submit` for a standard API attempt.
5. Keep command dispatch success separate from actual print start/completion. Preserve the validated observation in the completion journal.

The consumer accepts completion only with matching job identity, terminal state, printer-reported/reconciled evidence, `correlation: matched`, `quiescent: true`, timestamp, matching connection generation and a compatible current device state. A successful completion additionally requires error code zero. A different current job, opaque `job_key`, cloud acknowledgement, percentage or filename cannot substitute for this evidence.

Pause/resume/stop also require a matching current printer snapshot job ID and task tag. `skip_objects` remains disabled. A1 swap tasks can use the separately advertised `supply: none` capability only after explicit file-suitability confirmation. This means no automatic filament loading, not certification that G-code contains no extrusion/heating. The local confirmation is pinned to the frozen file hash. Empty materials and all options false are mandatory. Ordinary model jobs cannot select this mode. Existing bridge functionality remains available.

## Startup and refill observation

An accepted submission is monitored under its original persisted key. An idle printer or the previous plate's FINISH frame during upload does not immediately pause the queue. The consumer allows up to ten minutes for correlated startup; an identified preparing/printing/paused task is then monitored without that startup deadline. Missing terminal evidence after an observed task receives a 45-second reconciliation window before manual review. These windows never resend a command or authorize the next plate.

Model-task alerts keep observation running while scheduling is blocked. Every previously reported fault field must explicitly clear; a missing field after reconnection is not clearance. A terminal receipt still needs all existing printer-evidence checks. Swap alerts and failed tasks with alerts require review. Manual queue pauses and per-plate pause boundaries are preserved. `test_standard_lifecycle.py` covers these transitions using fake telemetry only.

## Material mapping

The current native implementation indexes its mapping array using `source_filament_id`. Queue slice IDs are one-based, so source 1 maps to native index `"0"`. Known AMS slot IDs are translated explicitly between the queue's `ams/0/tray/3` and API `ams-0-slot-3` forms. Supply and slot presence/type/color are rechecked before dispatch.

Sparse material IDs or unused mapping entries are rejected in preflight and at the command boundary. They must not be compressed/reindexed, or filled with invented external-spool selections. External-spool metadata remains `present: null`; configuration metadata is not proof of loaded filament.

## Reviewed upstream and remaining integration checks

Reviewed source: native tag `v2.5.11`, revision `dee3382a3b47da3f9ec14cea1f5dd3189c1e6b2c`, announced for Open Bamboo plugin 0.2.63. These findings refer to this source revision, not arbitrary future releases.

- `job_result` derives `printing` from a successful dispatch receipt. It does not yet expose matched successful terminal evidence. Snapshot jobs have an opaque job key but no correlated command job ID. The consumer therefore cannot safely advance a production queue or enable identity-bound controls on this version.
- `build_print_params` builds `ams_mapping` and `ams_mapping2`, but does not populate the detailed material metadata table. The supplied type/profile/source and target colors are not forwarded through that table. Live A1/P1S material acceptance remains unverified.
- `snake_mapping2_json` renders negative entries as external `255/0`, whereas the existing bridge distinguishes unused `255/255` from external `255/0`. Sparse jobs are blocked pending an agreed native representation.
- `skip_objects` and `supply: none` are not supported by the reviewed release. PR #10 head `4f40f3b6f9b9ba74586ba4ee8ef757eda7d73fce` adds user-confirmed no automatic loading; it was not merged at review time. Consumer support is capability-gated, not inferred from an announced version. See [PR #10 consumer review](pr10-consumer-review-20261124.md).
- Snapshot status age describes status ingestion, not independent task-state freshness. Missing fault or loaded-material fields must not be invented from temperatures or tray metadata.

Sources:

- [Stage 3 wiring PR](https://github.com/persano/open-bamboo-networking/pull/9)
- [Reviewed native implementation](https://github.com/persano/open-bamboo-networking/blob/dee3382a3b47da3f9ec14cea1f5dd3189c1e6b2c/src/queue_api.cpp)
- [Open Bamboo plugin 0.2.63 release](https://github.com/persano/open-bambu-networking-plugin/releases/tag/v0.2.63)

## Observation lifecycle

Buffers are bounded UTF-8 JSON, response identity/version is validated, and each native allocation is freed by its originating module. Calls are serialized. Session/capability changes invalidate cached state and watches. Observation leases are renewed through successful requests; plugin shutdown closes its own client only.

Multi-printer watches are bounded by advertised limits and a local ceiling of 32. Each client drains its own opaque event cursor. Snapshot cursors do not overwrite the poll cursor. Expired cursors cause a history-gap record and a fresh snapshot, never a fabricated completion. Unknown additive events are ignored while advancing the cursor.

## Offline validation and live acceptance

`test_stage3_commands.py` uses a fake C allocator/host, plus queue engine fixtures. It covers actual request shapes, capability/scope changes, material conversion and rejection, uncertain replies, restart recovery, close behavior, completion evidence, foreign jobs and a complete queue-to-C-API submission path. No printer or network library is loaded by these tests.

`test_none_swap.py` covers container/CRC checks, unchanged user-supplied content, confirmation/hash binding, capability changes, exact empty-material payloads and correlated swap completion. `test_plugin.py` covers confirmation persistence and rejected saves. `test_page.cjs` checks Chinese/English feedback, identity-bound controls, unsupported skip, capability-gated swap settings and confirmation reset on file/nozzle changes. Existing bridge and AMS refill recovery tests remain part of the regression suite.

Before installation or a release: obtain a native build with agreed correlation/material behavior; verify its capabilities on the actually loaded module; compare A1/P1S status with Handy; then perform supervised print, pause/resume/stop, reconnect, restart and manual plate-change acceptance. Automatic A1 swapping requires separate acceptance of the user-confirmed no-automatic-loading workflow with the actual printer and selected kit file. Keep the working bridge until those checks pass.

## Local validation — 2026-11-25

- Current source built with `build_plugin.py`.
- Python regression suite: 483 tests passed, including 16 standard lifecycle regressions.
- Page workflow suite: 120 tests passed.
- A temporary wheel from current source compiled and passed metadata, package-content and fake-Orca import checks (3 tests). It was removed after verification.
- `git diff --check` passed. No printer commands, installation, commit, push or release were performed.
- At that earlier check PR #10 remained open at head `4f40f3b6f9b9ba74586ba4ee8ef757eda7d73fce`. It subsequently merged as `ddc99094c4e9d90fe33c0d80942fabe35e487d3d`. See the comparison below for the newer evidence; the earlier review is retained as historical context.

## Compiled compatibility comparison — 2026-11-25

Added `tools/compare_standard_api.py` and [the compatibility report](standard-api-compatibility-20261125.md). Each of the released `abb8a72` and merged `ddc9909` revisions was compiled into an isolated probe: 6 material-mapping cases and 8 Windows file-open cases. No network/dispatch function is linked into the probe. Sources are hashed in the evidence manifests.

Continuous AMS/external slot selections agree with the bridge. Detailed material metadata is absent from the new cloud request; sparse unused sentinels and trailing entries differ. These are observed parameter differences, not proof of a printer feed failure. Sparse jobs remain gated in the consumer.

The queue reader's narrow UTF-8 file-open expression fails for short Chinese paths on this ACP-936 host. The existing `native_narrow` conversion resolves that case in isolation, but not all Unicode; explicit wide extended-path controls read all eight inputs. This is an isolated file-open reproduction, not installed-DLL acceptance. It does not invalidate the configuration/log/certificate path fix already released by upstream.

The author confirmed in [comment 7152159256](https://github.com/persano/open-bamboo-networking/pull/7#issuecomment-7152159256) that receipt-to-printer job correlation is not yet implemented. That remains necessary before automatic queue advancement. No native implementation, installed plugin, public release or current queue has been changed by these probes.

## 0.2.65 integration preview — 2026-11-25

Pinned v2.5.13 (`b3f388e81704df5b65616ca4a8d9f1221d203272`) was compiled into the same isolated probe: 6 mapping and 8 file-open cases. Results agree with the previous two revisions; the 14 cases executed successfully, but the reported mapping differences and narrow-path failures remain. This is not installed-library or live-printer validation.

`tools/build_stage3_preview.py` packages current runtime sources with an explicit prerelease version/build and a bilingual integration notice. It does not change stable version sources, install anything, or include networking binaries. Existing output directories containing files are rejected. Example: `python tools/build_stage3_preview.py --version 0.7.18a1 --build-id 20261125.1 --output integration-dist/0.7.18a1`.

The preview retains legacy-provider preference and completion-evidence gates. Upstream 0.2.65 supports no-automatic-loading submissions but does not implement receipt-to-live-job correlation. Consequently a package is ready for controlled integration, not unattended automatic queue acceptance.

Preview artifact `integration-dist/0.7.18a1/Orca_Plate_Queue_win_x86_64.whl` was built as 0.7.18a1 / 20261125.1. Targeted packaging/command/lifecycle/no-feed/refill tests: 67 passed. Five checks on the actual preview wheel passed (RECORD integrity, page/service identity, package content, fake-Orca import and bilingual assets). No installation or actual printer execution was performed.

## Independent 0.2.66 retest — 2026-11-26

See [the new report](standard-api-compatibility-20261126.md). Five mapping cases now agree; only the trailing-unused case differs. The actual upstream path helper and extracted slurp_file pass all eight local file cases. Full hash/ZIP/MD5/FTPS, installed-library and printer tests are not covered by this probe. Job completion correlation remains pending. No runtime provider, installed DLL or queue was changed.

## PR #11 consumer preparation — 2026-11-26

Reviewed the public PR at commit `84515397a7252c863debd450c09ef34602ef9528`:
https://github.com/persano/open-bamboo-networking/pull/11
It was open and unmerged at this check. No installation or printer command was performed.

The consumer keeps the native device `state` separately from the retained job state. A terminal job mapped to `FINISH` cannot by itself establish that the device is idle. Standard submissions check explicit idle status, and terminal handling requires a fresh, online snapshot after receipt observation, a matching job identity, matching connection generation, `source: printer_report`, `correlation: matched`, and strictly boolean `quiescent: true`. Existing pause controls continue to apply. Other sources, receipt-only recovery, unknown outcomes, and external jobs cannot authorize continuation.

The current PR intentionally emits `quiescent: false` and `error_code: null`. Neither is coerced to a successful result. The existing consumer additionally requires an explicitly numeric zero terminal error code for successful continuation. This is a consumer restriction that must be reconciled with the author before claiming that changing only `quiescent` will enable integration. Missing numeric error evidence must not be silently manufactured from an absent telemetry field. Both blockers have specific Chinese and English messages.

Regression coverage includes the current PR response shape, strict boolean handling, null errors, independent idle state, fresh/online status, refreshed state after a potentially slow receipt query, restart fallback, unknown outcomes, external jobs, and exactly one distinct plate-change submission after all gates pass. Future-proof positive fixtures are hypothetical (`quiescent: true`, numeric zero); they are not evidence that this PR or any released library supports automatic continuation.

### 中文说明

已保留独立设备空闲状态，并在任务回执查询后重新读取快照；任务状态为“完成”不能代替设备空闲检查。标准接口只有在本任务关联完成、结束代码执行确认、同一连接代次、在线且状态新鲜，并且现有错误检查通过后，才会进入下一步。重复刷新不能重复发送。

PR 当前的 `quiescent: false` 会阻止续盘。此外，我们原有实现要求完成错误码明确为 0，而 PR 返回 `null`；这项差异需要向作者确认，不能只等待布尔值改成 true 就宣称可自动续盘。暂未修改旧桥接，也未安装或操作真实打印机。

## A1 single swap test — 2026-11-27

Preview 0.7.18a3 / 20261127.2 adds an explicit single-run action in the plate handling card. It needs no pending model, checks the selected device and frozen file hash, requires on-site confirmation, persists the test identity before dispatch, and stops after the test even when normal automatic continuation is enabled. A test with unknown or non-quiescent terminal evidence remains under review and never schedules the next print. No native library is bundled or replaced. Live printer acceptance is still pending.
