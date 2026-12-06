# Agent Model Intelligence (AMI) — History and Timeline (to the 2026-10-31 pause)

> **Archival note (November 2026).** This timeline describes the **private development repository** as of 31 October 2026 (`150 commits` through `3bb2440`, tags `v1`–`v2.2`, internal branches, Actions run history and `docs/*-evidence/` directories). All commit hashes, tags and branch names on this page belong to that private development repository, **not** to the rebuilt November 2026 Git history of this public archive ([`../CURATION-2026-11.md`](../CURATION-2026-11.md)). Lightly edited in November 2026 for public attribution consistency and archival hygiene (removing an earlier personal handle, local clock timezone offsets, an agent-generated branch slug and internal recovery-archive paths) without altering dates, commit hashes or technical findings.

**Original document date:** 2026-10-31. **Project status:** Development Paused — Preserved for Research and Reference.
**Scope:** dated, sourced timeline, work-package glossary and note on the early design study. Records facts only; authorizes nothing (no merge, tag, release, publication or visibility change).
**Conventions:** `UNKNOWN` = not determinable from the cited material. `PROPOSED` = design text with no recorded approval and no implementation claim. Every section ends with a `Sources:` line.
Citations: "Joint assessment 2026-10-31" (Aegis + AMI review), "Blueprint v2 / v2.1", "Addendum A", and the October 2026 Actions run log summary. These are private working documents not included in this public repository.

## 0. Identity of the private development snapshot and reading notes

- Private development repository: `origin/main` @ `3bb2440` (committed 2026-10-11), 150 commits, 725 files at that tree. The isolated clone was **not** shallow (`git rev-parse --is-shallow-repository` = `false`), so commit counts below are exact for that repository.
- Tags in the private repository (dated 2026-09-06 to 2026-09-08): `v1` -> `a583059` (2026-09-06); `v2` -> `d942f00`, `v2.1` -> `3c3084f`, `v2.2` -> `4c55358` (all three 2026-09-08). No `v3` tag (`TAG_CREATION_AUTHORIZED=NO` in `docs/auto-onboard/MERGE_READINESS.md`). None of these tags is carried in this public archive.
- Visibility of the development repository: the AO-0 record of 2026-09-27 states `Visibility | PRIVATE`, confirmed Private through the GitHub API on 2026-11-01. "Pushed history" below means history on the private GitHub remote at that time, not public visibility.
- Commit authorship in that `origin/main` (150 commits): 146 owner commits attributed to `NovumOrbis` (including an earlier owner handle used in September 2026), 2 commits under an AI coding-tool author identity (`f7a3e86`, `dd31f98`, 2026-09-14), and 2 under `github-actions[bot]` (2026-09-13).
- Dates in `git log` follow the committer's local clock as recorded, with no timezone normalization applied.

Sources: `git rev-parse --is-shallow-repository`, `git rev-list --count origin/main`, `git tag -l --format=...`, `git log --format='%an'` in the isolated AMI clone; `docs/VERSIONING.md`; `docs/auto-onboard/AO0_FROZEN_DECISIONS.md`, `MERGE_READINESS.md`.

## 1. Local v0 era before the first commit (legacy snapshots 2026-08-07/08 to 2026-08-11)

The earliest packages were done in a local worktree that, per the D1-V review, was an **unborn `main` with no `HEAD` and no remote**. No per-package git history exists for them; their documents survive only as `docs/*-evidence/` directories inside the first root commit (section 2). Per-package dates are UNKNOWN except where an evidence file carries a date.

