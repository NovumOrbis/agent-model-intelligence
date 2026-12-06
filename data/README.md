# Public data

This directory holds the only model dataset AMI publishes as canonical output: a 12-model registry and one dated Foundation snapshot built from it (`12` models, `13` observations and `25` provenance records). Elsewhere in the repository, `fixtures/` holds synthetic contract fixtures plus a two-row, marked excerpt of the same Apache-2.0 Aider file (`fixtures/aider-polyglot/polyglot_leaderboard.yml`), and `policy/sources/` together with `docs/auto-onboard/` retains reviewed vendor-SDK identifier baselines ([`../NOTICE`](../NOTICE)).

## Contents

| Path | What it is |
|---|---|
| `public-registry/model_records/` | 12 ModelRecords (schema `1.1.0`) |
| `public-registry/provenance/` | 12 Provenance records (one per ModelRecord surface, schema `1.2.0`) |
| `public-registry/public-rights-projection.json` | The 12 rights grants that authorise publishing those surfaces. It is the subset, covering these records, of the development repository's 22-grant projection, with the grant entries unchanged |
| `public-registry/public-rights-ratification.json` | The rights-ratification entries for the same 12 records: the subset of the development repository's 29-record ratification, entries unchanged, counts and state recomputed for twelve entries with none blocked. The V3 producer reads it |
| `foundation/snapshots/<id>/` | The snapshot (`manifest.json`, `data.json`), snapshot schema `1.2.0`, holding the 12 models, 13 Aider observations and 25 provenance records (12 surface + 13 observation, summarised under 6 source entries in `manifest.json`). Digests are re-verified on every load |
| `foundation/channels/latest.json` | Canonical pointer to the current snapshot |

Two schema versions appear and both are correct: each ModelRecord is written to record schema 1.1.0, while the 12 Provenance records and the snapshot that contains them, with its manifest and channel pointer, use schema 1.2.0.

Query it with the CLI:

```bash
ami-foundation --snapshot-root data/foundation snapshot info
ami-foundation --snapshot-root data/foundation models list
ami-foundation --snapshot-root data/foundation observations list
```

## Coverage

- **12 models:** OpenAI `gpt-4.1`, `gpt-4.1-mini`, `gpt-4.1-nano`, `gpt-4.5-preview`, `gpt-4o-2024-08-06`, `gpt-4o-2024-11-20` and `gpt-4o-mini-2024-07-18`; Alibaba `qwq-32b`, `qwen2.5-coder-32b-instruct` and `qwen3-32b`; Google `gemini-exp-1206`; OpenHands `openhands-lm-32b-v0.1`. All belong to the 2024 to mid-2025 generation, and all are in record state `DISCOVERED`.
- **13 observations:** Aider Polyglot `pass_rate_2` rows (two for `qwen2.5-coder-32b-instruct`). They are third-party results as Aider published them. AMI has not prompted or scored any model.
- **Not covered:** context windows, pricing, lifecycle and serving routes. Every surface leaves them `null`. Capabilities, benchmark semantics, comparisons across benchmarks, rankings and recommendations are not implemented.

## What each field rests on

| Field | Basis |
|---|---|
| Surface identifier (`surface_id`) | A Provenance record (vendor documentation, curated 2026-08-31) plus a reviewed public-rights grant (2026-09-08) whose evidence names a permissive source containing the identifier. Seven grants pin an OpenAI SDK commit; one pins a commit in the QwQ repository; one pins a Google cookbook commit. The three Hugging Face model cards (OpenHands, Qwen2.5-Coder, Qwen3) are cited in the grants as live pages, not as pinned revisions; pinned revisions found afterwards are recorded as supplementary evidence in [../docs/RIGHTS-EVIDENCE-SUPPLEMENT-2026-12.md](../docs/RIGHTS-EVIDENCE-SUPPLEMENT-2026-12.md) |
| Aider alias and observations | The Aider repository (Apache-2.0) at commit `5dc9490bb35f9729ef2c95d00a19ccd30c26339c`, file `aider/website/_data/polyglot_leaderboard.yml` |
| `display_name`, `vendor`, `family`, `open_weights` | **No provenance.** These are curated labels carried over from the first-tranche registry. Every record says so in `editorial_note` |

## What validation does and does not establish

Six properties are distinct in AMI and must not be conflated:

