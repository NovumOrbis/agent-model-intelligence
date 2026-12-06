# Foundation operations

The host binds `FoundationSkill` to one validated `FoundationQueryCore`. The
Skill may forward these factual operations when intent is unambiguous:

| Request intent | Operation | Arguments |
| --- | --- | --- |
| List exact model records | `models.list` | `{}` |
| Show one canonical identity | `models.show` | `{"model_key": "..."}` |
| Compare exact model keys factually | `models.compare` | `{"model_keys": ["...", "..."]}` |
| List raw observations | `observations.list` | Exact filters only |
| Show one observation | `observations.show` | `{"obs_id": "..."}` |
| List unresolved evidence | `pending_evidence.list` | Exact filters only |
| Show unresolved evidence | `pending_evidence.show` | `{"pending_id": "..."}` |
| Inspect provenance | `provenance` | Optional `provenance_ref` |
| Inspect unresolved identities | `unresolved` | Optional `seen_as` |
| Inspect snapshot metadata | `snapshot.info` | `{}` |
| Inspect source-reported time/status | `freshness` | `{}` |

The shared core also retains its existing factual `conflicts` and `explain`
compatibility operations. Do not add semantic operations or reinterpret a core
result. `models.compare` reports factual alignment only; it never reports a
winner, score, recommendation, or task fit.

An absent or ambiguous canonical identity must not be resolved by display name.
Use `models.list` or request the exact `model_key`. Free-text advice such as
“which model is best?” must reach the deterministic unsupported Foundation
boundary.