| Step | Fact | Date |
|---|---|---|
| Legacy inputs | Pre-AMI "model-intelligence" JSON snapshots: schema 1.1 (38 models, superseded) and schema 1.2 (38 models, run `run-20260808-001950`) and a 52-model expansion snapshot (`run-20260808-cn-expansion`); these were the sources the C1 migration consumed. Raw JSON is private-original, rights unverified. | 2026-08-07 / 2026-08-08 (file names and report dates) |
| S1 / S2 | Private bootstrap and canonical JSON Schema package: 9 canonical objects, 16 unit tests, 20 schema fixture checks | UNKNOWN |
| C1 | Legacy migration of the 38- and 52-model snapshots to canonical objects: 111 valid objects; 642 KEEP, 440 TRANSFORM, 93 DROP migration events; contract gaps recorded | UNKNOWN |
| F1 / F1A | Read-only contract-gap dispositions (F1); then ratified amendment 1.0.0 -> 1.1.0 (aggregator unknown route; vendor-declared aliases) and C1 rerun (F1A) | UNKNOWN |
| F2 / F2A | Read-only review of mapping and benchmark semantics (42 ranking strings kept out of canonical output; six bounded candidate MappingRules); F2A ratification record and a `ROUTING_ACTIVE` audit | UNKNOWN |
| G3 | Terminology/policy amendment: `ROUTING_ACTIVE` is an operational state needing the full evidence floor; count set to zero; no schema change | UNKNOWN |
| P2 | Minimal OpenRouter ingestion (`/api/v1/models`, `/api/v1/benchmarks`), schema 1.1.0, synthetic tests | 2026-08-11 |
| N1 / N1A / N1C / N1E | Private live source-shape verification of the OpenRouter payload (N1); adapter corrective (N1A); source-sufficiency review and V0 source strategy (N1C); read-only source-expansion decision (N1E) | N1 2026-08-11; others UNKNOWN |
| E4 | SWE-Bench Pro source and validity review: the single mappable benchmark (MR-C01, SWE-Bench Pro -> `coding.repo_level`) classed **V-C ADVISORY_ONLY** | 2026-08-11 |
| E4-D | **Direction adjustment:** Foundation = private, snapshot-pinned, factual/evidence layer; intelligence (task fit, ranking, routing) deferred behind a separate gate; Agent Stack schema-only; source research paused | 2026-08-11 |
| D1 / D1-V / D1-A | Foundation implementation (shared query core, deterministic snapshots, CLI adapter, thin Skill), independent acceptance review (PASS WITH AMENDMENTS), acceptance closure (ACCEPTED WITH AMENDMENTS) | UNKNOWN (before root commit on 2026-08-11) |
| H1 | Authorization and report for the initial accepted-baseline commit | 2026-08-11 |

- The pivot (E4/E4-D) is documented as "advisory only" for the one benchmark mapping that had been reached, not as a rejection of the earlier task-fit design (see section 8).

