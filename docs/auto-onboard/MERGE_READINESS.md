# AUTO-ONBOARD-1 — merge readiness and consumer migration

> **Archival note (November 2026).** Historical pre-merge impact note written on 27 September 2026 in the private development repository. As traced in [`../preserve/STATUS-2026-10.md`](../preserve/STATUS-2026-10.md) and [`../preserve/ERRATA-2026-10.md`](../preserve/ERRATA-2026-10.md), the V3 commits subsequently landed linearly on `main` on 2026-09-27, no `v3` consumer tag was ever authorized (`TAG_CREATION_AUTHORIZED=NO`), Public Reference V2 was retired in November 2026, and AMI development paused on 31 October 2026. Preserved as historical engineering context, **not** as a pending migration or release plan; see [`../../SECURITY.md`](../../SECURITY.md#known-boundaries-of-the-frozen-code) before reusing any V3 code.

Merge is **not authorized** by the implementation authorization. This note records what a future, separately
authorized merge of `auto-onboard/v3` into `main` changes for existing consumers, so the decision is explicit.

## Consequence for `reference@v2.2` consumers (accepted in the R2/R3 plan; disclosed here)

The V2 producer-trust manifest (`reference/producer-trust-v2.json`, carried inside the `v2.2` tag) pins the exact
`scripts/`, `src/`, `schemas/` and `public/` trees. AUTO-ONBOARD-1 adds code, schemas and policy to those trees:

- The four trees differ at the candidate head. `tests/test_ao11_audit_regressions.py` asserts this explicitly. The V2 manifest itself is unchanged and is verified against the frozen baseline commit.
- After a merge, every new run of the unchanged V2 workflow `.github/workflows/daily-source-refresh.yml` is **untrusted** for `reference@v2.2`.
- The v2.2 consumer scans only the **20** most recent completed V2 runs. It keeps serving the last pre-merge trusted artifact, which gets staler every day. Once 20 post-merge runs exist, it fails closed ("No usable successful AMI Public Reference V2 artifact …").
- In effect, a merge starts the **end-of-life** of the V2 consumer stream about 20 days later. This is the one-time trust rebind the plan accepted (`PRODUCER_TRUST_REBIND_REQUIRED=YES`). Routine future models never rebind again.

Migration path: consumers switch to the V3 action `reference/v3`, pinned to the audited commit and, after
separately authorized tagging, to `v3` (`reference_version` `3.0.0`).

## HUMAN MERGE-TIME DECISION (required, not taken by the implementation)

1. **Acknowledge the V2 end-of-life window** described above.
2. **The V2 daily workflow** (`daily-source-refresh.yml`) has two options:
   - Retire it at merge, e.g. remove the schedule in a separate reviewed commit. Its post-merge artifacts can no longer be trusted by v2.2, so running it only produces stale-untrusted output.
   - Keep it running for the transition window.

   The implementation left the file byte-identical; changing it is a V2-frozen-surface decision.
3. **Genesis window.** `policy/activation-v1.json` authorizes bootstrap only between `2026-09-27T00:00:00Z` and `2026-12-31T23:59:59Z`, for trust id `ami-public-reference-v3-producer-trust-2026-09-27`. A later first production run is blocked. Extending the window is a trusted policy change and requires a trust rebind.
4. **Consumer tag.** Expected post-audit tag `v3`; `TAG_CREATION_AUTHORIZED=NO`.

## Residual risks (documented, not blocking)

- **Deleted run metadata.** If an administrator deletes all V3 run records *and* artifacts while the genesis window is open, a re-bootstrap can occur. It re-derives the same identities unless upstream history was also rewritten. This is bounded by the Git-pinned window.
- **Upstream history rewrite with valid state.** The source is marked failed and alerted. Previously published identities remain; their evidence is re-verified by blob SHA.
- **Operational cost of trust pinning.** Any later code or policy edit (exceptions, catch-up, license approvals, new sources) needs a manifest rebind, a consumer patch tag and at most one predecessor entry. Routine models need none of these.
- **Unpinned dependency download.** `pip install -e .` fetches PyYAML without hash pinning, following the existing V2 workflow pattern.
