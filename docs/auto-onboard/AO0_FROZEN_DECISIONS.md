# AUTO-ONBOARD-1 — AO-0 frozen decisions

> **Archival note (November 2026).** Historical decision record written on 27 September 2026 in the private development repository (`main` head `1cbc2f3a...`, branch `auto-onboard/v3`, `Visibility | PRIVATE`). Preserved as evidence of how Public Reference V3 identifier discovery was scoped (`model_id`, `vendor_identity` and `vendor_api_surface_identity` only — never capabilities or operational specs). Historical implementation approval (`HD_1`–`HD_4`) is **not** current production or release authorization: in this public archive V2 was retired and omitted, V3's `schedule` trigger was removed, `reference/v3` was never released, and `data/public-registry/` holds the 12-model subset ([`../CURATION-2026-11.md`](../CURATION-2026-11.md), [`../../SECURITY.md`](../../SECURITY.md)).

This record freezes the reviewed AUTO-ONBOARD-1 architecture (R1 → R2 → R3) for
implementation on branch `auto-onboard/v3`. Machine-readable baseline evidence
is in [`AO0_BASELINE.json`](AO0_BASELINE.json).

## Starting baseline (VERIFIED)

| Fact | Value |
|---|---|
| `main` head | `1cbc2f3a632508ca7daf80f057518bd18bda69a5` |
| `main` tree | `c52de55ffbb9c78478d1965a80367b40185b8bdd` |
| Visibility | PRIVATE |
| Baseline drift | NO |

## Human decisions (final)

```
HD_1=APPROVED_NARROW_SOURCE_POLICY
HD_2=APPROVED_EXACT_MATCH_ONLY
HD_3=APPROVED_NO_AUTO_INTELLIGENCE_PROMOTION
HD_4=APPROVED_REVIEWED_CATCHUP_PLUS_FUTURE_AUTO
```

## HD-1 source scope

| Source | Repository | Approved path | License |
|---|---|---|---|
| `openai-python-sdk` | `openai/openai-python` (id 307213173) | `src/openai/types/shared/chat_model.py` (`ChatModel`) | Apache-2.0 |
| `anthropic-sdk-python` | `anthropics/anthropic-sdk-python` (id 590187800) | `src/anthropic/types/model.py` (`Model`) | MIT |

Automated rights cover only three fact classes:
- exact model identifier;
- vendor identity;
- vendor API surface identity.

Nothing else is inferred: no capabilities, pricing, context window, release date, lifecycle, family, open-weight status, or ranking/recommendation/routing suitability.

## Baseline cut (VERIFIED, 2026-09-27)

| Source | Baseline commit | Last approved-path commit | Path blob | LICENSE blob | Baseline IDs | Historical IDs |
|---|---|---|---|---|---|---|
| openai-python-sdk | `43443d14c5ab8b9bc9d7aaf31263351f071afca2` | `455ce1b5da067e5d7631c86a571ca3b0d03b65cd` | `dac8f9e940958e5634fbbe1072cfedc752d882aa` | `cbb5bb26e40dd13a02c7874298f70b9d68bab57e` | 88 | 95 |
| anthropic-sdk-python | `4421d56a4dd23550c7097c9b7ab5668bd11e09c4` | `b5cc70071a60def1d2e93f3634d1a595919007c8` | `00b33d38864e9c44a377c36f9ddf61e4f5fc97db` | `ac71a66cf790ec2b4cc699891aed7671a6233dd7` | 18 | 40 |

**How the historical ID set is built.** It is the union of every identifier ever present in the approved path. It also covers the declared predecessor paths:
- `src/openai/types/chat_model.py`, from before the 2025-03 move;
- `src/anthropic/types/model_param.py`.

All 21 + 16 and 28 + 28 historical blobs parsed. Over-inclusion is safe, because it can only defer more identifiers.

## HD-4 classification (deterministic, content-based)

```
seed vendor_api surface_id exact (same vendor)      → SEED_IDENTITY
∈ historical_id_set ∧ ∈ catch-up                     → REVIEWED_CATCHUP_IDENTITY
∈ historical_id_set ∧ ∉ catch-up                     → DEFERRED_HISTORICAL (count only)
∉ historical_id_set (first seen after baseline)      → FUTURE_POST_BASELINE_IDENTITY
```

The catch-up set is exact and frozen:
- OpenAI: `gpt-6-astra`, `gpt-6-sol`, `gpt-6-luna`.
- Anthropic: `claude-opus-5-5`, `claude-fable-5-1`, `claude-mythos-5-1`.

All six are present in the baseline blob and none is seed-bound. Every other pre-baseline unseeded ID is `DEFERRED_HISTORICAL`, including `gpt-5.5-2026-04-23`, `gpt-audio-mini`, `gpt-audio-mini-2025-12-15`, `claude-mythos-preview` and `claude-opus-4-5`. The forecast is 67 OpenAI and 4 Anthropic deferred IDs.

## Bootstrap generation

- **Generation id:** `ao1-gen-1`.
- **Initial producer trust id:** `ami-public-reference-v3-producer-trust-2026-09-27`.
- **Genesis window:** `2026-09-27T00:00:00Z` … `2026-12-31T23:59:59Z`.

If activation happens after the window closes, the activation policy needs a trusted update and a trust rebind. That is a deliberate human step, never a silent reset.

## Implementation layout decisions

- **Producer.** The V3 producer is a **new** workflow, `.github/workflows/public-reference-v3.yml`. The V2 producer `daily-source-refresh.yml` and every V2 module stay byte-identical. The V2 consumer (`reference/action.yml`, `discover.js`, `validate_reference.py`, `producer-trust-v2.json`) is frozen.
- **Consumer.** The V3 consumer is added at `reference/v3/`. Its trust manifest is `reference/producer-trust-v3.json`.
- **Policy.** Git-bound AUTO-ONBOARD policy lives in a new trusted tree, `policy/`.
- **Evidence.** New evidence lives only under `docs/auto-onboard/`. Existing `docs/publication-evidence/**` is not modified.
