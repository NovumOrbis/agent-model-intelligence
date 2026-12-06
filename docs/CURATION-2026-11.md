# How this repository was prepared (November 2026)

This repository is a curated copy of AMI's source, prepared for publication from a private development repository. It is not that repository's history. This page says what was carried over, what was left out and why, and what was changed so that the remaining code still tests cleanly.

## Where it comes from

AMI was developed in a private repository from August to October 2026 and cleaned up and corrected in November. The tree published here starts from that repository's state after an audit remediation of 16 November 2026. The development history, branches, tags, workflow runs and artifacts are not carried. This repository begins with a single root commit made in December 2026. Its tree is that of the last private publication candidate (commit `43b6f01c71c4f173a1ea951303a1e935e00c7214` of a private repository, not published), with the notices completed as described under "December 2026 root" below. The private candidate's own short history, built in November 2026 and extended to 1 December, is not carried, because its earlier commits contained a SWE-bench-derived fixture under a non-commercial licence.

## What was left out

| Left out | Why |
|---|---|
| The development registry (117 model records in two migrated snapshots) and the copies of it in two evidence directories | Most of its facts came from web research that was never reviewed, several of its sources have unknown redistribution terms, and its provenance was largely never committed. See [data/README.md](../data/README.md#excluded-on-purpose) |
| Provenance records and rights grants for models outside the published twelve | Their grants could not be verified in November 2026, were blocked by the project's own rights review, or rest on a source that changed its licence after review |
| The 22-grant rights projection and the 29-record ratification of the development repository | Replaced by their twelve-entry subsets under `data/public-registry/`, with the entries unchanged |
| ReviewBench records | Validation records of the private adapter work and a status of results that were never produced. The adapter code and its synthetic tests are kept; see [REVIEWBENCH.md](REVIEWBENCH.md) |
| 25 directories of review-process evidence, the September publication-readiness records, and five other pages of the eleven-page October preservation set (six are kept under `docs/preserve/`) | Process records of the private repository. Many cite private material a reader cannot check; some carried local paths or names of unrelated projects. One decision record is kept because the README relies on it: [e4d-evidence/E4D_V0_PRODUCT_GATE.md](e4d-evidence/E4D_V0_PRODUCT_GATE.md) |
| The migration validator and the tests that only checked the left-out registry, its provenance and the left-out records | Their subject is not here |
| The daily schedule of the V3 production workflow | The workflow is kept as source and runs only when dispatched by hand |
| Public Reference V2, the V1 export and their consumer action | Retired in the development repository in November 2026, before this copy was made |

## What was changed to fit

No feature was added. The changes below are the minimum that lets the kept code run and test against the published data only.

- **V3 seed scope.** `public/public-reference-v3-policy.json` points at `data/public-registry/` for the model registry, provenance, rights projection and ratification, and lists no excluded models. In the development repository it pointed at the full registry and named five excluded models.
- **Ratification subset.** `data/public-registry/public-rights-ratification.json` is the twelve-entry subset of the development repository's ratification. The entries are unchanged; the counts, the blocked list, the state and the scope text were recomputed for twelve entries with none blocked.
- **OpenRouter adapter.** Its default seed path reads `data/public-registry/model_records/`.
- **Producer trust.** `reference/producer-trust-v3.json` pins `data/public-registry/` in place of the former provenance tree and ratification file, and was rebound to this repository's trees.
- **Tests.** Six test modules were removed with their subject. In the kept modules, paths were repointed to the published registry and five expected values that counted registry contents were adjusted (26 curated Aider aliases became 12, for example). Two tests that read left-out records were removed. One workflow test now expects the V3 workflow to be manual only.
- **Codex Radar fixtures.** The two live-shape fixtures under `fixtures/codex_radar/` were replaced with synthetic data written from scratch. The source and redistribution rights of the earlier versions could not be shown. The new files keep the field structure, types and edge cases the adapter tests need, and none of the earlier values. The codex_radar tests that compared against those values now compare against the new ones, with no assertion removed or weakened. [fixtures/codex_radar/README.md](../fixtures/codex_radar/README.md) says how each of the four files was made.
- **SWE-bench and Aider fixtures (1 December 2026).** `fixtures/swe-bench/leaderboards.json` still carried some system names, organisation names and scores of the upstream leaderboard file, which is under CC BY-NC 4.0; they were replaced with synthetic values, leaving the upstream field names and one status string the adapter matches. `fixtures/aider-polyglot/polyglot_leaderboard.yml`, a two-row excerpt of Aider's Apache-2.0 file, was given a notice that it is a modified file. Both fixture manifests, one digest asserted in `tests/test_off02_off03_daily.py` and the `fixtures` entry of `reference/producer-trust-v3.json` were updated to match. The earlier versions were in the commits of the private candidate repository and are not in this one.
- **Licence file.** `LICENSE` holds the unmodified Apache-2.0 text. The scope statement that preceded it moved to `NOTICE`.

## Audit remediation carried in this tree

A read-only review of 16 November 2026 reported findings against the development tree. These are fixed here, each with regression tests:

| Finding | Fix |
|---|---|
| AMIO-001 | `FoundationSnapshot.set_current` writes the pointer the resolver reads (`channels/latest.json`) |
| AMIF-001 | The daily refresh reports `NO_CHANGE` only after the latest snapshot loads with the pointer's id and digests |
| AMIF-003 | An observation whose provenance resolves to a model must be about that model |
| AMIO-002 | The OFF01 evidence validator recomputes the content digest and checks each file against `SHA256SUMS` |
| AMIO-003 | The OpenRouter adapter resolves `id` and `canonical_slug` separately; two different models make the row an unresolved conflict |
| AMIF-002 | The public snapshot builder applies the same rights coverage check as the preflight |

A second review of 17 November 2026 reported one more gap in the same validator. It is fixed in the commit after the curated seven, with regression tests:

| Finding | Fix |
|---|---|
| AMI-02 | A provenance reference held by a model record (surface, pricing, lifecycle entry, declared context or output size) must not resolve to another model. Provenance that names no single model (`resolved_to` null) is still accepted. No published record had such a mismatch |

Three further reviews in November 2026 were consolidated into one pass on 18 November. Fixed in the commit after that one, with regression tests:

| Finding | Fix |
|---|---|
| JSON newline | Snapshot and pointer files are written with LF on every platform (`_write_json`). Identifiers and digests are computed from the JSON text and were never affected; the committed files are unchanged |
| Alias projection | The public snapshot builder now applies the alias rule of the public reference path: an alias from a private source is left out, and one from a restricted or unknown source fails the build. Before, the builder exported a registry record's aliases as found. Every alias in the published registry is an Aider alias, so the published snapshot is unchanged |
| CLI status | `ami-foundation` exits 2 when its arguments cannot be parsed. It printed the error and exited 0. Query answers, `MODEL_NOT_FOUND` among them, still exit 0 |
| Line endings and lock file | `.gitattributes` keeps files LF on checkout. `uv.lock` named the package by its development name and is regenerated with `uv lock`; the locked PyYAML version is the same |

Reviewed and left as it is:

- **Observation `source` and provenance `source_id`.** A review asked for the two to be compared. They are different things: `source` is a label written by the producing path, and a promoted pending row is labelled `pending-promotion/<label>` while its provenance names the acquisition source. A rule that they be equal, or share a prefix, would reject records the adapters produce today. The meaning is now written down in `schemas/README.md` and pinned by a test. All 13 published observations have equal values.
- **A repeated model key with a different `display_name`.** The records are merged and the first in canonical order supplies the name; `display_name` is an editorial label and a test has pinned this since before the curation. The published registry has no repeated key.
- **Two surfaces that differ only in detail** are both kept after a merge; nothing in the published data has more than one surface per model.
- **Other JSON writers.** The ingestion and refresh writers still use the platform's text mode. Their output is intermediate and is not committed or published. (An earlier version of this note counted two publication writers among them by mistake; see the next table.)
- **Windows.** The project ran nothing on Windows. Two reviews ran the suite there. One test put a temporary path into Python source text, where a Windows path is read as escape sequences; it now uses forward slashes. Tests that create symbolic links or a FIFO cannot run on Windows without those capabilities, and are left as they are.
- **Declared fields without provenance.** `declared.modalities_in`, `tools` and `structured_output` need no provenance reference, unlike the two declared sizes. No published record sets them.

A fourth, independent review of 21 November 2026 found a gap in the public snapshot builder that the earlier reviews and the fix above had missed. Fixed in the next commit, with regression tests:

| Finding | Fix |
|---|---|
| Rights coverage in the public snapshot builder | The builder checked rights coverage for the models with an Aider alias and then exported every model in the registry. A model without an Aider alias that cited a granted provenance record naming no single model could carry a price or a declared size no grant covered. The builder also did not refuse a serving route or registry provenance that was not curated. It now stops if the registry holds a model outside the covered set, and passes everything it writes through `project_public_candidate`, the projection policy of the public reference path, instead of applying rules of its own. The published registry has no such record and the committed snapshot is unchanged, byte for byte |
| Two more writers | The channel pointer written by `src/snapshot_publication.py` and the V3 reference written by `src/auto_onboard/producer.py` are also written with LF on every platform. Neither path produced the committed snapshot. These two changes have no test of their own and were not run on Windows |

Not fixed:

- **AMIO-004.** The SDK drift status. V3 publication is not scheduled and has no released consumer; this must be fixed before V3 is put to use.
- **AMIO-007.** The Aider adapter does not check the upstream blob SHA it records.
- **AMIF-004.** The embedded API raises an unhelpful error when a required argument is missing.

The Public Reference V2 consumer incompatibility (AMIO-006) is not a fix: V2 was retired.

## December 2026 root

The root commit differs from the private candidate tree only in documentation and notices. No code, schema, policy, fixture, test, registry record or snapshot byte changed, and `reference/producer-trust-v3.json` is unchanged.

- `NOTICE` names the pinned upstream files and licences for the SWE-bench and Aider fixtures, states that the SWE-bench fixture is synthetic and which upstream text it keeps, and separates the SDK baseline identifier counts (88 and 18) from the historical unions kept here (95 and 40).
- [RIGHTS-EVIDENCE-SUPPLEMENT-2026-12.md](RIGHTS-EVIDENCE-SUPPLEMENT-2026-12.md) records pinned revisions of the three Hugging Face model cards as supplementary evidence. The rights grants and the ratification dossier under `data/public-registry/` are kept exactly as reviewed on 8 September 2026.
- `README.md`, `data/README.md` and `reference/v3/README.md` were adjusted to match: no earlier Git history, the supplementary evidence, and the historical meaning of the V3 trust manifest.

## What a reader cannot check from here

- The six kept pages under `docs/preserve/` and the records under `docs/auto-onboard/` were written in the private development repository. They cite commits, branches, tags, evidence directories and private working documents that are not in this public repository. During final pre-publication curation in late November 2026, the `docs/preserve/` pages received bounded archival edits (clarifying private-vs-public repository scope, adding verifiable primary citations in `FUTURE.md`, and trimming an earlier personal handle, local timezone offsets, an agent-generated branch slug and internal archive filenames) without changing their technical findings; they remain the project's historical account rather than independently verifiable primary evidence.
- The reviews behind this tree were carried out with AI coding agents directed by NovumOrbis. They are not an independent third-party audit.
- The rights review is the project's own engineering release check. It is not legal advice.