Sources: `docs/S1_S2_IMPLEMENTATION_REPORT.md`, `docs/C1_MIGRATION_HANDOFF.md`, `docs/c1-evidence/C1_MIGRATION_REPORT.md`, `docs/f1-evidence/`, `docs/f1a-evidence/F1A_IMPLEMENTATION_REPORT.md`, `docs/f2-evidence/F2_IMPLEMENTATION_ACTIONS.md`, `docs/f2a-evidence/F2A_IMPLEMENTATION_GATE.md`, `docs/g3-evidence/G3_IMPLEMENTATION_GATE.md`, `docs/p2-evidence/P2_IMPLEMENTATION_REPORT.md`, `docs/n1-evidence/N1_NEXT_GATE.md`, `docs/e4-evidence/E4_SOURCE_AND_VALIDITY_DECISION.md`, `docs/e4d-evidence/E4D_FOUNDATION_SCOPE.md`, `docs/d1-evidence/D1_FOUNDATION_IMPLEMENTATION_REPORT.md`, `docs/d1a-evidence/D1A_FOUNDATION_ACCEPTANCE.md`, `docs/d1v-evidence/D1V_FOUNDATION_ACCEPTANCE_REVIEW.md`, `docs/h1-evidence/H1_BASELINE_COMMIT_REPORT.md` (all in the private repository's `origin/main`, omitted from this public archive except `E4D_V0_PRODUCT_GATE.md`); Joint assessment section 4.1.

## 2. 2026-08-11 to 2026-08-16: root commit, hardening, integration review (V2 integration review)

| Date | Commit | Fact |
|---|---|---|
| 2026-08-11 | `967357e` | **Root commit** "feat: establish accepted foundation milestone" (H1): 425 files, 36,585 insertions, including the `docs/*-evidence/` directories for all packages of section 1 and the migrated fixtures. Root baseline recorded again in V1-H and H1-V. |
| 2026-08-11 | `04c72c8` | "fix: harden foundation boundaries and provenance" (V1-H: closes the three D1-V findings — guard allowlist, provenance-graph validation, regression coverage; tests 45 -> 52) |
| 2026-08-11 | `eddba32` | "docs: record foundation acceptance evidence": adds the V1-H, V1-H-V, V1-H-A, H1-V, C3-E and E-SANITIZE evidence directories |
| 2026-08-11 | `88264d2` | "fix: complete reproducible foundation milestone" |
| 2026-08-12 | `a8a34d5` | "feat: establish v0 execution observation contract" (34 files; schema fixtures, ingest, generated types) |
| 2026-08-16 | `a6c7b3b` | "feat: establish integrated v0 observation pipeline" (13 files; Codex Radar ingest, snapshot publication tests). Tree `d232cd98e3a5c453473bfe8dc34fe991d130b1c9`. |
| 2026-08-16 (review date) | — | **V2 integration review** `POST-PARALLEL-INTEGRATION-V2` (strict read-only), base `a6c7b3b`, candidate left **uncommitted** (`commit_created: false`); verdict `PASS WITH NOTES`, candidate `ACCEPTED`. The review packaged the candidate as a local wheel artifact (`0.1.0`) and a separate "SKILL V2" report with the same base. |
| 2026-08-16 | `ff8e0fa` | "feat: integrate Codex Radar observation and V0 packaging" (21 files, 2,316 insertions). **Its tree id `563adf87a76bcba3014d1a78d634ae475fe06204` equals the review's `candidate_tree`** (checked 2026-10-31) and the 21-file count equals the review's "21 changed paths": the reviewed uncommitted candidate was committed as `ff8e0fa` the same day. Adds `auto-01-snapshot.yml` and `scripts/auto01_snapshot.py` (AUTO-01). |

- **Correction of an earlier assumption.** Earlier working notes (Addendum A, Blueprint v2 section 1.2) said base `a6c7b3b` "is not on GitHub". `a6c7b3b` **is an ancestor of `origin/main`** (verified). What was not in the repository: the review documents and manifests themselves, the local wheel package name, and any commits before `967357e`. The "local v0 era" therefore means "before `967357e` plus the local review/packaging artifacts", not "a history absent from GitHub".
- The date the repository was first pushed to GitHub is UNKNOWN. The earliest GitHub-side evidence is the first Actions run of the V2 daily workflow: run 1 at 2026-08-29 10:01 UTC (head `df29955`), per the October 2026 Actions run log.

Sources: `git show --stat 967357e 04c72c8 eddba32 88264d2 a8a34d5 a6c7b3b ff8e0fa`, `git rev-parse ff8e0fa^{tree}`, `git merge-base --is-ancestor a6c7b3b origin/main` in the private AMI clone; V2 integration review documents and manifests (private archive); `docs/v1h-evidence/V1H_FOUNDATION_HARDENING_REPORT.md`, `docs/h1v-evidence/`; Actions run table.

## 3. 2026-08-23 to 2026-09-06: observation sources, harness, registry, first consumer

- **OFF-01 (Aider Polyglot):** `afb6de3` (2026-08-23) ingest; `aed6ccd`, `160f879`, `dc02d45` (2026-08-24) envelope versioning, retained row facts, fixture binding.
- **Foundation integrity (2026-08-25 to 2026-08-27):** snapshot integrity binding (`ca06b2b`), legacy promoter state validation, non-finite JSON rejection (JSON-3), temporal comparability (TEMP-3, `040e248`), CI attestation (`48dae99`).
- **2026-08-28:** `df29955` "bounded daily benchmark ingestion" (adds OFF-02 Artificial Analysis and OFF-03 SWE-bench adapters/scripts); `2c4af37` AMI foundation harness (`ami-harness`, protocol 0.1.0).
- **2026-08-29:** `10a0e53` merge of harness and daily runtime correctives — the **only merge commit** in `origin/main`. The V2 daily workflow `daily-source-refresh.yml` starts running (run 1, failure).
- **2026-08-31 to 2026-09-02:** `b846fae` first-tranche canonical registry; `9b6f394` canonical provenance registry; `d289e83` Aider canonical publication path.
- **2026-09-06:** lightweight model reference export (`4b8f253`), consumer action (`fc1604b`), smoke (`a8a2ab4`), "finalize AMI V0 consumer surface" (`a583059`, tag **`v1`**), hydration requirement (`926b5da`).

Sources: `git log --format='%h %cs %s' origin/main` (AMI clone); `git tag`; B3 run table (a).

## 4. 2026-09-07 to 2026-09-08: rights audit and Public Reference V2

- **Publication review (2026-09-07):** `2296681`, `6ad4901` hygiene and preparation; `b9f6951` public data boundary; `64f9e63` explicit public rights ratification; `4c96df5` fail-closed rights projection manifest.
- **First-pass public-rights audit** `ami-public-rights-audit-v1` (reviewed_at 2026-09-07, state `FIRST_PASS_NOT_RATIFIED`): 29 canonical provenance records — 9 `PUBLIC_ALLOWED_AS_IS`, 13 `PUBLIC_ALLOWED_AFTER_SOURCE_SUBSTITUTION`, 7 `KEEP_BLOCKED_OR_REPROJECT`; 0 grants activated at that time. Under the "full closure" policy no public artifact was publishable, which led to V2.
- **V1 rights ratification** (`fee8eaa`, 2026-09-08) and **Public Reference V2 explicit rights exclusions** (`506c8ea`, 2026-09-08): model-level exclusion instead of full closure. Status record of 2026-09-14: 26 projection models, **21 included, 5 excluded**, 29 canonical provenance records, 22 ratified grants, 21 active grants, 7 blocked.
- **Tags, all 2026-09-08:** `v2` (`d942f00`, private production verification closed), `v2.1` (`3c3084f`, hardened consumer bound to trusted producer objects, Actions pinned), `v2.2` (`4c55358`, dependency-closed consumer; PyYAML pinned in the trusted producer runtime). Temporary tag-creation and smoke workflows were added and removed in the same days (`a58cf26`, `454cab6`, `e22f0b9` created the immutable tags).

Sources: `docs/publication-evidence/PUBLIC_RIGHTS_AUDIT_V1.json`, `PUBLIC_REFERENCE_V2_STATUS.json`, `PUBLIC_RIGHTS_RATIFICATION_V1.json` (origin/main); `git log origin/main`; Joint assessment section 4.1.

## 5. 2026-09-13 to 2026-09-14: publicization preparation (no visibility change recorded)

- Licensing finalized 2026-09-13: Apache-2.0 for software (`26d5a98`), CC-BY-4.0 for content (`d64f29a`, `4c17b9e`); superseded proposed licenses removed (`50d4ba5`, `a66cd7c`); third-party notice (`57e012c`).
- Cleanup and audit gates: temporary one-shot workflows added and removed (`b86bef9`, `c456951`, `9ba0157`, `a44124a`, `535b7ce`, `0619e20`, `7936274`, `7faefac`, `4e790cf`, `c253484`); historical Actions artifact cleanup executed (`6727676`); personal path literals removed from the current tree (`f7c1c91`); legacy run-log cleanup verified (2026-09-14: `d1398c2`); final cross-audit gate bound (`2718a5d`, `b63c252`).
- 2026-09-14: README landing page (`7f24d63`), documentation map (`e17d381`), contributing and security policy (`ef6c31c`), producer-trust invariance test (`1cbc2f3`, head of branch `prepublic/polish`), and the corrective **XP2-01** (`f7a3e86`, authored under an AI coding-tool identity: truthful Aegis disclosure in the publicization readiness evidence) with a tool-generated corrective branch at `dd31f98`.
- `12cc143` is titled "bind publicization-prep status without visibility change"; the AO-0 record (2026-09-27) says visibility PRIVATE. No document in the cited material records a visibility change.

Sources: `git log origin/main` (2026-09-13/14 commits); `docs/publication-evidence/PUBLICIZATION_READINESS_VERIFICATION.json`; `tests/test_xp2_01_aegis_disclosure.py`; `docs/auto-onboard/AO0_FROZEN_DECISIONS.md`.

## 6. 2026-09-27: AUTO-ONBOARD V3 lands linearly on main

- **16 commits, `675f3f5` to `8542d24`, all dated 2026-09-27, no merge commit** (`git log --merges 675f3f5^..8542d24` is empty; branch `auto-onboard/v3` tip equals `8542d24`, which is in `main`).

| Step | Commit | Subject-level content (mapping to AO numbers is inferred from the `tests/test_aoN_*` file names and commit subjects) |
|---|---|---|
| AO-0 | `675f3f5` | Freeze baseline and human decisions HD_1..HD_4 (narrow source policy; exact-match only; no automatic intelligence promotion; reviewed catch-up plus future auto). Baseline `main` = `1cbc2f3`. |
| AO-1 | `e92d60b` | Source-policy contract and durable-output guard (`test_ao1_source_policy.py`) |
| AO-2 | `a62aafc` | Authoritative vendor-SDK discovery with static parser contracts |
| AO-3 | `74d48ae` | Deterministic identity engine with seed compatibility |
| AO-4 | `5ab6a5b` | Rights-safe dynamic state with verified continuity |
| AO-5 | `8076eda` | `ModelRecord` 1.3 schema and runtime materializer |
| AO-6 | `66f447d` | Source-level rights evaluation with evidence reverification |
| AO-7 | `5c302b5` | Exact-ID Aider attachment with per-row quarantine |
| AO-8 | `1928eee`, `67bcb2b` (and `e6fb0cc` test scoping) | Public Reference V3 producer, workflows, rights-safe alerts; V3 consumer action with retention-aligned producer discovery |
| AO-9 | `f045b2a`, `6f8858a` | Producer trust V3 bound to AUTO-ONBOARD code and policy; rebind after audit fixes |
| AO-10 | `0144e4f`, `8542d24` | Validation evidence, then round 2 |
| AO-11 | `4d36d35`, `8542d24` | Independent audit (separate agent context, fresh clone): round 1 `FAIL`, round 2 `PASS_WITH_NOTES`; fixes on classification, guard scope and genesis |

- **What V3 does (identifier discovery, not capability discovery):** auto-registration extracts **only model identifier strings** (plus vendor and vendor API surface identity) from vendor SDK source via AST parsing; `never_extract` explicitly forbids capabilities, benchmark values, context window, pricing, release date, lifecycle, open-weights, family, ranking, recommendation and routing.
- **Merge-time human decisions** (`MERGE_READINESS.md`): (1) acknowledge V2 end-of-life window, (2) V2 daily workflow retire-or-keep, (3) genesis window `2026-09-27T00:00:00Z`..`2026-12-31T23:59:59Z`, (4) consumer tag `v3`. Recorded outcome per review tracing: no written record for (1) and (2) (behavior: V2 workflow kept running); (3) executed within the window without a separate decision record; (4) not authorized, no tag. The audit's `merge_gate` states the decision must be taken and recorded before any merge; that record was **not found** (Blueprint v2 section 1.3).
- **Operating state at the 2026-10-31 private snapshot (logical determination, no consumer execution performed):** V3 production workflow 35/35 runs successful from 2026-09-27; V3 exceptions workflow 35/35; V2 daily workflow runs 40-74 in the window: 34 success, 1 failure (run 55, 2026-10-12); last trusted V2 run is run 40 (2026-09-27); by the consumer's own discovery logic (20 most recent completed runs) `reference@v2.2` fails closed from run 60 (2026-10-17). Note that green workflow runs establish only that the collector and projection scripts finished without error; they do **not** verify factual accuracy or currency of model knowledge. `reference/v3` remained unreleased (`TAG_CREATION_AUTHORIZED=NO`). (In this November 2026 public archive, V2 was retired and omitted and V3's schedule trigger was removed; see [`../CURATION-2026-11.md`](../CURATION-2026-11.md).)

