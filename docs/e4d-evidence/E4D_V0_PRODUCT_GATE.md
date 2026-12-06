# E4-D — V0 Evidence Descope and Product Gate

> **Archival note (November 2026).** This file is a preserved historical decision record written on 11 August 2026 in the private development repository. The two-milestone split below ("Foundation release", "Intelligence milestone", "Later ecosystem") records why AMI narrowed to a factual Foundation at that point; it is **not** an active or future roadmap. Foundation (`D1`) was implemented in August 2026, whereas the Intelligence and Later ecosystem milestones — including capability mappings, task-fit queries, community surfaces, hosted APIs and [Aegis](https://github.com/NovumOrbis/aegis) integration — were never reached before development paused on 31 October 2026. Several earlier review reports named under "Current-authority note" (`S1/S2`, `C1`, and the `F1`–`E4` evidence directories) remain in the private archive and were omitted during public curation ([`../CURATION-2026-11.md`](../CURATION-2026-11.md)).

**Review date:** 2026-08-11

**Scope:** read-only product and roadmap decision after E4 made MR-C01 advisory-only.

## Decision

Adopt a two-milestone roadmap:

1. **Foundation release:** a private, auditable model-intelligence evidence surface that
   answers factual and provenance questions and refuses unsupported capability claims.
2. **Intelligence milestone:** a separate gate requiring at least one ratified capability
   evidence chain before any task-fit recommendation exists.

The Foundation is useful now, but it is **not** the original Product Intelligence V0. Calling
it the original V0 would hide that there are currently zero ratified mappings, zero usable
CapabilityEvidence records, and zero operational routing-active dimensions.

The recommended next sequence is **D1 — FOUNDATION IMPLEMENTATION**. D1 is a future
implementation authorization only; E4-D does not execute it.

## Why this is the smallest honest product

The current repository already proves a differentiated evidence substrate:

- canonical cross-source `model_key` identity;
- fail-closed unresolved identities and zero display-name joins;
- aggregator surface versus underlying route separation;
- surface-scoped availability, lifecycle, pricing, and context;
- typed raw Observations with explicit unknown invocation/harness context;
- provenance and rights references;
- conflict objects and unresolved quarantine;
- deterministic content digests, atomic promotion, and `NO_CHANGE` behavior;
- explicit `UNKNOWN` and `INSUFFICIENT_EVIDENCE` outcomes.

That is more than an OpenRouter list wrapper, but it is not yet evidence-backed model selection.
The Foundation should expose the trust boundary itself as product value.

## Option assessment

| Option | Product-thesis integrity | Delay/risk | Assessment |
|---|---|---|---|
| **A — Foundation-first** | Preserves the evidence-backed thesis by refusing unsupported recommendations | Lowers immediate feature ambition; requires honest naming | Viable and valuable as a private Foundation release |
| **B — Wait for evidence** | Maximally preserves the original task-fit thesis | Creates a research loop, strands usable infrastructure, and postpones any user surface | Too restrictive as the sole roadmap |
| **C — Two-stage V0** | Separates factual intelligence from ratified capability intelligence | Requires two explicit gates and careful naming | **Recommended**; clearest and most honest model |

## Milestone split

| Milestone | What it can claim | Minimum gate |
|---|---|---|
| **Foundation release** | “What is known about these model surfaces and observations in this pinned snapshot, from which sources, with which conflicts and unknowns?” | Contract validation, deterministic snapshots, provenance, factual CLI/Skill behavior, safe refusal |
| **Intelligence milestone** | “For this declared task dimension, these models have comparable evidence under this ratified semantic rule.” | One BenchmarkSemantics/evidence source, one MappingRule, valid CapabilityEvidence, deterministic task-fit query, correct insufficient-evidence behavior |
| **Later ecosystem** | Community, hosted/public surfaces, broader mappings, more stacks, Aegis integration | Separate authorization, rights, and product gates |

## Frozen boundaries

- Foundation must not recommend a model or assign a capability tier.
- Foundation must not create or execute MappingRules or CapabilityEvidence.
- Foundation must not change `ROUTING_ACTIVE`; it remains `0`.
- MR-C01 remains advisory-only and MR-C02 remains deferred.
- No new benchmark source, direct AA integration, community source, website, hosted API,
  or Aegis integration is part of this gate.
- Schema remains `1.1.0`.

## Current-authority note

No separate H0/P1 scope or acceptance file was present under the repository at review time.
The current local authority is the root README, `schemas/`, fixtures, tests, S1/S2 and C1
reports, and the preserved F1 through E4 evidence packages. The root README explicitly says
that CLI, Skill, recommendation engine, public repository, hosted API, community, and Aegis
integration do not yet exist.

## Product thesis check

The original thesis asks which model or combination is appropriate for Agent work. Foundation
does not answer that question yet; it **prepares and protects the answer** by making factual
source identity, provenance, conflicts, and missing evidence inspectable. It materially advances
the thesis without pretending that preparation is a capability recommendation.

## Recommended state

`FOUNDATION MILESTONE RECOMMENDED: YES`

`FOUNDATION IS PRODUCT INTELLIGENCE V0: NO`

`SEPARATE INTELLIGENCE MILESTONE REQUIRED: YES`
