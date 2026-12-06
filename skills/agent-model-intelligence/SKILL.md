---
name: agent-model-intelligence
description: Query validated AMI Foundation snapshots for factual model identity, benchmark observations, factual comparability, provenance, freshness, unresolved identities, and PendingEvidence. Use when a harness or agent needs evidence-grounded information from a locally bound AMI snapshot. Never use for ranking, recommendations, task-fit, routing, capability scoring, or live source acquisition.
---

# Agent Model Intelligence

Use the host-provided, validated AMI Foundation snapshot as the only source of
facts. Translate an unambiguous request into a supported Foundation operation;
preserve exact `model_key` identity, snapshot context, provenance, and
`UNKNOWN` values. Ask for an exact canonical key or list models when identity is
ambiguous. Return the Foundation unsupported/insufficiency boundary for advice,
ranking, routing, or task-fit requests.

The Skill is a thin, frozen in-process client preserved as part of the paused
AMI research archive (no live service, background refresh, or ongoing snapshot
publication is implied). It does not select snapshots, browse, call source
adapters, acquire live data, infer mappings, score, rank, recommend, or maintain
a data store. PendingEvidence stays separate from canonical observations and
never receives an invented `model_key`.

For the compact operation and request mapping, read [operations](references/operations.md).
For host snapshot selectors and fail-closed binding, read
[snapshot binding](references/snapshot-binding.md). For the semantic and
security boundary, read [semantic boundary](references/semantic-boundary.md).