Sources: `git log 675f3f5^..8542d24`, `git log --merges`, `git ls-tree origin/main tests/` (AMI clone); `docs/auto-onboard/AO0_FROZEN_DECISIONS.md`, `AO10_VALIDATION.json`, `AO11_INDEPENDENT_AUDIT.json`, `MERGE_READINESS.md`; `policy/sources/anthropic-sdk-python.json`; B3 summary; Blueprint v2 sections 1.1 and 1.3; Joint assessment sections 4.1, 4.7.

## 7. October 2026: ReviewBench pilot (RB-1 to RB-3 merged; RB-4 G0-C1 unmerged)

- **RB-1 (2026-10-07):** `12d0152` private ReviewBench evidence adapter; `a367984` keeps the adapter outside the V3 trust tree (branch `reviewbench/rb1`). Upstream authority: `review-bench/ReviewBench` frozen at commit `ceb0794a`.
- **RB-2 (2026-10-08):** `f528365` private multi-run evidence binding (branch `reviewbench/rb2`). Status in the file: corrected implementer candidate, fresh independent review required.
- **RB-3 (2026-10-11):** `3bb2440` private source-quality pilot (branch `reviewbench/rb3`; **HEAD of `main`**). Status text: `IMPLEMENTER_CANDIDATE / INDEPENDENT_REVIEW_PENDING`; no real scoring executed (`REAL_RESULT_SMOKE=NOT_PERFORMED_INPUT_UNAVAILABLE`); `PUBLICATION=NO`.
- **RB-4 G0-C1 (unmerged):** branch `reviewbench/rb4-g0-c1` is 3 commits ahead of `main`: `3372921` frozen-source qualification gate (2026-10-13), `f045b70` finalize G0-C1 (2026-10-14), `954a8e6` address G0-C2 review findings (2026-10-14). Adds `tools/reviewbench_qualification.py`, its tests and `docs/reviewbench/RB4_G0_FROZEN_SOURCE_QUALIFICATION.md` (3 files, 2,279 insertions). **The HEAD snapshot `3bb2440` is therefore not AMI's latest work.** No review of C2 is recorded in the file; nothing authorizes a merge.
- 2026-10-13: an independent audit finding IND-1 (P2) is cited by RB-4 as the reason for the qualification layer (RB-1/2/3 accepted results that contradicted the frozen ReviewBench commit).