1. **Structural and cross-record validity:** `manifest.json` and `data.json` conform to the JSON Schemas and lint invariants (`model_key` joins, provenance link presence where required, no prohibited ranking/score fields). **Verified on load.**
2. **Content-hash integrity:** `content_digest` and `snapshot_digest` prove that the committed snapshot bytes have not changed since the snapshot was built. **Verified on load.**
3. **Source traceability:** each `provenance_ref` records which upstream URL/commit and timestamp an adapter or curator read (`Provenance.source_id`). Note that `Observation.source` is a producer-path label rather than a checked source identity, though both equal `aider-polyglot` across the 13 published observations ([`../schemas/README.md`](../schemas/README.md)).
4. **Factual truth:** **not verified by AMI.** Validation never checks an upstream or curated statement against a live vendor API or independent ground truth; an inaccurate upstream value with a valid `provenance_ref` passes every check, and the four editorial labels per model carry no provenance.
5. **Freshness:** **not evaluated** (`freshness_policy: "NOT_EVALUATED"`). A 2026-11-15 snapshot build timestamp does not make 2024 to mid-2025 model identifiers or benchmark runs current.
6. **Public redistribution basis:** each published field class rests on a grant reviewed under AMI's own conservative publication policy (`public-rights-projection.json`). That review is an engineering release gate, not legal advice or an upstream warranty, and three Hugging Face model-card grants cite unpinned live URLs whose historical revisions cannot be byte-verified from the grant URL alone (supplementary pinned evidence, added in December 2026, is in [../docs/RIGHTS-EVIDENCE-SUPPLEMENT-2026-12.md](../docs/RIGHTS-EVIDENCE-SUPPLEMENT-2026-12.md)).

## Dates

Four kinds of time appear here. They are not interchangeable.

| Field | Value | Meaning |
|---|---|---|
| Provenance `fetched_at` | 2026-08-31 | When the surface facts were curated (all 12 records carry the same value) |
| Grant `reviewed_at` | 2026-09-08 | When the publication-rights basis was reviewed |
| Observation `fetched_at`; snapshot `generated_at` | 2026-11-15T22:55:39Z | When the Aider file was read and the snapshot built |
| Aider row `date` (inside `attribution`; `temporal.observed_at`) | 2024-12-21 to 2025-05-08 | When Aider ran each benchmark |

`as_of` is `null` throughout because no source states a validity date. A recent `generated_at` does not mean the model facts or benchmark runs are recent.

## Excluded on purpose

Under this project's conservative publication policy — a self-imposed engineering choice to withhold an entire model record whenever any required source right is unverified, blocked or tied to an unreviewed licence change, rather than a claim of universal legal obligation — the private working registry of 78 records is not published:

- **52 records** cite provenance that was never committed. Their facts came from agent-assisted web research in August 2026, which nobody reviewed afterwards, and several of their sources have unknown redistribution terms.
- **5 records** are blocked by the project's own rights review: Qwen-Max 2025-01-25, DeepSeek R1-0528, DeepSeek V3-0324, Llama 4 Maverick, and o3.
- **7 records** have a grant that could not be verified on 2026-11-15. Six Google Gemini documentation pages now redirect to AI Studio and show no licence statement; the evidence repository for Codestral 2501 no longer resolves.
- **2 Anthropic records** (Claude 3.5 Haiku and Claude 3.5 Sonnet, both 20241022) are held back. Their grants are valid at the pinned SDK commits, which were MIT-licensed, but both SDK repositories have since moved to Apache-2.0, and that change has not been re-reviewed.
- **Aider rows** that match none of the 12 models: 56 rows, recorded only as a count (`pending_count`) in the snapshot manifest.

## Rebuilding and reproducibility limits

Given **both** the exact pinned Aider upstream input (`aider/website/_data/polyglot_leaderboard.yml` at commit `5dc9490bb35f9729ef2c95d00a19ccd30c26339c`, SHA-256 `85a50b25953512d18ba4bb0c23c0b8e626fcf9a5b52d287644b8a0b44b9535de`) **and** the exact timestamp (`2026-11-15T22:55:39Z`), `scripts/build_public_snapshot.py` is byte-for-byte deterministic (`tests/test_public_data.py` verifies deterministic rebuilding offline against the committed observations without touching the network).

Everything the builder writes passes through the same projection policy as the public reference path (`project_public_candidate`). The build stops, writing nothing, if a provenance reference lacks a grant for a field class that cites it, if the registry holds a model without an Aider alias, if a surface has a serving route, if a registry provenance record was not curated, or if a model record carries an alias from a source that is neither public nor on the private list. An alias from a private source is left out of the snapshot.

Historical command shape used on 15 November 2026 (shown as provenance of that build, **not** as an offline reproduction step):

```bash
python scripts/daily_source_refresh.py --mode live --only-source aider-polyglot --output-dir /tmp/aider --fetched-at <UTC>
python scripts/build_public_snapshot.py --source-output-dir /tmp/aider --generated-at <same UTC>
```

Important limitation: `--mode live` reads Aider's mutable default branch over the network and has no flag to select a historical commit, and this archive bundles only a two-row Aider test subset (`fixtures/aider-polyglot/polyglot_leaderboard.yml`) rather than the full 69-row upstream YAML file. Running `--mode live` after upstream `main` moves will therefore **not** reproduce `snapshot-v2-d1001cd726bc7153ec74db4578507e0a1177143608a87c919502fe7c519a1aac` byte for byte; exact reproduction requires supplying the pinned commit's `polyglot_leaderboard.yml` offline alongside `2026-11-15T22:55:39Z`. Do not re-enable scheduled or live collectors merely to verify this repository.
