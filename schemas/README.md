# Schema index

New canonical objects use schema version `1.2.0` and reject undocumented properties.
The validator deliberately continues to read accepted `1.1.0` objects so the 1.2.0
migration is additive. Legacy `Observation.as_of`, `invocation_profile.harness`,
`invocation_profile.harness_version`, and `benchmark.harness` are preserved and are
not reinterpreted as 1.2.0 canonical authorities.

F1A amendment: an aggregator `SurfaceEntry` may have `serving_route: null` when the
aggregator surface is known but its underlying provider/route is not evidenced. When a
route is present, it still requires both `provider` and `route_id`. No provider or route
may be inferred from an aggregator model ID. Existing 1.0.0 objects retain their meaning;
the amendment is a backward-compatible minor contract evolution.
The V0 objects are:

1. `model_record.schema.json` — `ModelRecord`
2. `surface_entry.schema.json` — `SurfaceEntry`
3. `observation.schema.json` — `Observation`
4. `benchmark_semantics.schema.json` — `BenchmarkSemantics`
5. `mapping_rule.schema.json` — `MappingRule`
6. `capability_evidence.schema.json` — `CapabilityEvidence`
7. `conflict.schema.json` — `Conflict`
8. `unresolved_identity.schema.json` — `UnresolvedIdentity`
9. `weight_record.schema.json` — `WeightRecord`
10. `pending_evidence.schema.json` — `PendingEvidence`

The Agent Stack, immutable snapshot manifest, stable channel pointer, and cross-cutting
Provenance record are supporting contract schemas required by the same S2 package; they
are not additional canonical objects. `common.schema.json` contains only shared
definitions.

## Deliberately non-schema invariants

JSON Schema validates shape and local values. The validator/lint layer documents and
checks the cross-record or semantic rules that shape alone cannot express:

- `model_key` is the only cross-record join key; display names, labels, and unresolved
  external strings never join.
- `heuristic` aliases are quarantined and cannot support routing-active evidence.
- `surface_id` and serving routes remain scoped to their surface; availability is per
  surface and missing evidence is `unknown`.
- `verified_callable` requires direct session evidence and is never set by ingestion.
- scaffold-sensitive observations need a benchmark harness or quarantine.
- mappings cannot target a capability in the benchmark's `does_not_measure` list.
- evidence classes have no global ordering; Agent Stacks are not evidence.
- snapshots are immutable artifacts selected through a pointer and digest; digest
  integrity is not publisher authenticity.
- schema version, mapping version, snapshot identity, rights, and provenance are never
  inferred from a repository HEAD.
- `Observation.harness_ref` is the sole canonical harness identity for 1.2.0 queries;
  legacy harness fields are migration fallbacks only. If a canonical and legacy harness
  identity are both populated, they must agree.
- `PendingEvidence` never contains `subject.model_key`; accepted, versioned alias
  mappings may be applied deterministically during snapshot generation, but automation
  cannot create a new identity mapping.
- `temporal.aggregate_as_of` is source time or null. `fetched_at` is acquisition time
  and is never copied into aggregate source time.
- `Observation.source` is the label the producing path gave a result. It is not the
  identity of the acquisition source: that is `Provenance.source_id`, reached through
  `provenance_ref`, and a snapshot counts its sources from there. Adapters write the
  label as the source id, as `<source id>/<benchmark>`, or, for a promoted pending row,
  as `pending-promotion/<source label>`, so the two values are not required to be equal
  and snapshot validation does not compare them. The public projection is narrower: it
  accepts only observations whose label is the Aider source id. The like-for-like
  comparison of two observations reads the label, not the provenance record. A consumer
  that needs the origin of a result reads the provenance record.