Sources: `git log origin/reviewbench/*`, `git diff --stat origin/main...origin/reviewbench/rb4-g0-c1`; `docs/reviewbench/RB2_PRIVATE_BATCH_CANDIDATE.md`, `RB3_PRIVATE_PILOT.md`, `RB1_PRIVATE_ADAPTER_VALIDATION.json` (origin/main); `docs/reviewbench/RB4_G0_FROZEN_SOURCE_QUALIFICATION.md` (origin/reviewbench/rb4-g0-c1).

## 8. The early design study that preceded the E4-D pivot (PROPOSED; filenames only)

Eleven documents of an earlier "model intelligence" design study are held in the private archive. **Their content is not reproduced here.** Filenames:

`00-EXECUTIVE-RECOMMENDATION.md`, `01-PRODUCT-GOAL.md`, `02-AGENT-WORK-PACKAGE-TAXONOMY.md`, `03-CAPABILITY-MODEL.md`, `04-TASK-PROFILE-DESIGN.md`, `05-MODEL-INTELLIGENCE-OUTPUT.md`, `10-REGISTRY-ARCHITECTURE.md`, `20-MODEL-ASSIGNMENT-ARCHITECTURE.md`, `21-DETERMINISM-EXPLAINABILITY.md`, `26-AEGIS-INTEGRATION-CONTRACT.md`, `33-HUMAN-DECISIONS.md`.

