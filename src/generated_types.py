"""Static Python type projection for the V0 schema objects.

This file intentionally contains no behavior or product logic. The JSON Schemas remain
authoritative; these TypedDicts give later packages a dependency-free type surface.
"""

from typing import Literal, NotRequired, TypedDict


SchemaVersion = Literal["1.1.0", "1.2.0"]
ModelKey = str
Capability = str
Number = int | float
TaskIdentityState = Literal["canonical", "source_local", "unknown"]
AggregationKind = Literal[
    "single", "rolling_count", "rolling_time", "cumulative", "benchmark_aggregate", "task_aggregate", "source_defined"
]
WindowUnit = Literal[
    "task", "tasks", "run", "runs", "event", "events", "second", "seconds",
    "minute", "minutes", "hour", "hours", "day", "days",
]
MetricKind = Literal[
    "pass_rate", "exact_match", "accuracy", "f1", "score", "completion_rate",
    "elo", "index", "cost_per_task", "latency_s", "throughput", "source_defined",
]
Acquisition = Literal["INGESTED", "CURATED", "SESSION_VERIFIED"]
MappingBasis = Literal["exact_id", "vendor_declared", "curated", "heuristic"]


class Release(TypedDict):
    tag: str
    basis: Literal["vendor_disclosed", "first_seen"]


class SurfaceRef(TypedDict):
    surface_kind: str
    surface: str


class ServingRoute(TypedDict):
    provider: str
    route_id: str


class Alias(TypedDict):
    source: str
    id: str
    mapping_basis: Literal["exact_id", "vendor_declared", "curated", "heuristic"]
    confidence: Literal["HIGH", "MEDIUM", "LOW", "UNKNOWN"]


class SurfaceEntry(TypedDict):
    schema_version: SchemaVersion
    surface_kind: str
    surface: str
    surface_id: str | None
    label: str | None
    availability: Literal["verified_callable", "claimed_available", "claimed_deprecated", "unavailable", "unknown"]
    serving_route: ServingRoute | None
    pricing: dict[str, object] | None
    context_tokens: int | None
    lifecycle: list[dict[str, object]]
    provenance_ref: str
    note: NotRequired[str | None]


class ModelRecord(TypedDict):
    schema_version: SchemaVersion
    model_key: ModelKey
    display_name: str
    vendor: str
    family: str
    release: NotRequired[Release]
    record_state: Literal["DISCOVERED", "INTELLIGENCE_SUPPORTED"]
    aliases: list[Alias]
    surfaces: list[SurfaceEntry]
    declared: NotRequired[dict[str, object]]
    open_weights: bool
    weight_view: str | None
    editorial_note: NotRequired[str | None]


class InvocationProfile(TypedDict):
    reasoning_config: str
    harness: str
    harness_version: str | None
    effort_label: NotRequired[str | None]
    provider_ref: NotRequired[str | None]


class HarnessRef(TypedDict):
    harness_id: str | None
    harness_version: str | None
    source_label: str | None


class TaskRef(TypedDict):
    task_id: str | None
    identity_state: TaskIdentityState
    revision: str | None


class Aggregation(TypedDict):
    kind: AggregationKind
    window_size: int | None
    window_unit: WindowUnit | None
    population_n: int | None


class Temporal(TypedDict):
    aggregate_as_of: str | None
    observed_at: str | None
    window_start: str | None
    window_end: str | None


class ObservationSubject(TypedDict):
    model_key: ModelKey
    release: str | None
    surface_ref: SurfaceRef | None
    identity_confidence: Literal["HIGH", "MEDIUM", "LOW", "UNKNOWN"]


class BenchmarkV11(TypedDict):
    id: str
    version: str
    harness: str | None
    policy_version: NotRequired[str | None]
    source_label: NotRequired[str | None]


class BenchmarkV12(TypedDict):
    id: str
    version: str
    policy_version: str | None
    source_label: str | None
    # ObservationV12 keeps this legacy compatibility field required, while
    # allowing the source to report it as explicitly unknown.
    harness: str | None


class MetricV11(TypedDict):
    kind: MetricKind
    value: Number
    unit: str
    n: int | None
    stddev: Number | None
    source_label: NotRequired[str | None]


class MetricV12(TypedDict):
    kind: MetricKind
    value: Number
    unit: str
    n: int | None
    stddev: Number | None
    source_label: str | None


class ObservationV11(TypedDict):
    schema_version: Literal["1.1.0"]
    obs_id: str
    subject: ObservationSubject
    invocation_profile: InvocationProfile
    source: str
    benchmark: BenchmarkV11
    metric: MetricV11
    as_of: str
    fetched_at: str
    attribution: str
    provenance_ref: str


class ObservationV12(TypedDict):
    schema_version: Literal["1.2.0"]
    obs_id: str
    subject: ObservationSubject
    invocation_profile: InvocationProfile
    harness_ref: HarnessRef
    task_ref: TaskRef | None
    source: str
    benchmark: BenchmarkV12
    metric: MetricV12
    aggregation: Aggregation
    temporal: Temporal
    as_of: str | None
    fetched_at: str
    attribution: str
    provenance_ref: str


Observation = ObservationV11 | ObservationV12


class BenchmarkSemantics(TypedDict):
    schema_version: SchemaVersion
    benchmark_id: str
    metric_kind: str
    population: str
    comparability: str
    harness_sensitivity: str
    does_measure: list[Capability]
    does_not_measure: list[Capability]


