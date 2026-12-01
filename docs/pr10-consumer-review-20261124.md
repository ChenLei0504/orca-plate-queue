# PR #10 consumer review — 2026-11-24

Reviewed head: `4f40f3b6f9b9ba74586ba4ee8ef757eda7d73fce` against `dee3382a3b47da3f9ec14cea1f5dd3189c1e6b2c`. At inspection PR #10 was open, ready for review, and not merged. This document is a local review; no comment or approval has been posted.

## Responsibility boundary

The new contract matches the requested boundary. `supply: none` means user-confirmed no automatic filament loading. The native library checks the selected plate entry, CRC and file hash; it does not certify G-code content. Empty materials and all three options false are mandatory. No extra acknowledgement field is needed in the native payload: the queue saves confirmation against the exact frozen file SHA-256 and printer configuration.

The queue consumer now supports this capability for the selected A1's swap task. Old files are not silently upgraded to the new mode. A new file/nozzle selection clears the UI confirmation. Missing capabilities or a changed hash reject dispatch. Existing bridge behavior is retained; a `none` task never falls back to external-spool submission through the old bridge.

## Source review observations

1. The PR changes `queue_api.cpp`, its tests and the contract README. It advertises `none`, accepts only empty materials/all-false options, reads `Metadata/plate_<index>.gcode` through the ZIP reader with a 64 MiB limit and checks the byte hash before dispatch. No G-code command allowlist remains.
2. Empty materials produce empty mapping arrays; `task_use_ams` is false. The LAN and cloud builders pass empty mappings rather than adding an external slot. This is source-level tracing, not proof of firmware behavior. A1 live acceptance still needs to confirm there is no manual-insertion prompt and the original 3MF bytes are used.
3. Windows path compatibility needs attention before broad distribution. Both `zip::read_entry` (`src/zip_read.cpp`, line 83 at this head) and `sha256_file_hex` (`src/queue_api.cpp`, line 1043) open UTF-8 API strings through narrow `std::ifstream` constructors. No explicit UTF-8-to-native filesystem path conversion is visible here. Please add coverage for Chinese/emoji user-profile paths and Windows extended paths, and use an explicit native-path conversion if these fail. We have not run this C++ path on an installed Orca build; this is a source-review concern, not a reproduced hardware failure.
4. Existing stage 3 blockers are unchanged by this PR: `job_result` still derives printing from dispatch receipts, with no matched successful terminal evidence, and snapshot jobs do not expose the returned correlated job ID. The consumer will not auto-advance from these receipts. `build_print_params` also still does not populate `ams_mapping_info`; the sparse mapping sentinel difference remains. These are separate from the `none` responsibility-boundary change.

## Consumer acceptance covered offline

- Exact `supply: none`, empty materials, all-false options; no invented native fields.
- Capability removal, missing/stale confirmation, modified frozen file, wrong printer, wrong task role and conflicting mapping/options prevent dispatch.
- User-supplied content is not rewritten or screened by command semantics; malformed archive/CRC/nozzle/plate selection still fails.
- Saving binds the explicit confirmation to the frozen file hash; rejected saves preserve the previous configuration.
- A live correlated swap can be monitored without a model-job row. Only matched quiescent terminal evidence clears the occupied plate and permits the next step.
- Chinese/English confirmation text, polling preservation, file/nozzle changes and unavailable-capability feedback.

The native C++ suite was not executed in this review. The author's reported native test results and the consumer's offline tests do not replace A1/P1S acceptance.

## Suggested follow-up to the author (not sent)

The revised responsibility boundary works for us, and the queue-side consumer is now implemented with capability gating and explicit file-suitability confirmation bound to the frozen 3MF hash. We send the file unchanged with `supply: "none"`, empty materials and all options false; no additional payload confirmation flag is necessary.

Before calling the new path ready for users, could you cover UTF-8/extended Windows paths in the ZIP reader and hash reader? Both currently use narrow `std::ifstream` with the API path string. Chinese user-profile paths are relevant to our installs.

Separately, while integrating against this head we found that `job_result` still derives `printing` from dispatch acknowledgement and does not provide matched successful terminal evidence, and snapshots do not expose the correlated returned job ID. We keep automatic continuation and identity-bound controls gated accordingly. What is the intended next implementation step for the printer-evidence correlation? We also still need to resolve the detailed AMS mapping and sparse-slot representation before full A1/P1S acceptance.

These follow-ups are about transport, lifecycle and platform compatibility; we are not asking to reintroduce G-code content validation. Our existing bridge remains in use until live acceptance is complete.

Sources: [PR #10](https://github.com/persano/open-bamboo-networking/pull/10), [pinned queue implementation](https://github.com/persano/open-bamboo-networking/blob/4f40f3b6f9b9ba74586ba4ee8ef757eda7d73fce/src/queue_api.cpp), [pinned ZIP reader](https://github.com/persano/open-bamboo-networking/blob/4f40f3b6f9b9ba74586ba4ee8ef757eda7d73fce/src/zip_read.cpp).