| Question | Answer |
|---|---|
| Status of the content | **PROPOSED** (document 00 states "POST-PHASE-0 RESEARCH ONLY. No implementation authorized.") |
| Approved? | **APPROVAL UNKNOWN** — document 33 lists the human decisions needed; the material records no answers |
| Implemented / tested? | **IMPLEMENTATION UNKNOWN**; TESTED UNKNOWN (no mapping of foundation code to these documents was made) |
| Original Brief | **Not located**; only section citations (e.g. §37, §43, §41, §42, §48, §65, §68, §69, §75-§77) survive inside the documents |
| Dating | Filesystem mtime only; document 05 mtime 2026-08-10 (Addendum A); others UNKNOWN. Not commit dates. |
| Not delivered | Documents 06-09, 11-19, 22-25, 27-32, 34 (and 35 SOURCES); the 2026-10 ecosystem study was not reviewed |
| Relation to the repository | The relation to the later E4-D "Foundation" scope is documented only in assessment text (Addendum A section A.2 item 5: the E4-D pivot froze the design as schema because no qualified observation source existed); no contemporary in-tree document linked the two. Document 26's title names an Aegis integration contract; **no code-level integration exists**: the Aegis tree has an interface (`ModelIntelligenceSource`) with no AMI implementation, and the AMI tree contains no code touching Aegis (Joint assessment section 4.6). |