class MappingRule(TypedDict):
    schema_version: SchemaVersion
    mapping_version: str
    benchmark_id: str
    benchmark_version_range: str
    capability: Capability
    evidence_strength: Literal["strong", "moderate", "weak"]
    direction: Literal["higher_is_better", "lower_is_better", "ordinal"]
    tiering: dict[str, str]
    notes: str


class CapabilityEvidence(TypedDict):
    schema_version: SchemaVersion
    model_key: ModelKey
    capability: Capability
    tier: Literal["VERY_STRONG", "STRONG", "MODERATE", "WEAK", "VERY_WEAK", "UNKNOWN"]
    basis: Literal["MEASURED", "INFERRED", "CLAIMED"]
    confidence: Literal["HIGH", "MEDIUM", "LOW", "NONE"]
    freshness: Literal["FRESH", "AGING", "STALE", "UNKNOWN"]
    activation: Literal["ROUTING_ACTIVE", "DEFINED", "UNKNOWN", "NOT_APPLICABLE"]
    evidence_refs: list[str]
    conflict_refs: list[str]


class ConflictPosition(TypedDict):
    source: str
    says: str
    as_of: str


class Conflict(TypedDict):
    schema_version: SchemaVersion
    id: str
    claim_type: str
    model_key: ModelKey
    surface: str
    positions: list[ConflictPosition]
    resolution: Literal["unresolved", "resolved"]
    authoritative_source: str | None
    note: str


class UnresolvedIdentity(TypedDict):
    schema_version: SchemaVersion
    seen_as: str
    surface: str
    appeared_in: str
    note: str


class PendingBenchmarkV12(TypedDict):
    id: str
    version: str
    policy_version: str | None
    source_label: str | None
    # PendingEvidence preserves the source field when present, but its schema
    # does not require it because unresolved evidence may omit it.
    harness: NotRequired[str | None]


class PendingEvidenceV12(TypedDict):
    schema_version: Literal["1.2.0"]
    pending_id: str
    source_identity_label: str
    source_id: str
    task_ref: TaskRef | None
    harness_ref: HarnessRef
    invocation_profile: InvocationProfile
    benchmark: PendingBenchmarkV12
    metric: MetricV12
    aggregation: Aggregation
    temporal: Temporal
    as_of: str | None
    fetched_at: str
    attribution: str
    provenance_ref: str


PendingEvidence = PendingEvidenceV12


class ProvenanceV11(TypedDict):
    schema_version: Literal["1.1.0"]
    provenance_ref: str
    source_id: str
    source_tier: int
    endpoint: str | None
    as_of: str
    fetched_at: str
    acquisition: Acquisition
    source_identity_seen: str
    resolved_to: str | None
    mapping_basis: MappingBasis
    attribution: str
    rights_ref: str
    payload_sha256: NotRequired[str]
    adapter_version: NotRequired[str]
    source_schema_fingerprint: NotRequired[str]
    source_snapshot_id: NotRequired[str | None]


class ProvenanceV12(TypedDict):
    schema_version: Literal["1.2.0"]
    provenance_ref: str
    source_id: str
    source_tier: int
    endpoint: str | None
    as_of: str | None
    fetched_at: str
    acquisition: Acquisition
    source_identity_seen: str
    resolved_to: str | None
    mapping_basis: MappingBasis
    attribution: str
    rights_ref: str
    payload_sha256: NotRequired[str]
    adapter_version: NotRequired[str]
    source_schema_fingerprint: NotRequired[str]
    source_snapshot_id: NotRequired[str | None]


Provenance = ProvenanceV11 | ProvenanceV12


class SnapshotSourceV11(TypedDict):
    source_id: str
    as_of: str
    status: Literal["ok", "partial", "failed", "stale_carried"]
    attribution: str
    rights_ref: str


class SnapshotSourceV12(TypedDict):
    source_id: str
    as_of: str | None
    status: Literal["ok", "partial", "failed", "stale_carried"]
    attribution: str
    rights_ref: str
    adapter_version: str
    payload_digest: str | None
    record_count: int
    pending_count: int


class SnapshotCountsV11(TypedDict):
    models: int
    supported: int
    surfaces: int
    observations: int
    conflicts: int
    unresolved: int


class SnapshotCountsV12(TypedDict):
    models: int
    supported: int
    surfaces: int
    observations: int
    conflicts: int
    unresolved: int
    pending: int


class SnapshotManifestV11(TypedDict):
    snapshot_id: str
    content_digest: str
    commit_sha: str | None
    schema_version: Literal["1.1.0"]
    mapping_version: str
    generated_at: str
    sources: list[SnapshotSourceV11]
    counts: SnapshotCountsV11
    prev_snapshot_id: str | None


class SnapshotManifestV12(TypedDict):
    snapshot_id: str
    content_digest: str
    commit_sha: str | None
    schema_version: Literal["1.2.0"]
    mapping_version: str
    generated_at: str
    sources: list[SnapshotSourceV12]
    counts: SnapshotCountsV12
    prev_snapshot_id: str | None


SnapshotManifest = SnapshotManifestV11 | SnapshotManifestV12


class WeightRecord(TypedDict):
    schema_version: SchemaVersion
    model_key: ModelKey
    license: str
    weights_available: bool
    repo: str | None
    params: str | None
    provenance_ref: str
