# Versioning

AMI uses separate version namespaces for its canonical Foundation schemas, dynamic V3 onboarding schemas, public reference artifact contract, local harness protocol and Python package metadata. (`schemas/README.md` covers the original V0 canonical schema set and is left untouched because `schemas/` is tree-pinned in `reference/producer-trust-v3.json`.)

| Surface | Version | Scope and status in this repository |
| --- | --- | --- |
| Canonical Foundation schema | `1.2.0` | Current version in `schemas/common.schema.json` (`$defs/schemaVersion`) used by the committed Foundation snapshot (`manifest.json`, `channels/latest.json`), `Observation`, `Provenance`, `PendingEvidence` (`const "1.2.0"`), `Conflict`, `UnresolvedIdentity`, `WeightRecord`, and the uninstantiated capability/stack schemas |
| Legacy-readable canonical schema | `1.1.0` | Accepted alongside `1.2.0` by `common.schema.json` for additive compatibility; used by the 12 curated `ModelRecord` and `SurfaceEntry` files in `data/public-registry/` |
| Dynamic V3 `ModelRecord` schema | `1.3.0` | Separate additive schema (`schemas/model_record_v1_3.schema.json`) used **only** by the Public Reference V3 producer (`src/auto_onboard/materialize.py`) for SDK-discovered model identifiers (`family` and `open_weights` `null`, `availability: "unknown"`, `record_state: "DISCOVERED"`). Never used in `data/foundation/` |
| V3 policy, state and trust schemas | `1.0.0` | Version of `source_policy.schema.json`, `auto_onboard_policy.schema.json`, `dynamic_state.schema.json`, `onboarding_evidence.schema.json`, `onboarding_exceptions.schema.json`, `public-rights-projection.json` and `reference/producer-trust-v3.json` |
| Snapshot integrity | `snapshot-v2-*` (`snapshot_integrity_version: "1"`) | Immutable snapshot directory identifier binding `content_digest` and `snapshot_digest`, re-verified on every load (`PendingEvidence` is covered by the digest in `1.2.0` snapshots, not in legacy `1.1.0` snapshots) |
| Public Reference V3 contract | `reference_version 3.0.0` | Artifact schema (`schemas/models_reference_v3.schema.json`) of the historical V3 producer; workflow is unscheduled here and the `reference/v3` consumer was never released |
| Harness protocol | `protocol_version 0.1.0` | `ami-harness` JSON request and response envelope (`schemas/harness_request_v0.schema.json`, `harness_response_v0.schema.json`) |
| Package metadata | `0.1.0` | Python package version in `pyproject.toml` (internal stage number, not a published PyPI release) |

## Retired

Public Reference V2 (`reference_version 2.0.0`), the V1 export, and the consumer action tags `v1` (2026-09-06) and `v2`, `v2.1`, `v2.2` (2026-09-08) belonged to the private development repository. They were retired before publication and are not carried in this archive. See [`CURATION-2026-11.md`](CURATION-2026-11.md).