Sources: private archive source index and redaction notes; Blueprint v2.1 section 1.3 (document list and PROPOSED classification); Addendum A; Joint assessment section 4.6.

## 9. Work-package glossary

| Label | One-line meaning | Evidence location (in `origin/main` unless noted) |
|---|---|---|
| S1 / S2 | Private bootstrap (S1) and canonical JSON Schema package, 9 objects (S2) | `docs/S1_S2_IMPLEMENTATION_REPORT.md` |
| C1 | Migration of legacy 38/52-model snapshots to canonical objects (1.0.0) | `docs/c1-evidence/`, `fixtures/legacy-migration/` |
| F1 / F1A | Contract-gap dispositions (F1, read-only); ratified 1.1.0 amendment and C1 rerun (F1A) | `docs/f1-evidence/`, `docs/f1a-evidence/`, `fixtures/legacy-migration-v1.1.0/` |
| F2 / F2A | Mapping/benchmark-semantics review (F2, read-only); mapping ratification and `ROUTING_ACTIVE` audit (F2A) | `docs/f2-evidence/`, `docs/f2a-evidence/` |
| G3 | Activation-semantics terminology amendment (`ROUTING_ACTIVE` operational, count zero) | `docs/g3-evidence/` |
| P2 | Minimal OpenRouter ingestion | `docs/p2-evidence/`, `src/ingest/openrouter.py` |
| N1 / N1A / N1C / N1E | OpenRouter source-shape verification; adapter corrective; source-sufficiency and V0 strategy; source-expansion decision (pilot MR-C01) | `docs/n1-evidence/`, `n1a-evidence/`, `n1c-evidence/`, `n1e-evidence/` |
| E4 / E4-D | SWE-Bench Pro validity/source review (ADVISORY_ONLY); Foundation-scope direction adjustment | `docs/e4-evidence/`, `docs/e4d-evidence/` |
| D1 / D1-V / D1-A | Foundation implementation; independent acceptance review; acceptance closure | `docs/d1-evidence/`, `d1v-evidence/`, `d1a-evidence/` |
| H1 / H1-V | Root baseline commit report; independent root-baseline verification (PASS WITH FINDINGS) | `docs/h1-evidence/`, `docs/h1v-evidence/` |
| V1-H (+ V1-H-V, V1-H-A) | Hardening of the 3 D1-V findings; independent verification; acceptance closure | `docs/v1h-evidence/`, `docs/v1hv-evidence/`, `docs/v1ha-evidence/` |
| C3-E | Scope decision for the post-root evidence commit (PASS WITH AMENDMENTS) | `docs/c3e-evidence/` |
| E-SANITIZE | Sanitization of one personal-data class in two H1-V files; checksum repair; final manifest | `docs/esanitize-evidence/` |
| AUTO-01 | Bounded production snapshot automation for the Codex Radar adapter (fixture mode default; fail-closed) | `docs/auto-01/`, `.github/workflows/auto-01-snapshot.yml`, `scripts/auto01_snapshot.py` |
| OFF-01 / OFF-02 / OFF-03 | Bounded official-source adapters: Aider Polyglot / Artificial Analysis / SWE-bench leaderboard | `src/ingest/aider_polyglot.py`, `artificial_analysis.py`, `swe_bench.py`; `scripts/off0N_*.py`; no dedicated evidence directory |
| AO-0 .. AO-11 | AUTO-ONBOARD-1 steps (section 6) | `docs/auto-onboard/`, `tests/test_ao*.py` |
| RB-1 .. RB-4 | ReviewBench private source-quality pilot (RB-4 G0-C1 unmerged) | `docs/reviewbench/`; RB-4 on `origin/reviewbench/rb4-g0-c1` |
| XP2-01 | Corrective finding X-P2-01: truthful Aegis disclosure in publicization evidence | `tests/test_xp2_01_aegis_disclosure.py`, `docs/publication-evidence/` |
| Others seen in commit subjects | TEMP-3 temporal comparability; JSON-3 stored-state check | commit subjects `040e248`, `bc47860`, `33513df` |

