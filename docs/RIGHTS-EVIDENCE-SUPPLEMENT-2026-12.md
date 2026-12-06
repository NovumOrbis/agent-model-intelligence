# Supplementary rights evidence (December 2026)

This page adds evidence gathered in December 2026, during the final publication review. It does not change the rights grants or the ratification dossier in `data/public-registry/`, which stay exactly as they were reviewed on 8 September 2026. Nothing here is legal advice.

## Pinned revisions of three model cards

The grants for three surface identifiers cite Hugging Face model cards by their live URL. The original review of 8 September 2026 did not record a revision hash, so the bytes it read cannot be recovered. The revisions below were found afterwards and read on 6 December 2026. They are **supplementary evidence**: they show that a fixed revision of each card states the licence the grant relies on. They are not a record of what the original review fetched.

| Surface identifier | Pinned model card | Licence in the card's metadata | Identifier in the card text |
|---|---|---|---|
| `OpenHands/openhands-lm-32b-v0.1` | [revision `2487b7e7003291267c8843cfdace9944e545134c`](https://huggingface.co/OpenHands/openhands-lm-32b-v0.1/blob/2487b7e7003291267c8843cfdace9944e545134c/README.md) | `mit` | The text names the model only inside a link under the `all-hands/` namespace; the identifier with the `OpenHands/` namespace is that of the repository the card belongs to |
| `Qwen/Qwen2.5-Coder-32B-Instruct` | [revision `381fc969f78efac66bc87ff7ddeadb7e73c218a7`](https://huggingface.co/Qwen/Qwen2.5-Coder-32B-Instruct/blob/381fc969f78efac66bc87ff7ddeadb7e73c218a7/README.md) | `apache-2.0` | Appears literally |
| `Qwen/Qwen3-32B` | [revision `9216db5781bf21249d130ec9da846c4624c16137`](https://huggingface.co/Qwen/Qwen3-32B/blob/9216db5781bf21249d130ec9da846c4624c16137/README.md) | `apache-2.0` | Appears literally |

Limits. The pages show these revisions as more than a year old but print no exact commit date, so their dates were not confirmed here; an independent review of 5 December 2026 reported them as the last revisions visible before 8 September 2026. Whether a licence tag on a model card is correct is a matter for the upstream publisher.

## Fixtures

- `fixtures/swe-bench/leaderboards.json` is synthetic. It keeps the upstream field names and one status string from the pinned upstream file; see [`../NOTICE`](../NOTICE). That the string occurs in the pinned upstream file was reported by the independent review of 5 December 2026; it is also the constant the adapter matches (`src/ingest/swe_bench.py`). An attempt on 6 December 2026 to confirm it by reading the file through a web fetch reached only the first part of the 7 MB file and neither confirmed nor refuted it.
- `fixtures/aider-polyglot/polyglot_leaderboard.yml` is a marked two-row excerpt of Aider's Apache-2.0 file.
- The fixture manifests under `fixtures/` are pinned by `reference/producer-trust-v3.json` and were left unchanged. The field `fixture_subset: true` in the SWE-bench manifest describes an earlier, private version of the file.

## SDK identifier baselines

`policy/sources/` keeps, for each of two vendor SDKs, a historical union of identifier strings: 95 for the OpenAI Python SDK and 40 for the Anthropic Python SDK. The baseline file at each pinned commit holds fewer, 88 and 18; the union adds identifiers from earlier versions of the approved path and its declared predecessor path ([auto-onboard/AO0_FROZEN_DECISIONS.md](auto-onboard/AO0_FROZEN_DECISIONS.md)). The licence of each SDK was checked at the pinned commit only, not across the earlier versions the union draws on.
