# AUTO-01 bounded production snapshot automation

> **Archival note (November 2026).** Historical design and operator specification for `scripts/auto01_snapshot.py`, preserved as research source in a paused repository. Historical adapter or workflow acceptance is **not** current execution or publication authorization: live mode remains disabled, no workflow is scheduled, and "Future operator procedure" below records the pre-pause governance gates rather than planned future work ([`../../CONTRIBUTING.md`](../../CONTRIBUTING.md)).

AUTO-01 is a local, fail-closed orchestration package for the accepted Codex
Radar observation adapter and the V0 Foundation snapshot contract. It does not
activate model intelligence, routing, ranking, recommendation, or Aegis.

The runner is `scripts/auto01_snapshot.py`. It requires an explicit canonical
ModelRecord registry input. A registry may be a JSON object with
`model_records` and their explicit `provenance`, or a directory containing
`model_records/*.json` and `provenance/*.json`. The runner never creates a
ModelRecord from a source row.

## Modes

### Fixture

Fixture mode is the safe default and performs the complete local path:

```text
synthetic Codex Radar fixture
  -> accepted Codex Radar adapter
  -> Observation / PendingEvidence
  -> explicit ModelRecords and registry provenance
  -> shared canonical validation
  -> LocalSnapshotPublisher
  -> immutable Foundation snapshot
```

It performs no network access. A normal fixture run may publish only to the
operator-provided local `--output-root`. The fixture paths and deterministic
timestamp are in `config/auto01.production.json`.

Example:

```bash
.venv/bin/python -m scripts.auto01_snapshot \
  --mode fixture \
  --model-registry /path/to/explicit-registry.json \
  --output-root /tmp/auto01-snapshot
```

### Replay

Replay is manual-only. It fetches the qualified Codex Radar API with normal
certificate validation, normalizes and validates the result, and then stages
it in a disposable local directory for final Foundation verification. Replay
does not publish a snapshot, write a repository state directory, commit, push,
or retain raw response bodies.

The current replay environment is `ENVIRONMENT_BLOCKED` because the observed
CA-chain failure is `SSL: CERTIFICATE_VERIFY_FAILED — unable to get local
issuer certificate`. The runner treats this as a normal failed source result.

### Live

Live mode is disabled in the checked-in production configuration. It is
rejected before any source fetch unless all of the following are true:

```text
live.enabled = true
LIVE_REPLAY = PASS
LIVE_REPLAY_SHA = exact running Git HEAD SHA
```

The current configuration intentionally does not contain a PASS authorization.
Historical adapter acceptance is not live authorization. A future technical
PASS would still require a separate rights/publication decision.

## Identity and registry policy

`config/auto01/codex_radar_identity.json` contains only human-reviewable exact
source-ID mappings. The runner rejects duplicate, ambiguous, heuristic, or
missing targets. It does not match display names, provider prefixes, family
names, routes, or guessed versions. An unresolved current source identity stays
as `PendingEvidence`; it does not create an alias or guessed ModelRecord.

The shared PendingEvidence canonicalizer provides deterministic exact duplicate
deduplication and rejects same-ID/different-content collisions.

## Failure and publication behavior

DNS, timeout, TLS trust failure, HTTP failure, authentication requirements,
wrong content type, HTML, malformed JSON, schema drift, and unknown result
states fail closed. A failed source is never converted into an empty snapshot,
and the previous `channels/latest.json` remains unchanged.

A successful source with zero scored rows is different: it is a valid successful
empty source result and can produce a valid snapshot containing zero source
observations and zero PendingEvidence.

`LocalSnapshotPublisher` remains the only final publication implementation. It
provides immutable versioned snapshots, atomic latest-pointer updates, root and
symlink containment, manifest consistency, digest verification, and `NO_CHANGE`.
An identical canonical state therefore causes no snapshot, latest-pointer, or
Git churn.

`--dry-run` performs normalization, shared validation, candidate construction,
and complete publication verification only in disposable local staging. It does
not mutate the requested output root, remote state, or Git.

## Workflow and permissions

`.github/workflows/auto-01-snapshot.yml` is manual-only and accepts only fixture
or replay mode. It has workflow-level `permissions: {}`, job-level
`contents: read`, native serialization, and no scheduled trigger. It has no
push, commit, raw-payload, or live-publication step. A future publication job
must be added only after explicit rights and protected authorization decisions.

No TLS-verification bypass is present or permitted. In particular, do not add
`verify=False`, `--insecure`, `curl -k`, or an unknown-CA retry to make replay
pass.

## Future operator procedure

1. Obtain an independently reviewed live replay result and record the exact
   running code SHA. Do not treat a historical adapter result as that review.
2. Repair or explicitly provision the trusted CA chain; never bypass TLS.
3. Re-review identity mappings and supply canonical ModelRecords plus their
   provenance as an explicit registry input.
4. Re-run replay validation and inspect source drift, PendingEvidence, and the
   immutable candidate digest.
5. Resolve rights/publication authorization separately from technical replay
   success.
6. Only after protected approval should a future publication workflow be
   designed. The current workflow remains fixture/replay validation-only.

Current intelligence boundary remains:

```text
BenchmarkSemantics = 0
MappingRules = 0
CapabilityEvidence = 0
ROUTING_ACTIVE = 0
Task-Fit = BLOCKED
```
