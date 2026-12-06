# Agent Model Intelligence (AMI)

**A research project on task–model fit for AI agents, by NovumOrbis**

AMI started in August 2026 from one question: which model, or combination of models, suits a given piece of agent work? Conceived primarily for [Aegis](#ami-and-aegis) within an orchestrator-neutral architecture, it set out to give agent orchestrators an evidence-grounded, explainable and reproducible basis for capability allocation across models and harnesses.

The answer it proposed has five parts. Keep the facts about a model apart from the route it is reached through, the harness it runs in and the task it is asked to do. Attach every benchmark observation to the conditions it was measured under. Record where each fact came from. Treat "unknown" as a result. And return a set of evaluated candidates for a task instead of a winner, leaving the decision to the orchestrator's own policy.

Two things are described here, and they should not be confused:

- **The vision**: an orchestrator-neutral model-intelligence layer for task–model fit and capability allocation — evaluating candidate models against task requirements from traceable evidence, alongside later ideas for community field experience and reusable Agent Stacks.
- **The artifact**: the factual half of that. A data model, a validated snapshot format, source adapters, rights-gated publication and a small, dated public dataset (12 models). **The intelligence layer was not built.** No code in this repository scores, ranks or recommends a model, and AMI itself never prompted or evaluated one.

What the artifact contributes, each as code that can be run and read:

- **A data model that keeps model, surface, harness and task apart**, as JSON Schemas with a matching validator.
- **Evidence with its limits attached.** Every published surface identifier and observation points to a provenance record that traces where it was read from (without proving the upstream statement true). Unknown values, conflicts between sources, unreviewed evidence and unresolved identities are record types of their own, not silent gaps.
- **A refusal where the evidence was too thin.** When the project found that no benchmark source qualified for mapping scores to capabilities, it stopped there ([product gate](docs/e4d-evidence/E4D_V0_PRODUCT_GATE.md)). The query tool registers `best`, `rank`, `recommend`, `task-fit` and `route` only to refuse them, and says in its own output what the data is insufficient for.
- **Publication gated by rights, in a reproducible snapshot.** A fact is published only with an explicit, reviewed rights basis for its field class, and the build stops otherwise. The committed snapshot is identified by digest and can be rebuilt byte for byte from its pinned input.

> **Status.** Development paused on 31 October 2026. Much of the engineering was carried out with AI coding agents. AMI is research code and reference data, not a product, and it is not a ranking, recommendation or routing service. The published data is 12 models of the 2024 to mid-2025 generation with one identifier each and 13 third-party benchmark rows; context size, price and serving route are empty for every model. Issues and reports are handled on a best-effort basis, with no commitment to respond. See [Limits](#limits) before relying on anything in it.

**Contents**

- *The ideas:* [Why model intelligence](#why-model-intelligence) · [Design principles and original vision](#design-principles-and-original-vision) · [Conceptual picture](#conceptual-picture) · [AMI and Aegis](#ami-and-aegis)
- *What was built:* [What exists](#what-exists) · [How the project narrowed](#how-the-project-narrowed) · [Experiments and evidence](#experiments-and-evidence)
- *The record:* [Why development paused](#why-development-paused) · [Why publish the unfinished record](#why-publish-the-unfinished-record)
- *Reference:* [Inspecting and reusing](#inspecting-and-reusing) · [Limits](#limits) · [What is published here](#what-is-published-here) · [Publication status](#publication-status) · [License](#license)

## Why model intelligence

### Capability growth and capability allocation

As frontier and open-weight models improve, a growing share of routine agent work no longer requires the largest or most expensive model available. Tasks that once demanded a flagship model can increasingly be handled reliably by smaller, faster or lower-cost models, or by pairing a strong planning and review model with narrower worker models. AMI was conceived by NovumOrbis to provide the knowledge substrate for **task–model fit** and **capability allocation**: giving an orchestrator structured evidence so that it can match models, harnesses or model combinations to what each task actually requires, improving **resource efficiency** and making AI use more economically and environmentally sustainable alongside lower spend.

That motivation carries strict scientific limits, and AMI proved none of them empirically:

- A smaller model does **not** automatically consume less end-to-end energy or compute: longer reasoning traces, tool loops, retries or lower first-pass success can offset per-token savings.
- Parallel execution, multi-agent coordination, independent verification and fallback retries each carry their own compute and token overhead.
- AMI conducted **no** controlled experiments comparing task quality, latency, token spend, energy consumption or carbon emissions across model-allocation policies. Capability allocation and resource efficiency are the project's original design motivation and research hypothesis, not demonstrated results.

### Poor information at the point of choice

Whoever assigns work to models decides with poor information. Model names are unstable: an alias moves from one dated version to the next, a preview name disappears, and the same weights are served under different names by different providers. Context limits, prices and features belong to the place a model is served from and differ between places. Published benchmark numbers describe a model inside a particular harness, on a particular benchmark version, with particular settings. Vendor claims are mixed in with measurements. All of it changes from month to month.

An orchestrator that hard-codes a table of which model is good at what is therefore acting on a mixture of facts, inferences and claims that it cannot tell apart, and the table goes stale without notice. AMI was an attempt to give that table a structure: what is known, how it is known, how old it is, and what is not known.

## Design principles and original vision

### 1. Ask about fit, not about rank

A single leaderboard reduces a model to one position. AMI does not dispute the value of leaderboards or independent third-party evaluations — AMI ran no benchmarks of its own and relied on external measurements. Its point is that an orchestrator asks a different question: **task–model fit** for this task, under these hard requirements (`require`: enough context, tool use, a price ceiling, availability and data terms on this route) and these soft preferences (`prefer`: latency, cost, reasoning headroom). A model that leads an aggregate benchmark can be the wrong choice for a bounded edit or for reviewing a very long document, and two scores are comparable only when the benchmark version, the harness and the invocation settings match. The design therefore rejected a universal floating-point total and described capabilities as ordinal tiers across separate dimensions.

### 2. Keep model, surface, route, harness and task apart

| Thing | What it is | Why it is kept apart |
|---|---|---|
| Model identity | What a vendor calls a model, with its aliases, dated snapshots and (where applicable) underlying weights | The same alias can point to different weights over time, and one weight release can appear under several names |
| Surface and route | Where and how the model is reached: a first-party API, a cloud platform, an aggregator or a local runtime, plus the underlying serving provider (`serving_route`) | Context limit, price, supported parameters, latency and data terms belong to the surface and route, not to the model in the abstract |
| Harness | The agent program around the model, with its loop, edit format, tools and reasoning settings | A benchmark result or a tool behaviour is a property of model and harness together |
| Task | The work to be done, separating hard requirements from soft preferences | Fit is a relation between a task and a model in a harness on a route |

### 3. Put provenance before claims — and keep provenance distinct from truth

Every published surface identifier, price, lifecycle event, declared token limit and benchmark observation carries a `provenance_ref` naming the source, its rights status and when it was retrieved (four editorial model labels and three optional `declared` flags do not; see [Limits](#limits)). A provenance record establishes **source traceability**, not **factual truth**: validation checks structure and cross-references, not whether an upstream page or curated entry was accurate. "Unknown" and "insufficient evidence" are first-class answers, sources that disagree are kept as explicit `Conflict` objects rather than averaged, unreviewed rows wait as `PendingEvidence`, and unmapped source strings stay `UnresolvedIdentity`. In the intended capability layer each statement was to record whether its basis was `MEASURED`, `INFERRED` or `CLAIMED`.

### 4. Return evaluated candidates, not a winner

An eleven-document design study written in August 2026 ([VISION.md](docs/preserve/VISION.md)) proposed what the intelligence layer would return. Given a task profile that separates hard `require` constraints from soft `prefer` objectives, it would return an evaluated candidate set rather than `selected_model = X`: for each candidate, per-dimension fit with its basis, confidence and pointers to the underlying evidence; an ordinal suitability tier (`RECOMMENDED`, `SUITABLE`, `USABLE_WITH_CAUTION`); the **rejected candidates with explicit rejection reasons**; fallbacks that already satisfy the hard constraints; and a determinism tuple making the response reproducible from an audit log. That study expressed the owner's architectural direction, remained `PROPOSED` with twelve unanswered governance gates. No implementation approval was recorded, and the proposed intelligence layer was not built.

### 5. Separate model knowledge from routing authority, with explicit snapshot adoption

AMI describes and does not decide. Which model runs a task is a policy decision with consequences for cost, risk and data handling, so execution authority stays with the orchestrator and the human who approves its plan. An orchestrator was meant to vendor or bind an immutable, digest-verified AMI snapshot through an explicit adoption step — never silently tracking `latest` — so that a stale or mistaken upstream update could not alter routing behaviour on its own.

### 6. Intended consumption surfaces, community experience and Agent Stacks

From the outset AMI was meant to be consumed as an offline **CLI** (`ami-foundation`), a machine-facing **harness protocol** (`ami-harness`), a thin agent **Skill** (`skills/agent-model-intelligence/`), a rights-gated **Public Reference**, and — in later unbuilt stages — a hosted API, community-contributed field experience on how models behave in real harnesses, and shareable **Agent Stack** configurations (`schemas/agent_stack.schema.json`, explicitly marked configuration rather than evidence). Contemporary August 2026 records preserve the `AgentStack` schema and a note deferring community features to a later milestone; the fuller vision of community model-experience sharing and reusable multi-agent stacks comes from the owner's account of the original intent ([VISION.md](docs/preserve/VISION.md)). No approval of it was recorded, and it was not implemented or released.

## Conceptual picture

The intended design. Starred parts were designed and not built.

```text
 UPSTREAM SOURCES        vendor documentation . SDK model lists . published benchmark results
        |
        v
 SOURCE ADAPTERS         rights and provenance are checked on the way in
        |
        v
 CANONICAL EVIDENCE      model records . surfaces and routes . observations . provenance .
        |                conflicts . pending evidence . unresolved identities
        v
 FOUNDATION SNAPSHOT     validated, cross-referenced, pinned by digest
        |
        +------------>   FACT QUERIES           list, show, compare like with like, explain
        |
        +------------>   PUBLIC REFERENCE       the rights-gated subset, for outside consumers
        |
        v
 INTELLIGENCE LAYER (*)  benchmark semantics . mapping rules . capability evidence
        |                task profile -> evaluated candidate set, with evidence and confidence
        v
 ORCHESTRATOR POLICY     decides. AMI never selects a model
```

## AMI and Aegis

Aegis is a sibling research project by NovumOrbis on human-directed collaboration between specialised AI agents. Three aspects of their relationship are distinct:

- **Primary intended consumer:** AMI was conceived primarily to serve Aegis, supplying the model facts and task-suitability evidence that Aegis's policy gate would draw on when assigning roles and tasks across models and harnesses.
- **Architectural independence:** AMI was built with an orchestrator-neutral data model and query surface so that model knowledge stays separate from any one orchestrator's scheduling or governance policy, and could in principle serve other consumers.
- **Actual integration:** not implemented. Aegis contains an interface for a source of model information (`ModelIntelligenceSource`), with a comment naming a future AMI source, and a single implementation backed by a static table of four models. AMI contains no code that faces Aegis, and neither repository depends on the other.

Intended contract, had the two met: Aegis would explicitly adopt a digest-verified AMI snapshot, record that adoption in its HMAC-chained audit log, read the snapshot locally at decision time, and keep every decision about policy, model assignment and execution for itself. A new AMI snapshot would never change Aegis's behaviour automatically.

[Aegis](https://github.com/NovumOrbis/aegis)

## What exists

| Area | Intended | In this repository |
|---|---|---|
| Data model | Records for models, surfaces, observations, provenance, conflicts, pending evidence and unresolved identities, and for capability evidence, mapping rules, benchmark semantics and agent stacks | **Implemented for the factual records**, as JSON Schemas with matching Python (`1.2.0` canonical, `1.1.0` legacy-readable, `1.3.0` dynamic `ModelRecord` for V3). The capability-side and `AgentStack` schemas exist with zero real instances |
| Snapshot | A validated, cross-referenced set of records pinned by digest, read offline | **Implemented.** One dated snapshot is committed under [`data/`](data/README.md): 12 models, 13 observations, 25 provenance records (12 surface, 13 observation), built on 15 November 2026. Its three files (`manifest.json`, `data.json` and the channel pointer) are reproducible byte for byte only when given the same pinned Aider upstream file and timestamp ([data/README.md](data/README.md#rebuilding-and-reproducibility-limits)) |
| Registry data | Current facts for the models an orchestrator may choose from | The published registry has 12 models of the 2024 to mid-2025 generation. For each it gives one surface identifier with provenance and a reviewed rights grant; context, price, lifecycle and route are empty. The private working registry of 78 records curated in August and September 2026 is left out because most of its provenance was never committed and parts are not cleared for redistribution ([data/README.md](data/README.md)) |
| Observations | Benchmark results that keep their harness, version and invocation settings so like can be compared with like | The record type and a like-for-like comparability check are implemented. The snapshot holds 13 Aider Polyglot `pass_rate_2` results for the 12 models. However, the published rows leave `benchmark.version` `"unknown"` and `harness_id` / `harness_version` `null` (omitting Aider's `versions` and `edit_format`), so `models compare` reports every published pair as `NOT_COMPARABLE` |
| Source adapters | Ingestion from several public sources | Adapters for OpenRouter, Aider Polyglot, Artificial Analysis, SWE-bench and Codex Radar, and AST discovery of model identifier strings from the OpenAI and Anthropic Python SDKs. Only Aider Polyglot pass rates and the two SDK identifier lists were ever fetched by scheduled jobs in the private repository; the rest are fixture-only or withheld for rights reasons |
| Fact queries | Offline answers about identity, surfaces, observations and provenance | **Implemented**: the `ami-foundation` command-line tool, the `ami-harness` JSON protocol (version `0.1.0`) and the thin `FoundationSkill` wrapper over a locally held snapshot |
| Intelligence layer | Task–model fit: evaluated candidates, rejection reasons, evidence pointers and confidence | **Not implemented.** The command-line tool registers `best`, `rank`, `recommend`, `task-fit`, `route` and similar commands only to refuse them, and `explain` reports that the evidence is insufficient for task fit, recommendation or ranking |
| Public reference | A subset that may be redistributed, for outside consumers | **Implemented** as a rights-gated projection. Public Reference V2 (21 models, 22 Aider observations) was retired in November 2026; its consumer `reference@v2.2` is not carried here. Public Reference V3 adds automatically discovered SDK **model identifiers only** (with zero capability, context, pricing or lifecycle facts); its producer is kept as unscheduled source and its consumer was never released |
| ReviewBench | Use of a third-party benchmark of AI code reviewers as an observation source | An offline adapter that ingests and recomputes local result files. No real result was scored, and redistribution is not permitted by the project's rights review |
| Use by an orchestrator, community & stacks | Aegis snapshot adoption; hosted API; community field experience; reusable Agent Stacks | **Not implemented.** No orchestrator adapter, hosted service, community store or real `AgentStack` artifact exists |

Across the original vision, the factual foundation — model identity, surfaces, raw observations, provenance and rights-gated snapshots — was implemented in part (retrospectively estimated at roughly 30% in a November 2026 internal review, an informal qualitative figure rather than a measured metric). Capability semantics, task profiles, confidence-graded candidate evaluation, orchestrator adoption and community/stack sharing — the intelligence layer that gives the project its name — were not built.

## How the project narrowed

In August 2026 the project wrote its design study, a first set of schemas, a migration of two hand-built model snapshots, reviews of identity and mapping, and a first live capture of public sources. Then came the decision that shaped everything after it. The only benchmark that had reached readiness for mapping was judged usable as advice and no more ([product gate](docs/e4d-evidence/E4D_V0_PRODUCT_GATE.md)). The project declined to build capability statements on it, deferred the intelligence layer, and narrowed its delivery to a foundation that answers questions of fact and provenance and refuses unsupported capability claims. The rule it kept was that no capability claim is made without a qualifying source of evidence.

A rights audit in September narrowed the public output again, to a conservative projection that withholds an entire model record whenever a required source right is unverified or blocked. The same month added automatic discovery of model identifier strings from vendor SDKs, with a publication path designed to fail closed (its known gaps are listed in [SECURITY.md](SECURITY.md)). October added the offline ReviewBench adapter. Development paused on 31 October 2026. [docs/preserve/HISTORY.md](docs/preserve/HISTORY.md) has the timeline and [docs/preserve/VISION.md](docs/preserve/VISION.md) the original design in summary.

## Experiments and evidence

What was run:

| What | When | Result | What it shows |
|---|---|---|---|
| Live capture of public sources | 11 August 2026 | One request each to OpenRouter's model and benchmark listings returned 401 and 1,369 records. Hashes were recorded, the payloads were not kept | That the adapters met real upstream data once |
| Scheduled producers (private development repository) | Daily from September to October 2026 | Runs fetched Aider Polyglot results and the two SDK identifier lists and built the public reference artifacts | That the collection pipeline ran unattended. Workflow green status says nothing about whether any stored model fact is true or current |
| Public snapshot | 15 November 2026 | One read of Aider's leaderboard file at a pinned commit; 13 of its rows match the 12 published models | That the committed snapshot was built from a pinned upstream file by the code in this repository |
| Determinism drill and fresh-context audit of identifier discovery | September 2026 | The audit failed its first round and passed the second with eight residual notes | That the SDK identifier-discovery path was reviewed in a separate agent context |
| Offline test suite | Re-run 21 November 2026 (macOS) and 30 November 2026 (Windows) | 627 tests: all 627 passing on macOS (Python 3.12, PyYAML, Node.js on `PATH`). On unprivileged Windows (Python 3.14, PyYAML 6.0.3, Node.js 24), 614 pass with 0 assertion failures and 13 raise `ERROR` (12 unprivileged `os.symlink` cases and 1 POSIX `os.mkfifo` case; [curation note](docs/CURATION-2026-11.md)) | Internal consistency of schemas, adapters, digests and rights gating against fixtures — not real-world model accuracy |

What was not:

- **AMI never prompted, ran or scored a model.** Its benchmark data is other parties' published results.
- ReviewBench reached ingestion and recomputation logic only. No real result was scored.
- No stored fact was compared with a provider's own API, and freshness is not evaluated.
- The V2 consumer was not executed before V2 was retired. From source inspection, Git tree hashes and historical Actions run records, it had failed closed since 17 October 2026 once the 20-run discovery window held no pre-V3 commit; that conclusion is derived rather than reproduced by running the consumer.

## Why development paused

NovumOrbis paused active development on 31 October 2026 for three main reasons:

1. **Its primary intended use case was no longer advancing.** AMI was built first to supply model intelligence to [Aegis](https://github.com/NovumOrbis/aegis). As active work on Aegis wound down, the main concrete orchestrator use case for AMI stopped advancing as well.
2. **Mature external alternatives covered much of the practical need.** Across the wider ecosystem, dedicated model catalogues, independent multi-dimensional evaluation platforms, human-preference arenas, longitudinal capability trackers and multi-provider routing gateways matured rapidly (among them Artificial Analysis, Arena / LMArena, Epoch AI, OpenRouter and harness benchmarks such as Aider Polyglot, all public before the pause; see [docs/history/contemporary-systems.md](docs/history/contemporary-systems.md)). ModelDial, which by its own account opened publicly in August 2026, is described on that page as a representative contemporary system; no record shows that it entered the decision to pause.
3. **Standalone maintenance offered diminishing return.** Given those external sources, and as work on Aegis wound down, continuing to build and maintain an independent model-intelligence pipeline had much less practical justification.

Within the codebase itself, three engineering realities reinforced that pause: the intelligence layer remained gated because no redistributable benchmark source met the project's bar for ratified capability mapping ([product gate](docs/e4d-evidence/E4D_V0_PRODUCT_GATE.md)); strict third-party redistribution checks left public coverage thin; and whole-tree producer-trust pinning made every new source or field class expensive for a solo maintainer to re-ratify and rebind.

Pausing AMI is not a claim that **task–model fit** or capability allocation lost value as a research question, nor a claim that existing market products implement every part of AMI's design (such as digest-bound offline snapshot adoption, explicit conflict/unknown objects, per-field-class redistribution gating, and candidate sets that keep routing authority in the caller). [docs/history/contemporary-systems.md](docs/history/contemporary-systems.md) compares where contemporary systems overlap with AMI and where they differ, separating capabilities verified prior to 31 October 2026 from undated or later developments.

## Why publish the unfinished record

What AMI leaves behind is not a usable model selector, a current model directory or a benchmark leaderboard. What remains potentially useful as an engineering and research record is the **problem decomposition and negative boundary**:

- a schema vocabulary that separates weights, model identity, serving surface/route, agent harness and task requirements;
- first-class representations for `UNKNOWN`, `INSUFFICIENT_EVIDENCE`, inter-source `Conflict`, unreviewed `PendingEvidence` and `UnresolvedIdentity`, rather than silent coercion or display-name joins;
- an explicit boundary between **model knowledge** (digest-pinned, provenance-linked evidence) and **execution authority** (orchestrator policy and human approval);
- a documented record of why a capability-mapping gate stopped short of recommendation when available open evidence could not support it honestly, and of the operational trade-offs created by conservative third-party data rights and whole-tree trust pinning.

## Inspecting and reusing

Python 3.11 or newer and one dependency (PyYAML). Two tests of the V3 consumer also need Node.js; without it they are skipped. The full 627-test suite passes on macOS; on unprivileged Windows, 12 symlink tests and 1 POSIX FIFO test raise `ERROR` unless symlink privileges and `mkfifo` are present ([docs/CURATION-2026-11.md](docs/CURATION-2026-11.md)), while `.gitattributes` keeps every file LF on checkout because snapshots and fixtures are compared as bytes.

Install into a virtual environment: the package pins PyYAML to one exact version (6.0.3), which can conflict with a version already installed elsewhere.

```sh
python -m venv .venv && . .venv/bin/activate
python -m pip install .
python -m unittest discover -s tests -v
python scripts/validate_all.py
ami-foundation --snapshot-root data/foundation models list
```

The install needs a package index or a prepared cache. None of these commands needs a credential or contacts a model or data provider.

**Exit status 0 does not mean a result was found.** `ami-foundation` exits 0 when it answers a query, including answers such as `MODEL_NOT_FOUND`, `INSUFFICIENT_EVIDENCE` and the refusal of an operation it does not offer. It exits 2 when the argument parser rejects the command line and 1 on any other error, such as a snapshot that fails validation. Some misuse is only detected after parsing (a repeated filter option, a missing identifier for `observations show`, a malformed `--since`) and is answered with status `UNSUPPORTED_FOUNDATION_OPERATION` and exit 0. Read `status` in the output; do not rely on the exit status alone.

A query carries the snapshot's identity and, where it applies, what the data cannot support. This is the output of `ami-foundation --snapshot-root data/foundation --json explain alibaba/qwq-32b` on the committed snapshot, with the three digest fields left out:

```json
{
  "core_version": "foundation-core-0.1",
  "data": {
    "evidence": {
      "capability_evidence": 0,
      "raw_observations": 1
    },
    "insufficient_for": [
      "task_fit",
      "recommendation",
      "capability_ranking"
    ],
    "known_facts": {
      "model_record": true,
      "observation_count": 1
    },
    "message": "Foundation exposes facts and raw evidence; no ratified capability mapping is available.",
    "model_key": "alibaba/qwq-32b"
  },
  "mapping_version": "none",
  "schema_version": "1.2.0",
  "status": "OK"
}
```

Where to start reading:

| Path | Role |
|---|---|
| `schemas/` | The data model as JSON Schemas ([schemas/README.md](schemas/README.md), [docs/VERSIONING.md](docs/VERSIONING.md)) |
| `src/foundation.py`, `src/foundation_cli.py` | The snapshot, its validation and the offline fact queries |
| `src/harness_cli.py`, `skills/agent-model-intelligence/` | The harness-facing protocol and thin Skill wrapper |
| `src/ingest/`, `src/auto_onboard/` | Source adapters and AST identifier discovery from vendor SDKs |
| `data/`, `scripts/build_public_snapshot.py` | The published registry and snapshot, and how they are built ([data/README.md](data/README.md)) |
| `src/public_rights_projection.py`, `public/`, `policy/` | The rights-gated public projection and its policies |
| `reference/v3/`, `.github/workflows/public-reference-v3.yml` | Historical, unreleased V3 consumer, its trust manifest and the unscheduled V3 producer workflow |
| `tools/reviewbench*.py` | The offline ReviewBench adapter ([docs/REVIEWBENCH.md](docs/REVIEWBENCH.md)) |
| `docs/ARCHITECTURE.md`, `docs/VERSIONING.md` | Supported Foundation path, relation to the unbuilt vision, and version scopes |
| `docs/history/contemporary-systems.md` | Dated comparison with representative evaluation, catalogue and routing systems |
| `docs/CURATION-2026-11.md` | How this public archive was prepared from the private development repository |
| `docs/preserve/` | Six preserved pages from the 31 October 2026 pause (`STATUS-2026-10.md`, `VISION.md`, `HISTORY.md`, `KNOWN-ISSUES.md`, `ERRATA-2026-10.md`, `FUTURE.md`), lightly edited for public archival context and attribution hygiene |

The parts most likely to be useful elsewhere are the schemas for model records, surfaces, observations, pending evidence and provenance, the snapshot with its query core, the harness protocol, and the SDK parser. The rights and trust pipeline is specific to this repository.

## Limits

- **No intelligence layer.** Nothing here maps a task to a model.
- **Validation checks structure, digests and source links — not factual truth or freshness.** Schema validity, digest integrity, provenance traceability, factual accuracy, recency and redistribution rights are six separate properties ([data/README.md](data/README.md#what-validation-does-and-does-not-establish)). A wrong upstream or curated value with a valid `provenance_ref` passes every check.
- **The data is old and thin.** 12 models of the 2024 to mid-2025 generation, one surface identifier each, 13 third-party benchmark rows and 25 provenance records. Snapshot `generated_at` (`2026-11-15T22:55:39Z`) is build time, not when the models were released or evaluated ([dates](data/README.md#dates)).
- **Four labels per model have no provenance**: `display_name`, `vendor`, `family` and `open_weights` (and three optional `declared` flags carry no `provenance_ref` in the schema, though no published record sets `declared`). Each published model record notes this in `editorial_note`.
- **The V3 consumer was never released**, V2 was retired, and V3 auto-onboarding discovers SDK **identifier strings only**, never capabilities or operational specs.
- **Identity matching is exact.** There is no alias lookup and no link from an alias to a dated version.
- **An observation's `source` is a producer label, not a checked source identity.** Acquisition origin lives on `Provenance.source_id` via `provenance_ref`. The two match (`aider-polyglot`) across all 13 published observations, but snapshot validation does not compare them, and `SOURCE_DEFINED` temporal comparability reads `Observation.source` rather than `Provenance.source_id` ([schemas/README.md](schemas/README.md)).
- **Aider's own run settings are not carried into published observations.** Upstream YAML rows record an Aider version and edit format; the published `Observation` records leave `benchmark.version` `"unknown"` and `harness_id` / `harness_version` `null`, so `ami-foundation models compare` marks every published pair `NOT_COMPARABLE` and readers who need exact run settings must consult the pinned upstream file.
- **Trust is pinned to whole source trees**, so any change to pinned code, schema, fixture, policy or seed-registry trees invalidates a trust manifest.
- **Known gaps in the frozen code** are listed in [SECURITY.md](SECURITY.md#known-boundaries-of-the-frozen-code). None affects the 12 published records. The V3 path and live collectors must not be re-enabled without addressing that list.

The repository carries more schema, rights-gating and producer-trust code than a 12-model snapshot needs. That structure comes from the earlier multi-source and automated-publication work, which was kept as it was when the project narrowed. The code is preserved as a research artifact to inspect, not as a lightweight library.

[docs/preserve/KNOWN-ISSUES.md](docs/preserve/KNOWN-ISSUES.md) has the project's October 2026 issue list.

## What is published here

The licences below cover what NovumOrbis owns: project code, schemas, tests, synthetic fixtures and project-authored documentation. They grant nothing over third-party material. Under this project's conservative publication policy — a self-imposed engineering gate rather than a claim of universal legal obligation — `data/` includes only models whose surface identifier rests on a permissive rights basis that could still be verified in November 2026, excluding an entire model record whenever a required source grant was unverified, blocked or tied to an unreviewed upstream licence change ([data/README.md](data/README.md#excluded-on-purpose)). Benchmark rows in the snapshot (and a two-row test subset in `fixtures/aider-polyglot/`) come from Aider Polyglot under Apache-2.0, and `policy/sources/` retains reviewed SDK identifier baselines ([NOTICE](NOTICE)). Data from Artificial Analysis and the SWE-bench leaderboard, whose terms restrict redistribution, is withheld from `data/`, and so is ReviewBench leaderboard data, which this project's own rights review did not clear ([docs/REVIEWBENCH.md](docs/REVIEWBENCH.md)). The test fixtures for those adapters are synthetic. The SWE-bench fixture follows the structure of the upstream leaderboard file and keeps one status string from it; an earlier version that also kept some upstream names and scores is not part of this repository ([NOTICE](NOTICE)).

A rights review by one project is an engineering release check, not legal advice. If you reuse data from here, check the terms of its upstream source ([NOTICE](NOTICE)).

## Publication status

This repository is a curated public archive prepared from a private development repository as a research reference. It starts from a single commit made for this archive in December 2026: the tree of the last private publication candidate, with its notices completed. It carries no earlier Git history. The private development history and the private candidate repositories, with their branches, tags, workflow runs and internal review artifacts, remain private ([docs/CURATION-2026-11.md](docs/CURATION-2026-11.md)). It is not a product release and there is no roadmap, active maintenance, live data production or release commitment. Issues, the bounded historical contribution rules in [CONTRIBUTING.md](CONTRIBUTING.md) and security reports ([SECURITY.md](SECURITY.md)) are handled on a best-effort basis, with no commitment to respond or to fix. No workflow in `.github/workflows/` has a `schedule` trigger, the V3 producer workflow is kept as source only, and GitHub Actions is intended to remain disabled on the public repository. The reviews behind this tree were AI-assisted and directed by NovumOrbis; they are not an independent third-party audit.

## License

Apache-2.0 for software and schemas ([LICENSE](LICENSE)); CC BY 4.0 for project-authored documentation ([LICENSE-CONTENT](LICENSE-CONTENT)); no grant over third-party material ([NOTICE](NOTICE)). Security: [SECURITY.md](SECURITY.md).
