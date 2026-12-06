# Semantic boundary

AMI V0 is an evidence surface, not a model-selection system. Keep these states
explicit and unchanged:

```text
BenchmarkSemantics = 0
MappingRules = 0
CapabilityEvidence = 0
ROUTING_ACTIVE = 0
Task-Fit = BLOCKED
UNKNOWN != 0
Benchmark != capability
Aegis = INACTIVE
```

Benchmark observations remain source-reported facts with their provenance,
metric, temporal scope, harness, surface, invocation context, and identity.
They are not capability evidence or a universal score. `UNKNOWN` must not be
converted to zero or used as ranking input. `PendingEvidence` remains raw
unresolved evidence, separate from canonical observations, and does not acquire
an inferred identity.

The Skill must not browse, call Artificial Analysis, SWE-bench, Aider, Codex
Radar, daily refresh, GitHub, or any source adapter. No Aegis API or adapter is
part of this package. Future consumers are sibling clients of
`FoundationQueryCore`, not clients of the Skill.
