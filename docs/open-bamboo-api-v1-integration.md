# Open Bamboo v1 read-only integration

Status: consumer implementation with offline tests; not live-printer acceptance. Runtime version 0.7.17, build 20261121.2.

Reviewed upstream source: `persano/open-bamboo-networking` revision `0c4b24d`, bundled according to Open Bamboo plugin release 0.2.58. The contract exports `obn_queue_call_v1` and `obn_queue_free_v1`. Stage 2 advertises seven operations and an empty `command_kinds` array.

## Provider selection

A uniquely attached legacy bridge retains its existing status and command path. Only when no legacy bridge is attached does the consumer select the standard API. It never combines a standard-API snapshot with a legacy command stream. Calls bind only module handles already loaded by Orca; no DLL is loaded from a path and no account files are accessed. Conflicting standard-API sessions are rejected instead of guessed. Changing providers still requires a normal host restart and queue reconciliation.

## Observation lifecycle

The client uses bounded UTF-8 JSON buffers, validates response identity/version and frees each allocated native response with the originating module. Calls are serialized. Capability/session revisions invalidate watches and cached state. Client expiry opens a new observer; session changes reuse the surviving client with the new epoch. Successful calls maintain the 120-second lease. Closing the plugin closes only the observation client, never Orca's session/agent.

The inventory is observed atomically through watch.set, bounded by the advertised limit and a local ceiling of 32. Every poll advances its own opaque cursor; snapshot.get never overwrites the poll cursor, so intervening events are not skipped. Polling respects the advertised minimum interval. Cursor expiry records a history gap and takes a fresh snapshot. This cannot reconstruct a missed terminal event and never triggers a plate swap. Unknown additive event kinds are ignored while advancing the cursor.

Snapshots preserve unknown nozzle and material-presence fields. Slot IDs remain opaque; the known AMS numeric spelling is interpreted only for human-readable labels, never for command mapping. Opaque job keys are not reinterpreted as legacy task identities. Local cached ages increase with monotonic elapsed time.

## Intentionally unavailable

The new provider rejects all submission/control requests even if a future upstream version adds command capabilities. QueueService also rejects read-only snapshots at its device boundary, so restored legacy attempts cannot be marked complete from this stream. New API support does not remove the legacy adapter requirement for automated printing yet.

Before stage 3 integration, agree on command idempotency/receipts, correlated job identity and completion evidence, AMS source-ID mapping, native object IDs, nozzle/fault readiness information, and verified non-extruding mechanical plate-change jobs. Current upstream snapshot status_age_ms measures status ingestion; it must not be assumed to provide independent task-state freshness or fill missing fault data.

## Validation

Fake allocator and fake host tests cover buffer release (including malformed replies and errors), capability discovery, legacy selection, multi-device inventory, event pagination/cursors, rate limits, session/account changes, lease expiry, unknown events, close semantics, and command rejection. Engine and bilingual DOM tests ensure read-only status cannot advance a queue or enable print controls. No real printer commands are part of these tests.

Live acceptance remains: verify Orca has actually loaded the new library, compare A1/P1S state and AMS with the device UI/Handy, check concurrent device updates and account/reconnect transitions, and check client cleanup on plugin reload. Do not replace networking files or restart Orca while a queue is active.