Sources: the evidence directories and files named in the table; `git log` subjects for AUTO-01/OFF/TEMP/JSON labels; `docs/README.md` (describes `docs/*-evidence/` as "historical review-process records").

## 10. Pushed history and commit metadata (private development repository)

- The pushed AMI history on the private repository's `origin` was preserved there as is. It contains commits with tool-generated message trailers, two commits (`f7a3e86`, `dd31f98`, 2026-09-14) authored under an AI coding-tool identity, and two under `github-actions[bot]`; a per-commit inventory is held in the private audit output, not repeated here. (By contrast, this public archive uses a clean rebuilt Git history authored solely under `NovumOrbis`; see [`../CURATION-2026-11.md`](../CURATION-2026-11.md).)
- Remote branches in the private clone (`git branch -r`): `main` (`3bb2440`); `auto-onboard/v3` (`8542d24`, in main); `prepublic/polish` (`1cbc2f3`, 2026-09-14, in main); `reviewbench/rb1` (`a367984`), `rb2` (`f528365`), `rb3` (`3bb2440`) all in main; `reviewbench/rb4-g0-c1` (`954a8e6`, 2026-10-14, **not** in main); and a tool-generated corrective branch (`dd31f98`, in main).
- **Branch refs removed in the 2026-10-31 private-repo cleanup:** `prepublic/polish` (`1cbc2f3a6`), the tool-generated corrective branch (`dd31f983e`), `reviewbench/rb1` (`a367984fa`), `reviewbench/rb2` (`f5283653b`), `reviewbench/rb3` (`3bb244020`) and the documentation-integration branch `prepublish/2026-10-docs`. Each head was verified to be an ancestor of `main` before removal; the commits remained reachable from `main` in that private repository.

Sources: `git log origin/main --format=%B`, `git branch -r`, `git merge-base --is-ancestor` in the AMI clone; Blueprint v2 section 1.2.

## 11. Corrections to earlier working notes

| Earlier statement | Verified fact |
|---|---|
| Base commit `a6c7b3b` of the 2026-08-16 integration review "is not on GitHub" | `a6c7b3b` is on `origin/main`; the reviewed uncommitted candidate became `ff8e0fa` (tree match) |
| GitHub root commit (H1) is later than 2026-08-16 | The root commit `967357e` is dated 2026-08-11; `a6c7b3b` and `ff8e0fa` are descendants. The first GitHub push date is UNKNOWN |
| `reference@v2.2` is the current public consumer (README) | By the consumer's own logic it fails closed from 2026-10-17 (B3); V3 is produced daily but unreleased |

Sources: as in sections 2 and 6.
