# AMI — Original Vision (preserved)

> **Archival note (November 2026).** Historical record written at the 31 October 2026 pause and lightly edited for public archival context and attribution hygiene. It separates the owner's confirmed overall design intent from the August 2026 design-study proposals (`PROPOSED`), for which no implementation approval was found on record, and notes which cited records remain in the private archive rather than in this public repository ([`../CURATION-2026-11.md`](../CURATION-2026-11.md)).

This page preserves what AMI was meant to become. Later scope changes are history ([`HISTORY.md`](HISTORY.md)) and do not replace this text; deferral for lack of qualifying evidence is not rejection.

## The original question and capability-allocation motivation

"Which model or combination is appropriate for Agent work" ([`../e4d-evidence/E4D_V0_PRODUCT_GATE.md`](../e4d-evidence/E4D_V0_PRODUCT_GATE.md)). NovumOrbis started AMI to give agent orchestrators — **[Aegis](https://github.com/NovumOrbis/aegis) as primary intended consumer, within an orchestrator-neutral architecture** — a factual, evidence-grounded basis for **task–model fit**, **capability allocation** and **resource efficiency** that is explainable and reproducible.

Underlying design premise (confirmed by the project owner): as model capabilities improve, many tasks that previously required a flagship frontier model can be completed reliably by smaller, faster or lower-cost models, or by pairing strong planning and verification models with narrower worker models. Matching models, harnesses and serving routes to actual task needs was meant not only to lower direct API spend, but also to use compute more deliberately and make AI workflows more economically and environmentally sustainable.

Scientific boundaries kept explicit:
- Smaller models do **not** automatically use less end-to-end energy or compute when retries, longer trajectories or extra tool turns are included.
- Parallel orchestration, cross-model verification and fallback execution add compute costs of their own.
- AMI ran **no** controlled experiments on efficiency, energy use, carbon footprint or cost savings. These points record the original research motivation and hypothesis, not verified outcomes.

Relationship to Aegis, kept distinct:
- **Primary intended consumer:** Aegis.
- **Architectural independence:** orchestrator-neutral schemas, snapshots and query contracts, keeping model knowledge separate from any single orchestrator's routing policy so other systems could also consume it.
- **Actual integration:** not implemented in either repository.

## Four layers of the original goal, and how well each is sourced
| Layer | Goal | Label and source |
|---|---|---|
| 1 | Independent, orchestrator-neutral model-intelligence substrate keeping model identity, surface, route, harness and task distinct | `EARLIEST_GIT_IMPLEMENTATION_EVIDENCE`: first private-repo commit `967357e` README (2026-08-11) and [`../../schemas/`](../../schemas/) |
| 2 | Evaluate models or combinations against agent-task requirements (`require` vs `prefer` task–model fit; multi-dimensional ordinal tiers rather than a universal leaderboard rank) | Owner design intent; `PROPOSED` August 2026 design study; [`../e4d-evidence/E4D_V0_PRODUCT_GATE.md`](../e4d-evidence/E4D_V0_PRODUCT_GATE.md) |
| 3 | Explainable, reproducible, evidence-driven candidate system returning evaluated candidates, rejected candidates with reasons, evidence pointers, confidence and a digest-bound adoption tuple (keeping routing authority in the orchestrator) | Owner design intent; `PROPOSED` design study (documents 03, 05, 21, 26); `UNKNOWN`/`INSUFFICIENT_EVIDENCE` as first-class outcomes in `967357e` README |
| 4 | Consumption across Skill, CLI, harness protocol, public reference and API; community-facing model field experience; sharing and reuse of `AgentStack` configurations | Partly recorded in contemporary files: `967357e` README ("Agent Stack is a recommendation/configuration artifact"; "Community implementation is deferred to V0.5"), [`../../schemas/agent_stack.schema.json`](../../schemas/agent_stack.schema.json) and E4-D "Later ecosystem" milestone. The fuller public-experience and stack-sharing vision is `OWNER_RECALLED_INTENT` with no implementation approval, and was never built |

Distinction between overall intent and proposal approval: the owner's high-level intent above explains why AMI was conceived; it does **not** mean the specific eleven-document August 2026 design study below was ratified for implementation. The original Brief cited by that study was not located, Document 33's twelve human decision gates have no recorded answers, task–model fit remained unbuilt, and community / `AgentStack` sharing stayed schema-only or unbuilt.

## The early design study (2026-08, PROPOSED — private archive)
Eleven documents of an early design study survive in the private archive (the original Brief they cite was not located, and the raw study documents are not published in this repository). They are **PROPOSED**: Document 00 states `"POST-PHASE-0 RESEARCH ONLY. No implementation authorized. No Aegis repository modifications."` Document 33 lists twelve human decisions required before implementation and records no answers — **formal approval UNKNOWN**. Whether the later Foundation code was written directly from these pages was not established — **direct implementation lineage UNKNOWN**. Summaries only:

| Doc | Title | Design content (summary) |
|---|---|---|
| 00 | Executive Recommendation | a task–model-fit layer: registry, intelligence, assignment, adoption gate; explicitly not a global model ranking |
| 01 | Product Goal | task–model fit, anti-goals, mapping to Aegis principles P1–P6, primary consumers |
| 02 | Agent / Work-Package Taxonomy | eight role archetypes with modifiers; Aegis roles map onto them |
| 03 | Capability Model | ordinal tiers, no float scores; dimensions classified by how they can be measured; cut dimensions listed |
| 04 | Task Profile Design | conceptual schema separating hard `require` from soft `prefer` |
| 05 | Model Intelligence Output to the Plan Agent | an evaluated candidate set, never `selected_model = X`; per-dimension fit with basis (MEASURED/INFERRED), confidence and evidence pointers; tiers RECOMMENDED / SUITABLE / USABLE_WITH_CAUTION; rejected candidates first-class; fallbacks pre-satisfy hard constraints; a version tuple making the response byte-reproducible and replayable from the audit log |
| 10 | Registry Architecture | separate private-first repository, immutable snapshots, release-based distribution, no V1 dashboard |
| 20 | Model Assignment Architecture | staged pipeline S1–S6; semantic tiers as policy aliases; migration ladder (shadow → low-risk → full with floors) each rung gated by a human decision |
| 21 | Determinism and Explainability | determinism tuple and explanation record |
| 26 | Aegis Consumption Contract | Aegis vendors a digest-verified snapshot at adoption time (`aegis registry adopt`, recorded in the HMAC chain), reads locally at routing time, never follows `latest`, works offline |
| 33 | Human Decisions Required Before Implementation | twelve gates (ratify architecture, routing authority end-state, post-Phase-0 scheduling, public vs private registry, Artificial Analysis terms, budget policy, confidence policy, operator preferences, evaluation privacy, …) — none recorded as answered |

Later vocabulary that survives from this study in the repository: the 19 capability dimensions (recorded in the private `G3` evidence table and in `schemas/common.schema.json`), the `ROUTING_ACTIVE` activation state, `CapabilityEvidence` with `MEASURED`/`INFERRED`/`CLAIMED` basis, `MappingRule`, `BenchmarkSemantics`, and `AgentStack` — all present under [`../../schemas/`](../../schemas/) with zero real instances.

## What the project became, and why (pointer)
On 2026-08-11 (E4/E4-D) the only benchmark that had reached mapping readiness was judged advisory-only; AMI deferred the intelligence layer ([`../e4d-evidence/E4D_V0_PRODUCT_GATE.md`](../e4d-evidence/E4D_V0_PRODUCT_GATE.md)) and narrowed delivery to a *Foundation* of facts and provenance, freezing the intelligence layer as schema. A rights audit in 2026-09 narrowed public output to a conservative model-exclusion projection. The narrowing did not reject the design above; it recorded the absence of a qualifying evidence source. See [`HISTORY.md`](HISTORY.md) and [`STATUS-2026-10.md`](STATUS-2026-10.md).

Sources: in this repository — [`../e4d-evidence/E4D_V0_PRODUCT_GATE.md`](../e4d-evidence/E4D_V0_PRODUCT_GATE.md) and [`../../schemas/`](../../schemas/). In the private development archive (not published here, hence not independently verifiable from this repository) — `E4D_HUMAN_DECISIONS.md`, `E4_SOURCE_AND_VALIDITY_DECISION.md`, `G3_CAPABILITY_STATE_TABLE.md`, and early design study documents 00–05, 10, 20, 21, 26, 33; plus the project owner's confirmed design account (November 2026).
