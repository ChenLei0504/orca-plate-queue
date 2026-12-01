# Proposal: versioned native queue integration API

**Design review only — no implementation, no upstream support claim, and no changes to the current queue runtime.**

Following the maintainer's reply, this proposal places the API in the Open Bamboo **native networking library**, not in OrcaSlicer. It supersedes our earlier host-registers-a-sidecar proposal for this discussion. Export names, limits, and field names below are suggestions for review.

Consumer: [Orca Plate Queue](https://github.com/ChenLei0504/orca-plate-queue).

## Problem and scope

Our current adapter forwards the networking ABI and observes the host session. Installing a networking update can replace its entry DLL. A supported, versioned API would let the queue bind the library already loaded by Orca, without replacing files or depending on C++ class layouts.

Open Bamboo owns networking, the authenticated session, command execution, and status ingestion. The queue owns scheduling, storage, UI, filament selection, and decisions about when a plate-change task may run. No passwords, access codes, account tokens, client secrets, or raw agent pointers cross this interface. No HTTP listener or second cloud login is proposed.

Initial device scope: cloud-connected A1 and P1S, multiple devices in the **one existing host account/session**, single nozzle. Multiple simultaneous accounts, LAN-only connections, cameras, and additional nozzle topologies are outside this first proposal. The transport can later advertise additional capabilities.

The exchanges in `examples.json` are independent illustrative examples, not a chronological session transcript. All identifiers, paths, and hashes are synthetic.

## 1. Discovery and C boundary

See `obn_queue_api_v1.h` and the two JSON Schema Draft 2020-12 files. Schema identifiers use `example.invalid` as placeholders, not deployed endpoints.

The consumer resolves `obn_queue_call_v1` and `obn_queue_free_v1` on the networking module already loaded by the host. If either is absent, integration is unsupported. An older library without these exports cannot literally return JSON; the **consumer** handles the missing export without invoking a guessed function. The consumer does not load another networking library or modify the host's callback registration.

A `capabilities` request is valid without a client or login. Its result advertises API versions, supported operations, command kinds, features, and resource limits. Device snapshots additionally advertise per-device commands and print options. Consumers must check both before use. Presence of an export alone does not mean printing is available.

Calls take bounded UTF-8 JSON and return a library-allocated response, freed only with the matching export. Lengths exclude the optional trailing NUL. No size-probe call that might execute a command twice. Reject malformed UTF-8, duplicate JSON keys, embedded NULs, excessive nesting (suggested depth 32), oversized requests, and unsupported fields before accepting a command. The library catches exceptions at the ABI boundary.

All calls return promptly from cached state or enqueue asynchronous work; no cloud requests, file hashing, uploads, or waits for printer acknowledgement on the calling/UI thread. Calls are thread-safe and not made from `DllMain`. The library must remain loaded until all calls and returned buffers are released; unloading/replacing a live library is not supported.

## 2. Clients and multiple printers

`client.open` allocates a bounded, process-local consumer ID and lease (suggested default 120 seconds). The ID is an opaque resource handle, not a credential and not a security boundary between code in the same process. Host plugin permissions still apply. Successful calls from a client renew its lease. `client.close`, lease expiry, and host shutdown release its observation interest.

`devices.list` returns the currently authorized device inventory without subscribing or changing Orca selection. It is bounded (proposed maximum 1024 devices; return a capacity error rather than silently truncate). `snapshot.get` may request only a subset of the client's watched devices.

`watch.set` supplies the client's complete desired device set, atomically. Validate the entire set against the current authorized device inventory before changing anything; otherwise reject with no partial subscription. Enforce advertised client/device limits (suggested ceiling 32 devices per client, actual implementation may be lower).

The native dispatcher maintains reference-counted interest from **Orca and each queue client**. Observe status after native ingestion/normalization, alongside existing Orca dispatch. Adding or removing queue interest must not replace the existing Orca callback, select another device in Orca's UI, change the active agent, or unsubscribe an Orca-owned subscription. Closing one queue client cannot remove another client's observation.

An optional full-status refresh is requested/coalesced internally when necessary. No periodic aggressive `pushall` from every consumer. Unknown/missing telemetry stays unknown. `status_age_ms` is time since receipt of relevant printer status, not time since a browser poll. Connectivity and state freshness remain distinct.

Client-close semantics: observing stops; queued work that has not begun upload is cancelled; an in-progress upload is asked to cancel where supported. A possibly dispatched or running physical job is **not** automatically stopped. Results remain bounded in the native receipt store for the original client lifetime; close/expiry ends that lookup guarantee and requires the consumer to reconcile rather than resend.

## 3. Snapshots, events, and lost history

Use polling of a native event buffer rather than foreign-language callbacks. This avoids calling Python from native/network threads.

- `watch.set` and `snapshot.get` return complete cached per-printer snapshots plus an opaque cursor captured under the same synchronization as event insertion.
- Poll `events.poll` after that cursor. A null cursor explicitly establishes the current tail with no historical events; use the snapshot cursor to avoid missing transitions. Events are ordered by native ingestion, scoped to the requesting client, and have opaque cursors (strings, not JavaScript numeric sequence counters).
- Events: `printer.status`, `job.state`, `command.result`, `session.changed`, and `capabilities.changed`. Status events are complete normalized snapshots, not raw MQTT deltas that consumers might merge incorrectly.
- Poll does not consume events globally; each client maintains its own cursor. Retrying the same cursor is harmless. A response is bounded by both item count and bytes; `has_more` plus `next_cursor` allows draining it. Never silently truncate an individual event. Oversized telemetry must be rejected or normalized within advertised limits.
- Changing watch membership invalidates that client's old stream cursor. The returned watch snapshot/cursor starts the replacement stream.
- If retention is exceeded, return `cursor_expired`; do not silently skip events. The consumer gets a fresh snapshot/cursor and reconciles its durable current-task record. A snapshot cannot reconstruct a missed completion by itself.

Recommended starting limits: 4 clients, 32 devices/client, 4096 retained events, up to 15 minutes subject to capacity, 256 events/poll, polling no faster than 500 ms. These are proposals and must be advertised, not assumed.

A `job_key` is a native opaque identifier correlated to one physical printer job. It may be null when reliable correlation is unavailable. A user-visible filename, 100% progress, or an upload success is not sufficient completion evidence. `job.state` identifies its evidence as `printer_report`, `reconciled`, or `unknown`; consumers must not automatically swap on unknown/conflicting evidence. Define `reconciled` as a native determination from documented task identifiers/status, never temperature or timeout inference.

## 4. Asynchronous commands and receipts

`command.submit` validates shape, session, capabilities, authorization, bounds, and capacity, then reserves an idempotency receipt and enqueues work. `accepted` means acceptance by the library only. Commands are serialized per device; the implementation may impose a global upload limit and return `busy` before acceptance. Immediately before dispatch, recheck device state, freshness, session, and (for job controls) job identity.

Receipt state is `accepted`, `working`, `succeeded`, `failed`, `cancelled`, or `unknown`. `stage` can describe hashing/upload/dispatch/acknowledgement, but consumers do not infer terminal success from stage text. Observe results via `command.result` events or `command.get`. For printing, command success means confirmed dispatch acceptance **not print completion**; actual job start and end arrive as job events. Controls succeed only with an acknowledgement or reliable resulting-state confirmation; an SDK return without that evidence stays working or becomes unknown after a bounded timeout.

`request_id` is also the submitted command's ID. Scope idempotency by `(instance_id, client_id, session_epoch, request_id)`. An identical parsed command retried under the same ID returns the same receipt. The same ID with different content returns `request_conflict`. Compare normalized structured content, not JSON whitespace or key order.

Reserve receipt capacity before accepting work. Do not silently evict IDs and thereby allow duplicate physical actions: suggested 4096 receipts/client/session, reject further submissions with `capacity_exceeded` when full. This guarantee ends at client expiry/close, session change, or process exit. An internal failure after acceptance can leave the caller uncertain: query/retry the same ID within that scope, **never invent a new ID to retry blindly**. After scope loss, reconcile the printer before further scheduling.

A receipt is not a durable replacement for the queue's own task journal. Persist the request ID and intended task before calling. No promise of exactly-once physical execution across process crashes, SDK ambiguity, or network failure.

## 5. Print payload and material mapping

The proposal uses a local sliced single-plate 3MF path, SHA-256, plate index, task tag, selected supply source, explicit material mapping, and print options. Only files the user authorized the queue to use should be submitted; this API does not bypass the host's file permissions. Paths are UTF-8; preserve Unicode and long paths without lossy conversion. The native implementation asynchronously verifies and retains immutable upload bytes/a locked file; hashing a path and reopening changed bytes later is insufficient.

`source_filament_id` is the ID from the sliced plate's filament metadata, not a zero-based position guessed by the caller. `slot_id` is an opaque value from the native snapshot. Explicit source type/profile/color and target color enable validation and construction of the existing native AMS fields. Native code cross-checks the file, slot identity/type, supply source, and supported options before upload. It retains the distinction between unused project filament indices and an explicitly selected external spool. Missing/inconsistent mapping or unsupported topology returns an error; never silently select external supply.

No automatic refill policy is imposed on Open Bamboo: the queue resolves its configured backup group before submission and native code rechecks that mapping. No AMS configuration is changed by observing or sending a job.

**Material-free mechanical plate-change jobs are an open design point.** The initial print schema intentionally requires at least one material and does not pretend to cover this case. Our current adapter supports specific inspected files without extrusion; we need an explicit optional capability/payload and agreed validation semantics before migrating A1 automatic plate changing. Empty mappings must not silently mean external spool or "safe mechanical job". The queue stays on the existing implementation until required feature parity is validated.

`pause`, `resume`, `stop`, and `skip_objects` require the expected `job_key`; mismatches or missing reliable identity are rejected. `skip_objects` uses printer-native IDs. If every remaining object would be skipped, return `would_end_job` for this initial contract; the queue can separately ask for explicit stop/continue intent. `cancel_upload` names a prior print command from the same client/device. If dispatch may already have happened, return `too_late` or an unknown outcome, never reinterpret it as a printer stop.

## 6. Session/capability changes

Every JSON response carries `instance_id`, `session_epoch`, and `capabilities_revision`, including errors.

- `instance_id` changes when the library process instance is recreated.
- `session_epoch` is opaque, exists even when signed out, and changes on login/logout/account switch/agent replacement. It is not an account identifier or token.
- `capabilities_revision` changes when negotiated operation/material/device support changes.
- Per-device `connection_generation` changes when its transport reconnects. This does not imply a new account session. Mark cached state stale until refreshed and retain any uncertainty about missed terminal events.

Except for capabilities/client-open, requests echo the observed session epoch. A stale epoch returns `session_changed` before doing work, with the current epochs in the response. Clients query capabilities and explicitly watch the desired devices again. Logout/account change purges prior device snapshots and event data and invalidates watch interests and pending undispatched commands. Already-dispatched physical jobs are not stopped; their outcome may be unknown. No command is replayed into the new session.

Session/capability events are best-effort notifications, not the sole detection mechanism: response epochs and capability queries remain authoritative even if events were lost. After any epoch/revision change, refresh capabilities and snapshots before another command. Connection-only reconnect also requires fresh task evidence; do not infer completion from disappearance.

An unknown operation, unsupported capability, or incompatible API version returns `not_supported` / `unsupported_version` with no side effects. Optional additions are append-only and capability-gated. Existing field meaning and required fields do not change in v1; breaking changes get v2 exports. Readers ignore unknown response fields and unknown event kinds (advancing the cursor), but never treat an unknown job/command state as completion. The schemas describe currently proposed variants; future append-only variants require extending the schema, not changing existing variants.

Suggested error codes: `invalid_request`, `not_supported`, `unsupported_version`, `signed_out`, `session_changed`, `client_expired`, `cursor_expired`, `not_authorized`, `device_unavailable`, `stale_status`, `busy`, `capacity_exceeded`, `request_conflict`, `file_changed`, `invalid_mapping`, `job_mismatch`, `would_end_job`, `too_late`, `result_unknown`, `internal_error`. Unknown codes are non-success. `retryable` does not authorize automatic resubmission of an uncertain physical command.

## 7. Incremental delivery and review questions

Suggested review sequence, not a promised implementation schedule:

1. Review header, schemas, lifecycle, multi-printer ownership, and the open material-free case.
2. Implement capability discovery and read-only multi-printer snapshots/events. Validate alongside Orca's original device UI.
3. Add async receipts and normal single-nozzle print submission, then controls, then the agreed mechanical-swap capability. Each feature is separately advertised.
4. Integrate the consumer and test update/restart/reconnect behavior before retiring the forwarding adapter.

Review questions:

- Where should observer fan-out sit relative to the existing native state cache and Orca callbacks?
- Can watch ownership be maintained without disturbing host-selected subscriptions, and what device/client limits are realistic?
- Are polling cursors and retained command receipts preferable to callbacks for this library?
- Is the proposed native-owned response buffer acceptable, or do you prefer a different allocator-safe C convention?
- What is the preferred no-material print contract for a verified mechanical swap task?

Acceptance cases: two printers plus Orca's live UI; independent consumer close; slow consumer/cursor expiry; logout/account switch; reconnect while a task finishes; duplicate request with same/different payload; upload cancellation racing dispatch; foreign task controls; sparse AMS IDs/external spool; Unicode/long paths; and old libraries missing the exports. Neither prototype tests nor matching exported function names prove actual AMS feeding or mechanical plate placement.

This proposal does not make printing survive Orca process exit or permit live native-library replacement. Networking updates still take effect at a safe restart; the improvement is that a compatible new library exposes the same API without users repairing a replacement DLL.
