# AMI Public Reference V3 consumer (historical design, unreleased)

`reference/v3/` is the historical consumer action designed in September 2026 for **Public Reference V3** (`reference_version` `3.0.0`), paired with the AUTO-ONBOARD-1 producer workflow `.github/workflows/public-reference-v3.yml`. Public Reference V2 and its consumer (`reference@v2.2` in the private development repository) were retired in November 2026 and are not carried here.

> **Archival status — never released, do not run in production.** Active AMI development paused on 31 October 2026. No `v3` tag was ever authorized or created (`TAG_CREATION_AUTHORIZED=NO`), no release is planned, the producer workflow is kept as unscheduled source only, and the V3 producer/discovery code has unfixed fail-open boundaries documented in [SECURITY.md](../../SECURITY.md#known-boundaries-of-the-frozen-code). The workflow snippet below records the intended interface as designed, not an active service or supported action.

```yaml
permissions:
  contents: read
  actions: read

steps:
  - uses: NovumOrbis/agent-model-intelligence/reference/v3@<audited-commit-sha>
    id: ami
    with:
      token: ${{ secrets.AMI_REFERENCE_TOKEN }}
```

## What V3 was designed to add

- **SDK model-identifier discovery only (not capability discovery).** Auto-onboarding parses ratified, commit/blob-pinned vendor SDK type enumerations (`openai/openai-python`, `anthropics/anthropic-sdk-python`) to extract **exact model identifier strings, vendor identity and vendor API surface identity only**. Under `never_extract`, it never discovers or infers capabilities, benchmark scores, context windows, pricing, release dates, lifecycle states, open-weight flags or routing suitability. Routine new identifiers were designed to enter runtime artifacts without a Git commit or trust rebind.
- **Zero-observation models.** A discovered model identifier could appear in the V3 reference once its identity, SDK provenance and source-policy rights passed re-verification, with zero benchmark observations attached; Aider results would attach only on exact byte-for-byte identifier match.
- **ModelRecord 1.3.0 scope.** Auto-onboarded records use the separate additive schema `schemas/model_record_v1_3.schema.json` (`1.3.0`): `family` and `open_weights` are `null` (not established), `availability` is `"unknown"`, and `record_state` is always `"DISCOVERED"`. Curated seed records keep `ModelRecord` `1.1.0`/`1.2.0` (`schemas/model_record.schema.json`), and Foundation snapshots under `data/foundation/` use canonical schema `1.2.0` ([`../../docs/VERSIONING.md`](../../docs/VERSIONING.md)).
- **Rights-safe accounting.** Auto-discovered identities whose rights are not established are withheld and counted in `rights.withheld_dynamic_identity_count`. They are meant never to be disclosed; a known gap in the frozen producer code on this path is listed in [SECURITY.md](../../SECURITY.md#known-boundaries-of-the-frozen-code). Seed exclusions stay explicit by historical key.
- **Runtime counts.** There are no pinned historical totals. The validator checks accounting identities only.

## Producer trust

> **Which repository the trust manifest names.** `reference/producer-trust-v3.json` and `action.yml` name `NovumOrbis/agent-model-intelligence` as the producer. That refers to the private development and candidate repository of 2026, where the V3 workflow was designed to run. This public archive is a separate copy made from a snapshot. It has never run the V3 workflow, GitHub Actions is disabled in it, and nothing in these files authorises it, or any repository that later carries the same name, as a V3 producer. The manifest is kept as a historical record of the design.

`reference/producer-trust-v3.json` pins these objects:
- the V3 workflow blob;
- the exact `scripts/`, `src/`, `schemas/`, `public/`, `fixtures/` and `policy/` trees;
- the `data/public-registry/` tree, which holds the seed registry, its provenance, the rights projection and the rights-ratification dossier;
- `pyproject.toml`.

Discovery scans every completed `main` run of the V3 workflow created within the last 91 days (aligned with the 90-day artifact retention), newest first, with a hard cap of 400. It selects the newest successful run whose event is `schedule` or `workflow_dispatch` and whose Git objects match the manifest exactly.

Dynamic model data (discovered identities, dynamic state, runtime provenance, observations) is treated as validated runtime evidence, not as trust policy, and by design it does not change a pinned object.

## Outputs

These outputs match V2:
- `reference-path`, `run-id`, `run-head-sha`, `artifact-id`;
- `producer-trust-id`, `producer-trust-profile`;
- `reference-version`, `candidate-content-digest`, `generated-at`;
- `rights-policy-id`, `rights-excluded-model-count`, `rights-excluded-observation-count`.

V3 adds:
- `rights-dynamic-included-model-count`;
- `rights-withheld-dynamic-identity-count`.
