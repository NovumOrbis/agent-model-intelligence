# Security policy

AMI is a paused research copy with no maintenance commitment; reports are handled on a best-effort basis. Please report suspected vulnerabilities privately whenever the primary channel is available.

## Supported versions

Only `main` is in scope. This repository is a paused research copy. It has no released consumer action, and the historical `v1`–`v2.2` tags of the development repository are not carried here.

## In-scope security classes

- Producer-trust bypass.
- Artifact-selection spoofing.
- Schema-validation bypass.
- Rights-coverage validation bypass.
- Rights-exclusion leakage.
- Workflow token or permission flaws.
- Supply-chain pin drift.

## Known boundaries of the frozen code

These were found during November 2026 reviews and remain **unfixed in code** because development is paused (documenting them here is disclosure, not remediation). None affects the 12 published records or the committed snapshot. Each item states how it was established (`Reproduced`, `Confirmed in schema`, `Confirmed in source`, or `Historical review note`).

- **Three declared fields need no provenance.** `declared.modalities_in`, `declared.tools` and `declared.structured_output` carry no `provenance_ref`, so no rights grant gates them, unlike the two declared token-limit fields. No published record has a `declared` block. (*Confirmed in schema*: `schemas/model_record.schema.json`.)
- **A legacy 1.1.0 snapshot does not protect `pending_evidence`.** Loading reads that collection, but the content digest and counts of a `1.1.0` snapshot cover only `HISTORICAL_SNAPSHOT_OBJECT_DIRS` and omit `pending_evidence`, so entries could be added to a `1.1.0` snapshot without failing load verification. The committed snapshot is `1.2.0`, where the digest covers `pending_evidence`. (*Confirmed in source*: `src/foundation.py`.)
- **The schema validator accepts a trailing newline.** Its regex patterns are matched with Python's `re`, where `$` also matches before a final `\n`, so an identifier such as a `model_key` followed by `\n` passes regex validation. (*Reproduced* against `LocalSchemaValidator`.)
- **Embedded query API and `ami-harness` argument edge cases.** Calling `FoundationQueryCore` methods directly in Python without a required argument raises a Python `TypeError` or returns a generic `UNSUPPORTED_FOUNDATION_OPERATION` on `dispatch` (`AMIF-004` in [docs/CURATION-2026-11.md](docs/CURATION-2026-11.md)). `dispatch` does not check every operation: `dispatch("pending_evidence.show")` without a `pending_id` raises an uncaught `TypeError` (*reproduced*), because that operation is missing from the list of operations with required arguments. The library entry `harness_cli.handle_request()` does not run the argument check that the command-line `main()` runs, so an embedding caller reaches the same exceptions (*read from source*). By contrast, `ami-harness` answers known operations with a structured `INVALID_ARGUMENTS` error. However, when `ami-harness` receives an *unknown* operation name, `_validate_operation_arguments` skips argument filtering and `FoundationSkill.handle` unpacks `**dict(arguments)` into `FoundationQueryCore.dispatch(self, operation, **kwargs)`, raising an unhandled `TypeError` if `arguments` contains a key named `"operation"` or `"self"`. (*Confirmed in source* in `src/harness_cli.py`, `src/foundation_skill.py`, `src/foundation.py`; *reproduced* in local check.)
- **Like-for-like observation comparison reads `Observation.source` in `SOURCE_DEFINED` scope.** In `SOURCE_DEFINED` temporal comparisons, `_temporal_comparison_reasons` compares the producer label `Observation.source` rather than resolving `Provenance.source_id` ([schemas/README.md](schemas/README.md)). (*Confirmed in source*: `src/foundation.py`.)
- **The V3 path and live collectors are not safe to re-enable as they stand.** Identifier discovery can report a drifted SDK source as healthy (`AMIO-004`), and the Aider adapter records an upstream blob SHA from its manifest without verifying it against the fetched content (`AMIO-007`). In addition, `src/auto_onboard/producer.py` builds `active_exact` from `state["identities"]` before filtering by `rights.eligible` (so an `ACTIVE` auto-created identity withheld by `evaluate_rights` still reaches `build_attachment_index`, though `project_v3` subsequently drops observations for non-included models and counts them under `excluded_observation_count` rather than `PendingEvidence`), and `src/public_reference_v3.py` includes all configured `policies` keys in `allowed_alias_sources` without filtering out `SUSPENDED` or `REVOKED` status (while `evaluate_rights` in `src/auto_onboard/rights.py` checks `REVOKED` explicitly and not `SUSPENDED`). (*Confirmed in source*.) Eight lower-severity (`P3`) design residuals from the September 2026 audit are also recorded as *historical review notes* in `docs/auto-onboard/AO11_INDEPENDENT_AUDIT.json`. No workflow in `.github/workflows/` is scheduled, and GitHub Actions is intended to remain disabled on the public repository; all of these issues must be fixed before V3 is published or any collector is run unattended again. Three further gaps were read from the source in a review of December 2026 and were not exercised: the Artificial Analysis client checks the final URL only after redirects have been followed, and its `x-api-key` header is sent to a redirect target (`src/ingest/artificial_analysis.py`); the exceptions workflow (`.github/workflows/public-reference-v3-exceptions.yml`) holds `issues: write` and runs after another workflow without consulting the producer-trust manifest, although it does require the same repository, the `main` branch and a `schedule` or `workflow_dispatch` event; and the V3 consumer's discovery script (`reference/v3/discover.js`) skips its repository check when a run carries no `head_repository`, and lists completed runs before filtering for successful ones, so many failed runs could crowd a valid one out of the window it examines (it still requires every pinned Git object of a selected run to match).

## Reporting

The primary channel is GitHub Private Vulnerability Reporting once the repository is public. Include a concise description, impact, reproduction conditions, and any relevant non-sensitive references.

If private vulnerability reporting is temporarily unavailable, open a non-sensitive issue requesting a private contact channel. Do not place vulnerability details in that issue.

Do not include personal email addresses, credentials, or third-party source payloads in public reports. There is no bounty claim. Disclosure and response are best-effort.
