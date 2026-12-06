# Architecture

AMI was designed in two layers — a factual **Foundation** and a task-fit **Intelligence** layer ([`preserve/VISION.md`](preserve/VISION.md), [`e4d-evidence/E4D_V0_PRODUCT_GATE.md`](e4d-evidence/E4D_V0_PRODUCT_GATE.md)) — within an orchestrator-neutral boundary intended primarily for [Aegis](https://github.com/NovumOrbis/aegis) without depending on it. Only the **Foundation** layer was built.

Since November 2026 there is one supported data path in this repository: reviewed inputs are built into an immutable, digest-verified Foundation snapshot, and offline tools read that snapshot locally. The unscheduled Public Reference V3 identifier producer is kept alongside it as research source.

```text
approved source adapters (Aider Polyglot pinned commit; others fixture-only or withheld)
        |
canonical factual evidence (ModelRecord, SurfaceEntry, Observation, Provenance,
        |                   Conflict, PendingEvidence, UnresolvedIdentity)
        +--> public-rights projection (explicit grants; unknown or unlisted provenance -> DENY)
                 |
                 +--> scripts/build_public_snapshot.py
                 |        |
                 |        +--> data/foundation (dated Foundation snapshot)
                 |                 |
                 |                 +--> ami-foundation / ami-harness / FoundationSkill (offline fact queries)
                 |                 |
                 |                 + . . [unbuilt Intelligence layer: BenchmarkSemantics, MappingRule,
                 |                        CapabilityEvidence -> evaluated candidate set; AgentStack]
                 |                 + . . [unbuilt orchestrator adoption: e.g. Aegis explicit snapshot adopt;
                 |                        routing and approval authority remain with the orchestrator]
                 |
                 +--> Public Reference V3 producer (AUTO-ONBOARD SDK identifier strings only;
                      unscheduled source; consumer never released)
```

Public Reference V2 and its consumer `reference@v2.2` were retired in November 2026 ([curation record](CURATION-2026-11.md)).

## Foundation vs Intelligence

- **Implemented (Foundation):** JSON Schemas and validators for factual records; deterministic snapshots bound by content and snapshot digests; source traceability via `Provenance.source_id`; conservative public-rights projection; and offline factual queries (`ami-foundation`, `ami-harness`, `FoundationSkill`) that explicitly refuse `best`, `rank`, `recommend`, `task-fit` and `route`.
- **Schema-only / not implemented (Intelligence and ecosystem):** `BenchmarkSemantics`, `MappingRule`, `CapabilityEvidence` and `AgentStack` exist as schemas with zero ratified instances (`ROUTING_ACTIVE = 0`). No code maps benchmark scores to capability tiers, evaluates task profiles (`require` vs `prefer`), computes confidence, connects to Aegis, or serves community experience.

## Boundaries

- `ami-foundation`, `ami-harness` and `FoundationSkill` read a validated, explicitly selected Foundation snapshot. They never acquire sources at runtime or follow mutable remote state.
- The snapshot builder reads one saved source run and fails closed if any provenance record fails the public rights policy.
- Runtime source-acquisition material is not public output. Only `data/` is published model data.
- `Provenance.source_id` records the acquisition source of an object, whereas `Observation.source` is a producer-path label; snapshot validation checks provenance links rather than equating the two, while `SOURCE_DEFINED` temporal comparison reads `Observation.source` ([`../schemas/README.md`](../schemas/README.md)).

## Fail-closed invariants and project policy choices

These are the rules the design aims at. What was verified is narrower: the committed Foundation snapshot and the public snapshot builder were checked offline, including refusal of unlisted or ungranted material. The V3 producer, its consumer and the live collectors are frozen code with known gaps, listed in [`../SECURITY.md`](../SECURITY.md#known-boundaries-of-the-frozen-code); the statements below are design intent for that code, not a verified guarantee.

- Unknown or unlisted provenance results in `DENY`.
- **Conservative model-level exclusion (project policy):** if any required right on a model record is not ratified or re-verified for public redistribution, AMI withholds the entire model record rather than publishing a partial entry. That rule is a conservative engineering choice made for this repository, not a statement of general legal requirement.
- The public-rights projection may narrow canonical evidence but cannot turn an unreviewed source into public output.
- Structural and digest validation prove schema conformance and byte integrity since build time; they do not verify that upstream statements are factually true or current ([`../data/README.md`](../data/README.md)).
- A snapshot is promoted only through `channels/latest.json`. A legacy `CURRENT.json` is read only when no canonical pointer exists.
