"""Foundation snapshot and factual query core.

Foundation is deliberately a Layer-1 evidence surface. It reads validated
1.1.0 and additive 1.2.0 objects, creates deterministic local snapshots, and exposes facts,
provenance, conflicts, unresolved identities, and raw observations. It does
not implement benchmark semantics, mapping, capability evidence, ranking, or
recommendation.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

from src.contract_validation import (
    stable_json as _stable_json,
    LocalSchemaValidator,
    canonicalize_pending_evidence,
    finite_numeric_findings,
    lint_execution_observation,
    lint_prohibited_fields,
    sorted_findings,
    strict_json_dumps,
    strict_json_loads,
)


SCHEMA_VERSION = "1.2.0"
CORE_VERSION = "foundation-core-0.1"
MAPPING_VERSION = "none"
SNAPSHOT_INTEGRITY_VERSION = "1"
FULL_INTEGRITY_CLASSIFICATION = "FULL_SNAPSHOT_INTEGRITY"
LEGACY_INTEGRITY_CLASSIFICATION = "LEGACY_CONTENT_DIGEST_ONLY"
SNAPSHOT_SCHEMA = "snapshot_manifest.schema.json"
POINTER_SCHEMA = "channel_pointer.schema.json"
OBJECT_SCHEMA = {
    "model_records": "model_record.schema.json",
    "observations": "observation.schema.json",
    "provenance": "provenance.schema.json",
    "conflicts": "conflict.schema.json",
    "unresolved_identities": "unresolved_identity.schema.json",
    "pending_evidence": "pending_evidence.schema.json",
}
OBJECT_DIRS = tuple(OBJECT_SCHEMA)
HISTORICAL_SNAPSHOT_OBJECT_DIRS = (
    "model_records",
    "observations",
    "provenance",
    "conflicts",
    "unresolved_identities",
)
FOUNDATION_ERROR_CODES = frozenset({
    "SNAPSHOT_NOT_FOUND", "SNAPSHOT_INVALID", "MODEL_NOT_FOUND", "IDENTITY_UNRESOLVED",
    "EVIDENCE_NOT_FOUND", "INSUFFICIENT_EVIDENCE", "UNSUPPORTED_FOUNDATION_OPERATION",
})
SUPPORTED_FOUNDATION_OPERATIONS = frozenset({
    "models.list", "models.show", "models.compare",
    "observations.list", "observations.show", "pending_evidence.list", "provenance", "conflicts", "unresolved", "explain",
    "pending_evidence.show", "snapshot.info", "freshness",
})


class FoundationError(Exception):
    """A deterministic Foundation storage or validation error."""

    def __init__(self, code: str, message: str):
        if code not in FOUNDATION_ERROR_CODES:
            raise ValueError(f"unsupported Foundation error code: {code}")
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


def _now_utc() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _ensure_datetime(value: str, label: str) -> str:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, TypeError, ValueError) as exc:
        raise FoundationError("SNAPSHOT_INVALID", f"{label} must be an ISO-8601 date-time") from exc
    if parsed.tzinfo is None:
        raise FoundationError("SNAPSHOT_INVALID", f"{label} must include a timezone")
    return value


def _read_json(path: Path) -> Any:
    try:
        return strict_json_loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        raise FoundationError("SNAPSHOT_INVALID", f"cannot read JSON: {path}") from exc


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # newline="\n" stops text mode from writing CRLF on Windows, so snapshot
    # and pointer files have the same bytes on every platform.
    path.write_text(_stable_json(value) + "\n", encoding="utf-8", newline="\n")


def _sorted_objects(objects: Mapping[str, Iterable[dict[str, Any]]]) -> dict[str, list[dict[str, Any]]]:
    keys = {
        "model_records": "model_key", "observations": "obs_id", "provenance": "provenance_ref", "conflicts": "id",
        "unresolved_identities": None, "pending_evidence": "pending_id",
    }
    result: dict[str, list[dict[str, Any]]] = {}
    for name in OBJECT_DIRS:
        values: list[dict[str, Any]] = []
        for item in objects.get(name, []):
            if not isinstance(item, dict):
                raise FoundationError("SNAPSHOT_INVALID", f"{name} entries must be objects")
            values.append(dict(item))
        finite_findings = finite_numeric_findings(values, name)
        if finite_findings:
            raise FoundationError(
                "SNAPSHOT_INVALID",
                "canonical input contains non-finite numbers: " + " | ".join(f.format() for f in finite_findings),
            )
        if name == "model_records":
            values = _coalesce_model_records(values)
        elif name == "pending_evidence":
            pending_canonicalization = canonicalize_pending_evidence(values)
            if pending_canonicalization.collisions:
                raise FoundationError(
                    "SNAPSHOT_INVALID",
                    "pending evidence identity collision: " + ", ".join(pending_canonicalization.collisions),
                )
            values = list(pending_canonicalization.records)
        key = keys[name]
        if key:
            try:
                values.sort(key=lambda item: item[key])
            except KeyError as exc:
                raise FoundationError("SNAPSHOT_INVALID", f"{name} entry is missing identity field {key}") from exc
        elif name == "unresolved_identities":
            try:
                values.sort(key=lambda item: (item["appeared_in"], item["surface"], item["seen_as"]))
            except KeyError as exc:
                raise FoundationError("SNAPSHOT_INVALID", f"{name} entry is missing unresolved identity fields") from exc
        result[name] = values
    return result


def _digest_payload(objects: Mapping[str, Any]) -> str:
    return "sha256:" + hashlib.sha256(_stable_json(objects).encode("utf-8")).hexdigest()


def _snapshot_integrity_material(manifest: Mapping[str, Any]) -> dict[str, Any]:
    """Return the exact non-recursive material ratified for DIGEST-2."""

    return {
        "snapshot_integrity_version": manifest["snapshot_integrity_version"],
        "content_digest": manifest["content_digest"],
        "commit_sha": manifest["commit_sha"],
        "schema_version": manifest["schema_version"],
        "mapping_version": manifest["mapping_version"],
        "generated_at": manifest["generated_at"],
        "sources": manifest["sources"],
        "counts": manifest["counts"],
        "prev_snapshot_id": manifest["prev_snapshot_id"],
    }


def _snapshot_digest_for_manifest(manifest: Mapping[str, Any]) -> str:
    return _digest_payload(_snapshot_integrity_material(manifest))


def _snapshot_id_for_digest(snapshot_digest: str) -> str:
    return "snapshot-v2-" + snapshot_digest.removeprefix("sha256:")


def _legacy_snapshot_id_for_content(content_digest: str) -> str:
    return "snapshot-" + content_digest.removeprefix("sha256:")[:16]


def _integrity_classification(manifest: Mapping[str, Any]) -> str:
    has_version = "snapshot_integrity_version" in manifest
    has_digest = "snapshot_digest" in manifest
    if not has_version and not has_digest:
        return LEGACY_INTEGRITY_CLASSIFICATION
    if has_version and has_digest and manifest.get("snapshot_integrity_version") == SNAPSHOT_INTEGRITY_VERSION:
        return FULL_INTEGRITY_CLASSIFICATION
    raise FoundationError(
        "SNAPSHOT_INVALID",
        "snapshot integrity format is partial, unknown, or contradictory",
    )


def _snapshot_digest_components(schema_version: str) -> tuple[str, ...]:
    """Return the explicit collection set for a snapshot's digest contract."""

    if schema_version == "1.1.0":
        return HISTORICAL_SNAPSHOT_OBJECT_DIRS
    if schema_version == "1.2.0":
        return OBJECT_DIRS
    raise FoundationError("SNAPSHOT_INVALID", f"unsupported snapshot schema version: {schema_version}")


def _snapshot_content_digest(objects: Mapping[str, Any], schema_version: str) -> str:
    components = _snapshot_digest_components(schema_version)
    return _digest_payload({name: objects.get(name, []) for name in components})


QUERY_TIME_FIELDS = ("aggregate_as_of", "observed_at", "window_start", "window_end")
INVOCATION_CONTEXT_FIELDS = ("reasoning_config", "harness", "harness_version", "effort_label", "provider_ref")
TEMPORAL_SCOPE_BY_AGGREGATION = {
    "single": "POINT",
    "rolling_count": "ROLLING_COUNT",
    "rolling_time": "ROLLING_TIME",
    "cumulative": "CUMULATIVE",
    "task_aggregate": "TASK",
    "benchmark_aggregate": "AGGREGATE_ONLY",
    "source_defined": "SOURCE_DEFINED",
}
TEMPORAL_MEASUREMENT_FIELDS = ("aggregate_as_of", "observed_at")
TEMPORAL_WINDOW_FIELDS = ("window_start", "window_end")


def _query_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed


def _canonical_harness(item: Mapping[str, Any]) -> dict[str, Any]:
    """Return canonical 1.2 harness identity without upgrading legacy fields."""

    harness_ref = item.get("harness_ref")
    if isinstance(harness_ref, dict):
        return {
            "harness_id": harness_ref.get("harness_id"),
            "harness_version": harness_ref.get("harness_version"),
        }
    invocation = item.get("invocation_profile")
    if isinstance(invocation, dict):
        return {
            "harness_id": invocation.get("harness"),
            "harness_version": invocation.get("harness_version"),
        }
    return {"harness_id": None, "harness_version": None}


def _observation_temporal_values(item: Mapping[str, Any]) -> list[tuple[str, datetime]]:
    temporal = item.get("temporal")
    values: list[tuple[str, datetime]] = []
    if isinstance(temporal, dict):
        for field in QUERY_TIME_FIELDS:
            parsed = _query_datetime(temporal.get(field))
            if parsed is not None:
                values.append((field, parsed))
        return values
    legacy = _query_datetime(item.get("as_of"))
    return [("as_of", legacy)] if legacy is not None else []


def _observation_temporal_scope(item: Mapping[str, Any]) -> str | None:
    if item.get("schema_version") == "1.1.0":
        return "LEGACY_AS_OF"
    return TEMPORAL_SCOPE_BY_AGGREGATION.get(_observation_aggregation(item).get("kind"))


def _observation_temporal_comparison_values(item: Mapping[str, Any]) -> dict[str, Any]:
    if item.get("schema_version") == "1.1.0":
        return {"as_of": item.get("as_of")}
    temporal = item.get("temporal")
    if not isinstance(temporal, dict):
        return {field: None for field in QUERY_TIME_FIELDS}
    return {field: temporal.get(field) for field in QUERY_TIME_FIELDS}


def _temporal_value_known(value: Any) -> bool:
    return _query_datetime(value) is not None


def _temporal_comparison_reasons(left: Mapping[str, Any], right: Mapping[str, Any]) -> list[str]:
    """Return fail-closed TEMP-3 reasons for a structurally paired observation."""

    left_scope = _observation_temporal_scope(left)
    right_scope = _observation_temporal_scope(right)
    if left_scope is None or right_scope is None:
        return ["TEMPORAL_BASIS_UNKNOWN"]
    if left_scope != right_scope:
        return ["TEMPORAL_SCOPE_MISMATCH"]
    if left_scope == "TASK" and any(
        _unknown_value(_observation_task_id(observation))
        for observation in (left, right)
    ):
        return ["TEMPORAL_BASIS_UNKNOWN"]
    if left_scope == "SOURCE_DEFINED":
        left_benchmark = _observation_benchmark(left)
        right_benchmark = _observation_benchmark(right)
        if _unknown_value(left.get("source")) or _unknown_value(right.get("source")):
            return ["TEMPORAL_BASIS_UNKNOWN"]
        if (
            left.get("source") != right.get("source")
            or left_benchmark != right_benchmark
        ):
            return ["TEMPORAL_SCOPE_MISMATCH"]
        if any(
            _unknown_value(left_benchmark.get(field)) or _unknown_value(right_benchmark.get(field))
            for field in ("id", "version")
        ):
            return ["TEMPORAL_BASIS_UNKNOWN"]

    left_values = _observation_temporal_comparison_values(left)
    right_values = _observation_temporal_comparison_values(right)
    if left_scope == "LEGACY_AS_OF":
        fields = ("as_of",)
        required_fields = fields
        measurement_fields = fields
    else:
        fields = QUERY_TIME_FIELDS
        measurement_fields = TEMPORAL_MEASUREMENT_FIELDS
        if left_scope in {"ROLLING_COUNT", "ROLLING_TIME"}:
            required_fields = TEMPORAL_WINDOW_FIELDS
        elif left_scope == "CUMULATIVE":
            required_fields = ("aggregate_as_of", "window_end")
        else:
            required_fields = ()

    reasons: list[str] = []

    def add(reason: str) -> None:
        if reason not in reasons:
            reasons.append(reason)

    if required_fields and any(
        not _temporal_value_known(values.get(field))
        for values in (left_values, right_values)
        for field in required_fields
    ):
        add("TEMPORAL_BASIS_UNKNOWN")
    if not required_fields and left_scope in {"POINT", "TASK", "AGGREGATE_ONLY", "SOURCE_DEFINED"} and any(
        not any(_temporal_value_known(values.get(field)) for field in TEMPORAL_MEASUREMENT_FIELDS)
        for values in (left_values, right_values)
    ):
        add("TEMPORAL_BASIS_UNKNOWN")

    for field in fields:
        left_value = left_values.get(field)
        right_value = right_values.get(field)
        left_known = _temporal_value_known(left_value)
        right_known = _temporal_value_known(right_value)
        if left_known and right_known:
            if left_value != right_value:
                add(
                    "TEMPORAL_MEASUREMENT_TIME_MISMATCH"
                    if field in measurement_fields
                    else "TEMPORAL_WINDOW_MISMATCH"
                )
        elif left_known != right_known:
            add("TEMPORAL_BASIS_UNKNOWN")

    return reasons


def _observation_benchmark(item: Mapping[str, Any]) -> dict[str, Any]:
    benchmark = item.get("benchmark")
    if not isinstance(benchmark, dict):
        return {"id": None, "version": None, "policy_version": None}
    return {
        "id": benchmark.get("id"),
        "version": benchmark.get("version"),
        "policy_version": benchmark.get("policy_version"),
    }


def _observation_task_id(item: Mapping[str, Any]) -> Any:
    task_ref = item.get("task_ref")
    return task_ref.get("task_id") if isinstance(task_ref, dict) else None


def _observation_aggregation(item: Mapping[str, Any]) -> dict[str, Any]:
    aggregation = item.get("aggregation")
    if isinstance(aggregation, dict):
        return {
            "kind": aggregation.get("kind"),
            "window_size": aggregation.get("window_size"),
            "window_unit": aggregation.get("window_unit"),
            "population_n": aggregation.get("population_n"),
        }
    return {"kind": None, "window_size": None, "window_unit": None, "population_n": None}


def _observation_metric(item: Mapping[str, Any]) -> dict[str, Any]:
    metric = item.get("metric")
    if not isinstance(metric, dict):
        return {"kind": None, "unit": None}
    return {"kind": metric.get("kind"), "unit": metric.get("unit")}


def _observation_alignment_key(item: Mapping[str, Any]) -> tuple[str, ...]:
    benchmark = _observation_benchmark(item)
    metric = _observation_metric(item)
    aggregation = _observation_aggregation(item)
    return (
        str(benchmark.get("id")),
        str(benchmark.get("version")),
        str(benchmark.get("policy_version")),
        str(_observation_task_id(item)),
        str(metric.get("kind")),
        str(aggregation.get("kind")),
        str(aggregation.get("window_size")),
        str(aggregation.get("window_unit")),
        str(aggregation.get("population_n")),
    )


def _observation_alignment_label(item: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "benchmark": _observation_benchmark(item),
        "task_id": _observation_task_id(item),
        "metric": _observation_metric(item),
        "aggregation": _observation_aggregation(item),
    }


def _invocation_context(item: Mapping[str, Any]) -> dict[str, Any]:
    invocation = item.get("invocation_profile")
    if not isinstance(invocation, dict):
        return {field: None for field in INVOCATION_CONTEXT_FIELDS}
    return {field: invocation.get(field) for field in INVOCATION_CONTEXT_FIELDS}


def _unknown_value(value: Any) -> bool:
    return value is None or value in {"", "unknown", "UNKNOWN"}


def _coalesce_model_records(values: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Coalesce repeated exact canonical IDs into one record with multiple surfaces.

    P2 can emit one ModelRecord per OpenRouter surface variant. The identity
    contract treats those as one model with separate factual surfaces. This
    mechanical coalescing never joins by display name and rejects conflicting
    vendor/family/identity facts.
    """

    grouped: dict[str, list[dict[str, Any]]] = {}
    for value in values:
        key = value.get("model_key")
        grouped.setdefault(key if isinstance(key, str) else "__invalid__", []).append(value)
    merged: list[dict[str, Any]] = []
    for model_key, group in sorted(grouped.items()):
        if model_key == "__invalid__":
            merged.extend(group)
            continue
        ordered = sorted(group, key=_stable_json)
        base = dict(ordered[0])
        for item in ordered[1:]:
            for field in ("vendor", "family", "record_state", "open_weights", "weight_view", "release"):
                if item.get(field) != base.get(field):
                    raise FoundationError("SNAPSHOT_INVALID", f"conflicting canonical identity facts for {model_key}: {field}")
            aliases = {_stable_json(alias): alias for alias in [*base.get("aliases", []), *item.get("aliases", [])]}
            base["aliases"] = [aliases[key] for key in sorted(aliases)]
            surfaces = {_stable_json(surface): surface for surface in [*base.get("surfaces", []), *item.get("surfaces", [])]}
            base["surfaces"] = [surfaces[key] for key in sorted(surfaces)]
            for field, incoming in item.get("declared", {}).items():
                existing = base.setdefault("declared", {}).get(field)
                if existing is None:
                    base["declared"][field] = incoming
                elif isinstance(existing, dict) and isinstance(incoming, dict) and existing.get("value") == incoming.get("value"):
                    continue
                elif existing != incoming:
                    raise FoundationError("SNAPSHOT_INVALID", f"conflicting declared facts for {model_key}: {field}")
        merged.append(base)
    return merged


def _validate_objects(objects: Mapping[str, Iterable[dict[str, Any]]], validator: LocalSchemaValidator) -> list[str]:
    findings: list[str] = []
    for object_type in OBJECT_DIRS:
        identity_field = {
            "model_records": "model_key", "observations": "obs_id", "provenance": "provenance_ref", "conflicts": "id",
            "pending_evidence": "pending_id",
        }.get(object_type)
        seen: set[Any] = set()
        for index, value in enumerate(objects.get(object_type, [])):
            for finding in finite_numeric_findings(value, f"{object_type}[{index}]"):
                findings.append(finding.format())
            for finding in validator.validate(value, OBJECT_SCHEMA[object_type]):
                findings.append(f"{object_type}[{index}] {finding.format()}")
            for finding in sorted_findings(lint_prohibited_fields(value)):
                findings.append(f"{object_type}[{index}] {finding.format()}")
            if object_type in {"observations", "pending_evidence"}:
                for finding in lint_execution_observation(value, pending=object_type == "pending_evidence"):
                    findings.append(f"{object_type}[{index}] {finding.format()}")
            if identity_field and identity_field in value:
                identity = value[identity_field]
                identity_key = _stable_json(identity)
                if identity_key in seen:
                    findings.append(f"{object_type}[{index}]: DUPLICATE_ID: {identity}")
                seen.add(identity_key)
    findings.extend(_validate_cross_object_references(objects))
    return findings


def _validate_cross_object_references(objects: Mapping[str, Iterable[dict[str, Any]]]) -> list[str]:
    """Validate the explicit reference graph between Foundation objects.

    The schemas establish provenance references on model surfaces, declared
    facts, lifecycle entries, and observations. Observation and conflict
    subjects also point at canonical model/surface identities, while
    Provenance.resolved_to points at a canonical model when it is non-null.
    An observation whose provenance resolves to a model must be about that
    same model, and a provenance reference held by a model record (surface,
    pricing, lifecycle entry, declared fact) must not resolve to another
    model. This validator checks only those relationships and emits findings
    in collection/index order so create and load fail identically.
    """

    provenance_indices: dict[Any, list[int]] = {}
    model_indices: dict[Any, list[int]] = {}
    surface_indices: dict[tuple[Any, Any, Any], list[tuple[int, int]]] = {}
    model_surface_names: dict[tuple[Any, Any], list[tuple[int, int]]] = {}

    provenance_values = list(objects.get("provenance", []))
    model_values = list(objects.get("model_records", []))
    observation_values = list(objects.get("observations", []))
    pending_values = list(objects.get("pending_evidence", []))
    conflict_values = list(objects.get("conflicts", []))

    for index, provenance in enumerate(provenance_values):
        provenance_indices.setdefault(provenance.get("provenance_ref"), []).append(index)
    for index, model in enumerate(model_values):
        model_key = model.get("model_key")
        model_indices.setdefault(model_key, []).append(index)
        for surface_index, surface in enumerate(model.get("surfaces", [])):
            surface_key = (model_key, surface.get("surface_kind"), surface.get("surface"))
            surface_indices.setdefault(surface_key, []).append((index, surface_index))
            name_key = (model_key, surface.get("surface"))
            model_surface_names.setdefault(name_key, []).append((index, surface_index))

    findings: list[str] = []

    def require_provenance(path: str, provenance_ref: Any) -> None:
        if not isinstance(provenance_ref, str):
            return
        matches = provenance_indices.get(provenance_ref, [])
        if not matches:
            findings.append(f"{path}: PROVENANCE_MISSING: {provenance_ref}")
        elif len(matches) > 1:
            findings.append(f"{path}: PROVENANCE_AMBIGUOUS: {provenance_ref}")

    def require_model_provenance(path: str, model_key: Any, provenance_ref: Any) -> None:
        require_provenance(path, provenance_ref)
        if not isinstance(provenance_ref, str):
            return
        matches = provenance_indices.get(provenance_ref, [])
        if len(matches) != 1:
            return
        resolved_to = provenance_values[matches[0]].get("resolved_to")
        # A model record may cite provenance that names no single model
        # (null), but not provenance that names a different one.
        if resolved_to is not None and resolved_to != model_key:
            findings.append(
                f"{path}: MODEL_PROVENANCE_MODEL_MISMATCH: "
                f"{model_key} != provenance resolved_to {resolved_to}"
            )

    def require_model(path: str, model_key: Any) -> bool:
        if not isinstance(model_key, str):
            return False
        matches = model_indices.get(model_key, [])
        if not matches:
            findings.append(f"{path}: MODEL_MISSING: {model_key}")
            return False
        if len(matches) > 1:
            findings.append(f"{path}: MODEL_AMBIGUOUS: {model_key}")
            return False
        return True

    def require_surface(path: str, model_key: Any, surface_kind: Any, surface: Any) -> None:
        matches = surface_indices.get((model_key, surface_kind, surface), [])
        if not matches:
            findings.append(f"{path}: SURFACE_MISSING: {model_key}/{surface_kind}/{surface}")
        elif len(matches) > 1:
            findings.append(f"{path}: SURFACE_AMBIGUOUS: {model_key}/{surface_kind}/{surface}")

    def require_named_surface(path: str, model_key: Any, surface: Any) -> None:
        matches = model_surface_names.get((model_key, surface), [])
        if not matches:
            findings.append(f"{path}: SURFACE_MISSING: {model_key}/{surface}")
        elif len(matches) > 1:
            findings.append(f"{path}: SURFACE_AMBIGUOUS: {model_key}/{surface}")

    for model_index, model in enumerate(model_values):
        owner = model.get("model_key")
        for surface_index, surface in enumerate(model.get("surfaces", [])):
            base = f"model_records[{model_index}].surfaces[{surface_index}]"
            require_model_provenance(f"{base}.provenance_ref", owner, surface.get("provenance_ref"))
            pricing = surface.get("pricing")
            if isinstance(pricing, dict):
                require_model_provenance(f"{base}.pricing.provenance_ref", owner, pricing.get("provenance_ref"))
            for lifecycle_index, lifecycle in enumerate(surface.get("lifecycle", [])):
                if isinstance(lifecycle, dict):
                    require_model_provenance(
                        f"{base}.lifecycle[{lifecycle_index}].provenance_ref",
                        owner,
                        lifecycle.get("provenance_ref"),
                    )
        declared = model.get("declared")
        if isinstance(declared, dict):
            for field_name in ("context_tokens", "max_output_tokens"):
                field = declared.get(field_name)
                if isinstance(field, dict):
                    require_model_provenance(
                        f"model_records[{model_index}].declared.{field_name}.provenance_ref",
                        owner,
                        field.get("provenance_ref"),
                    )

    for observation_index, observation in enumerate(observation_values):
        base = f"observations[{observation_index}]"
        require_provenance(f"{base}.provenance_ref", observation.get("provenance_ref"))
        subject = observation.get("subject")
        if not isinstance(subject, dict):
            continue
        model_key = subject.get("model_key")
        if require_model(f"{base}.subject.model_key", model_key):
            provenance_matches = provenance_indices.get(observation.get("provenance_ref"), [])
            if len(provenance_matches) == 1:
                resolved_to = provenance_values[provenance_matches[0]].get("resolved_to")
                # Provenance that names one canonical model must name the
                # observation's model. Unresolved (null) provenance stays
                # allowed; it makes no single-model claim.
                if resolved_to is not None and resolved_to != model_key:
                    findings.append(
                        f"{base}.subject.model_key: OBSERVATION_PROVENANCE_MODEL_MISMATCH: "
                        f"{model_key} != provenance resolved_to {resolved_to}"
                    )
            surface_ref = subject.get("surface_ref")
            if isinstance(surface_ref, dict):
                require_surface(
                    f"{base}.subject.surface_ref",
                    model_key,
                    surface_ref.get("surface_kind"),
                    surface_ref.get("surface"),
                )

    for pending_index, pending in enumerate(pending_values):
        require_provenance(f"pending_evidence[{pending_index}].provenance_ref", pending.get("provenance_ref"))

    for conflict_index, conflict in enumerate(conflict_values):
        model_key = conflict.get("model_key")
        base = f"conflicts[{conflict_index}]"
        if require_model(f"{base}.model_key", model_key):
            require_named_surface(f"{base}.surface", model_key, conflict.get("surface"))

    for provenance in provenance_values:
        resolved_to = provenance.get("resolved_to")
        if resolved_to is not None:
            require_model(f"provenance[{provenance.get('provenance_ref')}].resolved_to", resolved_to)

    return findings


def _source_rows(
    objects: Mapping[str, list[dict[str, Any]]],
    source_status: Mapping[str, str],
    generated_at: str,
    source_metadata: Mapping[str, Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    by_source: dict[str, list[dict[str, Any]]] = {}
    for provenance in objects["provenance"]:
        by_source.setdefault(provenance["source_id"], []).append(provenance)
    metadata = source_metadata or {}
    pending_by_source: dict[str, int] = {}
    for pending in objects.get("pending_evidence", []):
        provenance_ref = pending.get("provenance_ref")
        source = next((item.get("source_id") for item in objects["provenance"] if item.get("provenance_ref") == provenance_ref), None)
        if isinstance(source, str):
            pending_by_source[source] = pending_by_source.get(source, 0) + 1
    source_ids = sorted(set(by_source) | set(source_status) | set(metadata))
    rows: list[dict[str, Any]] = []
    for source_id in source_ids or ["local-foundation"]:
        records = by_source.get(source_id, [])
        first = sorted(records, key=lambda item: item["provenance_ref"])[0] if records else None
        source_meta = dict(metadata.get(source_id, {}))
        as_of_values = [item.get("as_of") for item in records if isinstance(item.get("as_of"), str)]
        payload_digests = {item.get("payload_sha256") for item in records if isinstance(item.get("payload_sha256"), str)}
        if "as_of" in source_meta:
            as_of = source_meta["as_of"]
        else:
            as_of = max(as_of_values) if as_of_values else None
        if "payload_digest" in source_meta:
            payload_digest = source_meta["payload_digest"]
        elif len(payload_digests) == 1:
            payload_digest = next(iter(payload_digests))
        else:
            payload_digest = None
        adapter_version = (
            source_meta["adapter_version"] if "adapter_version" in source_meta
            else (first.get("adapter_version") if first else None) or CORE_VERSION
        )
        record_count = source_meta["record_count"] if "record_count" in source_meta else None
        if record_count is None:
            record_count = len(records)
        pending_count = source_meta["pending_count"] if "pending_count" in source_meta else None
        if pending_count is None:
            pending_count = pending_by_source.get(source_id, 0)
        rows.append({
            "source_id": source_id,
            "as_of": as_of,
            "status": source_status.get(source_id, "ok"),
            "attribution": (
                source_meta["attribution"] if "attribution" in source_meta
                else first["attribution"] if first
                else "Foundation snapshot input; source metadata not supplied."
            ),
            "rights_ref": source_meta["rights_ref"] if "rights_ref" in source_meta else first["rights_ref"] if first else "L0",
            "adapter_version": adapter_version,
            "payload_digest": payload_digest,
            "record_count": record_count,
            "pending_count": pending_count,
        })
    return rows


def _counts(objects: Mapping[str, list[dict[str, Any]]]) -> dict[str, int]:
    return {
        "models": len(objects["model_records"]),
        "supported": sum(item.get("record_state") == "INTELLIGENCE_SUPPORTED" for item in objects["model_records"]),
        "surfaces": sum(len(item.get("surfaces", [])) for item in objects["model_records"]),
        "observations": len(objects["observations"]),
        "conflicts": len(objects["conflicts"]),
        "unresolved": len(objects["unresolved_identities"]),
        "pending": len(objects.get("pending_evidence", [])),
    }


@dataclass(frozen=True)
class FoundationSnapshot:
    """Immutable snapshot data and its validated manifest."""

    root: Path
    manifest: dict[str, Any]
    objects: dict[str, list[dict[str, Any]]]

    @property
    def snapshot_id(self) -> str:
        return self.manifest["snapshot_id"]

    @property
    def content_digest(self) -> str:
        return self.manifest["content_digest"]

    @property
    def snapshot_digest(self) -> str | None:
        return self.manifest.get("snapshot_digest")

    @property
    def integrity_classification(self) -> str:
        return _integrity_classification(self.manifest)

    @property
    def no_change_state(self) -> dict[str, Any]:
        """Return the ratified stable candidate/current comparison material."""

        return {
            "content_digest": self.content_digest,
            "schema_version": self.manifest.get("schema_version", SCHEMA_VERSION),
            "mapping_version": self.manifest.get("mapping_version", MAPPING_VERSION),
            "commit_sha": self.manifest.get("commit_sha"),
            "snapshot_integrity_version": self.manifest.get("snapshot_integrity_version", "legacy"),
            "sources": self.manifest.get("sources", []),
        }

    @property
    def version_tuple(self) -> dict[str, str]:
        return {
            "schema_version": self.manifest.get("schema_version", SCHEMA_VERSION),
            "core_version": CORE_VERSION,
            "mapping_version": self.manifest["mapping_version"],
            "snapshot_id": self.snapshot_id,
            "content_digest": self.content_digest,
            "snapshot_digest": self.snapshot_digest,
        }

    @classmethod
    def create(
        cls, *, output_root: Path, objects: Mapping[str, Iterable[dict[str, Any]]], generated_at: str | None = None,
        source_status: Mapping[str, str] | None = None, prev_snapshot_id: str | None = None,
        commit_sha: str | None = None, validator: LocalSchemaValidator | None = None, set_current: bool = True,
        source_metadata: Mapping[str, Mapping[str, Any]] | None = None,
    ) -> "FoundationSnapshot":
        validator = validator or LocalSchemaValidator()
        generated_at = _ensure_datetime(generated_at or _now_utc(), "generated_at")
        canonical = _sorted_objects(objects)
        findings = _validate_objects(canonical, validator)
        if findings:
            raise FoundationError("SNAPSHOT_INVALID", "canonical input failed validation: " + " | ".join(findings))
        source_status = dict(source_status or {})
        source_metadata = {
            source_id: dict(metadata) for source_id, metadata in (source_metadata or {}).items()
        }
        finite_findings = finite_numeric_findings(
            {"source_status": source_status, "source_metadata": source_metadata}
        )
        if finite_findings:
            raise FoundationError(
                "SNAPSHOT_INVALID",
                "snapshot metadata contains non-finite numbers: " + " | ".join(f.format() for f in finite_findings),
            )
        semantic_payload = {name: canonical[name] for name in OBJECT_DIRS}
        content_digest = _snapshot_content_digest(semantic_payload, SCHEMA_VERSION)
        manifest = {
            "content_digest": content_digest, "commit_sha": commit_sha,
            "schema_version": SCHEMA_VERSION, "mapping_version": MAPPING_VERSION, "generated_at": generated_at,
            "sources": _source_rows(canonical, source_status, generated_at, source_metadata), "counts": _counts(canonical),
            "prev_snapshot_id": prev_snapshot_id,
        }
        manifest["snapshot_integrity_version"] = SNAPSHOT_INTEGRITY_VERSION
        manifest["snapshot_digest"] = _snapshot_digest_for_manifest(manifest)
        manifest["snapshot_id"] = _snapshot_id_for_digest(manifest["snapshot_digest"])
        snapshot_id = manifest["snapshot_id"]
        manifest_findings = validator.validate(manifest, SNAPSHOT_SCHEMA)
        if manifest_findings:
            raise FoundationError("SNAPSHOT_INVALID", "snapshot manifest failed validation: " + " | ".join(f.format() for f in manifest_findings))
        output_root = output_root.resolve()
        snapshot_dir = output_root / "snapshots" / snapshot_id
        snapshot_dir.parent.mkdir(parents=True, exist_ok=True)
        if snapshot_dir.exists():
            snapshot = cls.load(snapshot_dir, validator)
            if (
                snapshot.integrity_classification != FULL_INTEGRITY_CLASSIFICATION
                or snapshot.snapshot_digest != manifest["snapshot_digest"]
                or snapshot.content_digest != manifest["content_digest"]
                or _stable_json(_snapshot_integrity_material(snapshot.manifest)) != _stable_json(_snapshot_integrity_material(manifest))
            ):
                raise FoundationError("SNAPSHOT_INVALID", "snapshot identity collision at existing target")
            if set_current:
                snapshot.set_current(output_root)
            return snapshot
        if not snapshot_dir.exists():
            temporary = Path(tempfile.mkdtemp(prefix=".foundation-stage-", dir=snapshot_dir.parent))
            try:
                _write_json(temporary / "manifest.json", manifest)
                _write_json(temporary / "data.json", semantic_payload)
                os.replace(temporary, snapshot_dir)
            except Exception:
                if temporary.exists():
                    for child in sorted(temporary.rglob("*"), reverse=True):
                        if child.is_file() or child.is_symlink():
                            child.unlink()
                        elif child.is_dir():
                            child.rmdir()
                    temporary.rmdir()
                raise
        snapshot = cls.load(snapshot_dir, validator)
        if set_current:
            snapshot.set_current(output_root)
        return snapshot

    @classmethod
    def from_artifact_directory(cls, *, artifact_root: Path, output_root: Path, generated_at: str | None = None, set_current: bool = True) -> "FoundationSnapshot":
        if not artifact_root.is_dir():
            raise FoundationError("SNAPSHOT_NOT_FOUND", f"artifact directory not found: {artifact_root}")
        objects: dict[str, list[dict[str, Any]]] = {name: [] for name in OBJECT_DIRS}
        for object_type in OBJECT_DIRS:
            directory = artifact_root / object_type
            if not directory.exists():
                continue
            if not directory.is_dir():
                raise FoundationError("SNAPSHOT_INVALID", f"artifact path is not a directory: {directory}")
            for path in sorted(directory.glob("*.json")):
                value = _read_json(path)
                if not isinstance(value, dict):
                    raise FoundationError("SNAPSHOT_INVALID", f"artifact object is not an object: {path}")
                objects[object_type].append(value)
        source_status_path = artifact_root / "source_status.json"
        source_status = _read_json(source_status_path) if source_status_path.exists() else {}
        if not isinstance(source_status, dict):
            raise FoundationError("SNAPSHOT_INVALID", "source_status.json must be an object")
        source_metadata_path = artifact_root / "source_metadata.json"
        source_metadata = _read_json(source_metadata_path) if source_metadata_path.exists() else {}
        if not isinstance(source_metadata, dict):
            raise FoundationError("SNAPSHOT_INVALID", "source_metadata.json must be an object")
        return cls.create(
            output_root=output_root,
            objects=objects,
            generated_at=generated_at,
            source_status=source_status,
            source_metadata=source_metadata,
            set_current=set_current,
        )

    @classmethod
    def load(cls, snapshot_dir: Path, validator: LocalSchemaValidator | None = None) -> "FoundationSnapshot":
        validator = validator or LocalSchemaValidator()
        if not snapshot_dir.is_dir():
            raise FoundationError("SNAPSHOT_NOT_FOUND", f"snapshot directory not found: {snapshot_dir}")
        manifest = _read_json(snapshot_dir / "manifest.json")
        data = _read_json(snapshot_dir / "data.json")
        if not isinstance(manifest, dict) or not isinstance(data, dict):
            raise FoundationError("SNAPSHOT_INVALID", "snapshot manifest and data must be JSON objects")
        manifest_findings = validator.validate(manifest, SNAPSHOT_SCHEMA)
        if manifest_findings:
            raise FoundationError("SNAPSHOT_INVALID", "invalid snapshot manifest: " + " | ".join(f.format() for f in manifest_findings))
        if manifest.get("mapping_version") != MAPPING_VERSION:
            raise FoundationError("SNAPSHOT_INVALID", "snapshot mapping_version must be none")
        digest_components = _snapshot_digest_components(manifest["schema_version"])
        missing_collections = [name for name in digest_components if name not in data]
        if missing_collections:
            raise FoundationError(
                "SNAPSHOT_INVALID",
                "snapshot data is missing canonical collections: " + ", ".join(missing_collections),
            )
        if any(not isinstance(data.get(name, []), list) for name in OBJECT_DIRS):
            raise FoundationError("SNAPSHOT_INVALID", "snapshot data collections must be arrays")
        objects = _sorted_objects({name: data.get(name, []) for name in OBJECT_DIRS})
        findings = _validate_objects(objects, validator)
        if findings:
            raise FoundationError("SNAPSHOT_INVALID", "invalid snapshot objects: " + " | ".join(findings))
        if _snapshot_content_digest(objects, manifest["schema_version"]) != manifest["content_digest"]:
            raise FoundationError("SNAPSHOT_INVALID", "snapshot content digest does not match data")
        actual_counts = _counts(objects)
        manifest_counts = manifest["counts"]
        if manifest.get("schema_version") == "1.1.0":
            actual_counts = {key: value for key, value in actual_counts.items() if key != "pending"}
        if actual_counts != manifest_counts:
            raise FoundationError("SNAPSHOT_INVALID", "snapshot counts do not match data")
        integrity_classification = _integrity_classification(manifest)
        if integrity_classification == FULL_INTEGRITY_CLASSIFICATION:
            if manifest.get("schema_version") != SCHEMA_VERSION:
                raise FoundationError("SNAPSHOT_INVALID", "full-integrity snapshots must use schema_version 1.2.0")
            expected_snapshot_digest = _snapshot_digest_for_manifest(manifest)
            if manifest.get("snapshot_digest") != expected_snapshot_digest:
                raise FoundationError("SNAPSHOT_INVALID", "snapshot digest does not match manifest integrity material")
            if manifest.get("snapshot_id") != _snapshot_id_for_digest(expected_snapshot_digest):
                raise FoundationError("SNAPSHOT_INVALID", "snapshot_id does not match snapshot digest")
        elif manifest.get("snapshot_id") != _legacy_snapshot_id_for_content(manifest["content_digest"]):
            raise FoundationError("SNAPSHOT_INVALID", "legacy snapshot_id does not match content digest")
        return cls(snapshot_dir, manifest, objects)

    @classmethod
    def _contained_snapshot_dir(cls, output_root: Path, snapshot_id: Any) -> Path:
        """Resolve a snapshot ID inside the immutable publication layout."""

        if not isinstance(snapshot_id, str) or not snapshot_id:
            raise FoundationError("SNAPSHOT_INVALID", "snapshot pointer snapshot_id must be a non-empty ID")
        identifier = Path(snapshot_id)
        if identifier.is_absolute() or len(identifier.parts) != 1 or identifier.name != snapshot_id:
            raise FoundationError("SNAPSHOT_INVALID", "snapshot pointer snapshot_id must be a single path component")
        try:
            resolved_root = Path(output_root).resolve()
            snapshots_root = (resolved_root / "snapshots").resolve()
            snapshots_root.relative_to(resolved_root)
            snapshot_dir = (snapshots_root / identifier).resolve()
            snapshot_dir.relative_to(snapshots_root)
        except (OSError, RuntimeError, ValueError) as exc:
            raise FoundationError("SNAPSHOT_INVALID", "snapshot pointer snapshot_id escapes snapshot root") from exc
        return snapshot_dir

    @staticmethod
    def _contained_pointer_path(output_root: Path, pointer_path: Path) -> Path:
        """Reject channel pointers that escape the selected snapshot root."""

        try:
            resolved_root = Path(output_root).resolve()
            resolved_pointer = Path(pointer_path).resolve()
            resolved_pointer.relative_to(resolved_root)
        except (OSError, RuntimeError, ValueError) as exc:
            raise FoundationError("SNAPSHOT_INVALID", "snapshot pointer escapes snapshot root") from exc
        return resolved_pointer

    @classmethod
    def _load_channel_pointer(
        cls,
        pointer_path: Path,
        output_root: Path,
        *,
        label: str,
        validator: LocalSchemaValidator,
    ) -> "FoundationSnapshot":
        pointer = _read_json(pointer_path)
        findings = validator.validate(pointer, POINTER_SCHEMA)
        if findings:
            raise FoundationError("SNAPSHOT_INVALID", f"invalid {label} pointer: " + " | ".join(f.format() for f in findings))
        snapshot = cls.load(cls._contained_snapshot_dir(output_root, pointer["snapshot_id"]), validator)
        if snapshot.snapshot_id != pointer["snapshot_id"]:
            raise FoundationError("SNAPSHOT_INVALID", f"{label} pointer snapshot_id does not match snapshot manifest")
        if snapshot.content_digest != pointer["content_digest"]:
            raise FoundationError("SNAPSHOT_INVALID", f"{label} pointer digest does not match snapshot")
        pointer_snapshot_digest = pointer.get("snapshot_digest")
        if snapshot.integrity_classification == FULL_INTEGRITY_CLASSIFICATION:
            if pointer_snapshot_digest is None:
                raise FoundationError("SNAPSHOT_INVALID", f"{label} pointer is missing snapshot_digest for a full-integrity snapshot")
            if snapshot.snapshot_digest != pointer_snapshot_digest:
                raise FoundationError("SNAPSHOT_INVALID", f"{label} pointer snapshot_digest does not match snapshot")
        elif pointer_snapshot_digest is not None:
            raise FoundationError("SNAPSHOT_INVALID", f"{label} legacy pointer must not claim snapshot_digest")
        if snapshot.manifest.get("schema_version") != pointer["schema_version"]:
            raise FoundationError("SNAPSHOT_INVALID", f"{label} pointer schema_version does not match snapshot")
        return snapshot

    @classmethod
    def resolve(
        cls,
        *,
        snapshot_path: Path | None = None,
        snapshot_root: Path | None = None,
        snapshot_id: str | None = None,
        expected_content_digest: str | None = None,
        expected_snapshot_digest: str | None = None,
        validator: LocalSchemaValidator | None = None,
    ) -> "FoundationSnapshot":
        """Select and validate exactly one immutable Foundation snapshot.

        Selection precedence is explicit and exclusive: ``snapshot_path`` is
        direct selection; otherwise ``snapshot_id`` is pinned selection; otherwise
        the canonical ``channels/latest.json`` pointer is selected, with legacy
        ``CURRENT.json`` used only when that canonical pointer is absent.
        """

        validator = validator or LocalSchemaValidator()
        if snapshot_path is not None and any(value is not None for value in (snapshot_id, expected_content_digest, expected_snapshot_digest)):
            raise FoundationError("SNAPSHOT_INVALID", "snapshot-path cannot be combined with snapshot-id or expected digest pins")
        if snapshot_path is not None and snapshot_root is not None:
            raise FoundationError("SNAPSHOT_INVALID", "snapshot-path cannot be combined with snapshot-root")
        if expected_content_digest is not None and snapshot_id is None:
            raise FoundationError("SNAPSHOT_INVALID", "expected-content-digest requires snapshot-id")
        if expected_snapshot_digest is not None and snapshot_id is None:
            raise FoundationError("SNAPSHOT_INVALID", "expected-snapshot-digest requires snapshot-id")

        if snapshot_path is not None:
            return cls.load(Path(snapshot_path), validator)

        output_root = Path(snapshot_root or "var/foundation").resolve()
        if snapshot_id is not None:
            snapshot = cls.load(cls._contained_snapshot_dir(output_root, snapshot_id), validator)
            if snapshot.snapshot_id != snapshot_id:
                raise FoundationError("SNAPSHOT_INVALID", "pinned snapshot_id does not match snapshot manifest")
            if expected_content_digest is not None and snapshot.content_digest != expected_content_digest:
                raise FoundationError("SNAPSHOT_INVALID", "expected content digest does not match snapshot")
            if expected_snapshot_digest is not None and snapshot.snapshot_digest != expected_snapshot_digest:
                raise FoundationError("SNAPSHOT_INVALID", "expected snapshot digest does not match snapshot")
            return snapshot

        latest_path = output_root / "channels" / "latest.json"
        if latest_path.exists() or latest_path.is_symlink():
            return cls._load_channel_pointer(
                cls._contained_pointer_path(output_root, latest_path),
                output_root,
                label="canonical latest",
                validator=validator,
            )

        current_path = output_root / "CURRENT.json"
        if current_path.exists() or current_path.is_symlink():
            return cls._load_channel_pointer(
                cls._contained_pointer_path(output_root, current_path),
                output_root,
                label="legacy current",
                validator=validator,
            )
        raise FoundationError(
            "SNAPSHOT_NOT_FOUND",
            f"no canonical latest or legacy current snapshot pointer under: {output_root}",
        )

    @classmethod
    def load_current(cls, output_root: Path, validator: LocalSchemaValidator | None = None) -> "FoundationSnapshot":
        """Compatibility entry point using the shared resolver."""

        return cls.resolve(snapshot_root=output_root, validator=validator)

    def set_current(self, output_root: Path, published_at: str | None = None) -> None:
        """Promote this snapshot through the canonical ``channels/latest.json`` pointer.

        This is the same pointer that ``LocalSnapshotPublisher`` writes and that
        ``resolve`` prefers, so a newly created snapshot can never be shadowed by
        an older canonical pointer.  A legacy ``CURRENT.json`` is never written;
        ``resolve`` still reads one only when no canonical pointer exists.
        ``published_at`` defaults to the manifest ``generated_at`` so that the
        pointer is as deterministic as the snapshot it names.
        """

        pointer = {
            "channel": "stable", "snapshot_id": self.snapshot_id, "content_digest": self.content_digest,
            "published_at": _ensure_datetime(published_at or self.manifest["generated_at"], "published_at"),
            "schema_version": self.manifest.get("schema_version", SCHEMA_VERSION),
        }
        if self.snapshot_digest is not None:
            pointer["snapshot_digest"] = self.snapshot_digest
        findings = LocalSchemaValidator().validate(pointer, POINTER_SCHEMA)
        if findings:
            raise FoundationError("SNAPSHOT_INVALID", "current pointer failed validation: " + " | ".join(f.format() for f in findings))
        output_root = Path(output_root)
        output_root.mkdir(parents=True, exist_ok=True)
        channel_dir = output_root / "channels"
        channel_dir.mkdir(parents=True, exist_ok=True)
        try:
            channel_dir.resolve().relative_to(output_root.resolve())
        except ValueError as exc:
            raise FoundationError("SNAPSHOT_INVALID", "channels directory escapes snapshot root") from exc
        temporary = channel_dir / f".latest.json.{os.getpid()}.tmp"
        _write_json(temporary, pointer)
        os.replace(temporary, channel_dir / "latest.json")

    def info(self) -> dict[str, Any]:
        return {
            **self.version_tuple,
            "snapshot_integrity_version": self.manifest.get("snapshot_integrity_version"),
            "integrity_classification": self.integrity_classification,
            "generated_at": self.manifest["generated_at"],
            "sources": self.manifest["sources"],
            "counts": self.manifest["counts"],
        }


def _response(snapshot: FoundationSnapshot, *, status: str = "OK", data: Any = None, reason_code: str | None = None, message: str | None = None) -> dict[str, Any]:
    result: dict[str, Any] = {"status": status, **snapshot.version_tuple}
    if reason_code:
        result["reason_code"] = reason_code
    if message:
        result["message"] = message
    if data is not None:
        result["data"] = data
    return result


class FoundationQueryCore:
    """Shared deterministic query surface consumed by CLI and Skill."""

    def __init__(self, snapshot: FoundationSnapshot):
        self.snapshot = snapshot

    def models_list(self) -> dict[str, Any]:
        return _response(self.snapshot, data=self.snapshot.objects["model_records"])

    def model_show(self, model_key: str) -> dict[str, Any]:
        for model in self.snapshot.objects["model_records"]:
            if model["model_key"] == model_key:
                return _response(self.snapshot, data=model)
        return _response(self.snapshot, status="MODEL_NOT_FOUND", reason_code="MODEL_NOT_FOUND", message=f"exact canonical model_key not present: {model_key}")

    def models_compare(self, model_keys: Iterable[str]) -> dict[str, Any]:
        by_key = {model["model_key"]: model for model in self.snapshot.objects["model_records"]}
        requested = list(model_keys)
        present = [key for key in requested if key in by_key]
        comparison = self._compare_observation_sets(present) if len(present) == 2 and present[0] != present[1] else {
            "status": "NOT_COMPARABLE",
            "reason_codes": ["TWO_DISTINCT_MODEL_KEYS_REQUIRED" if len(present) == 2 else "TWO_MODEL_KEYS_REQUIRED"],
            "aligned": [],
        }
        return _response(self.snapshot, data={
            "models": [by_key[key] for key in present],
            "missing_model_keys": [key for key in requested if key not in by_key],
            "comparison": "FACTUAL_FIELDS_ONLY",
            "observation_comparison": comparison,
        })

    def observations_list(
        self,
        *,
        model_key: str | None = None,
        benchmark: str | None = None,
        task_id: str | None = None,
        harness_id: str | None = None,
        aggregate_as_of: str | None = None,
        observed_at: str | None = None,
        window_start: str | None = None,
        window_end: str | None = None,
        since: str | None = None,
        as_of: str | None = None,
    ) -> dict[str, Any]:
        values = list(self.snapshot.objects["observations"])
        if model_key is not None:
            values = [item for item in values if item["subject"]["model_key"] == model_key]
        if benchmark is not None:
            values = [item for item in values if item["benchmark"]["id"] == benchmark]
        if task_id is not None:
            values = [
                item for item in values
                if isinstance(item.get("task_ref"), dict) and item["task_ref"].get("task_id") == task_id
            ]
        if harness_id is not None:
            def harness_matches(item: dict[str, Any]) -> bool:
                return _canonical_harness(item).get("harness_id") == harness_id
            values = [item for item in values if harness_matches(item)]

        def temporal_value(item: dict[str, Any], field: str, legacy_field: str | None = None) -> Any:
            temporal = item.get("temporal")
            if isinstance(temporal, dict) and field in temporal:
                return temporal.get(field)
            return item.get(legacy_field or field)

        if aggregate_as_of is not None:
            values = [item for item in values if temporal_value(item, "aggregate_as_of", "as_of") == aggregate_as_of]
        if as_of is not None:
            values = [item for item in values if temporal_value(item, "aggregate_as_of", "as_of") == as_of]
        if observed_at is not None:
            values = [item for item in values if temporal_value(item, "observed_at") == observed_at]
        if window_start is not None:
            values = [item for item in values if temporal_value(item, "window_start") == window_start]
        if window_end is not None:
            values = [item for item in values if temporal_value(item, "window_end") == window_end]
        if since is not None:
            since_dt = _query_datetime(since)
            if since_dt is None:
                return _response(
                    self.snapshot,
                    status="UNSUPPORTED_FOUNDATION_OPERATION",
                    reason_code="UNSUPPORTED_FOUNDATION_OPERATION",
                    message="since must be an ISO-8601 date-time with timezone",
                )
            values = [
                item for item in values
                if any(observed >= since_dt for _, observed in _observation_temporal_values(item))
            ]
        return _response(self.snapshot, data={
            "observations": values,
            "evidence_type": "Observation",
            "presentation": "RAW_ADVISORY_ONLY",
            "task_fit_use": "EXCLUDED_UNTIL_INTELLIGENCE_GATE",
            "pending_evidence_included": False,
        })

    def observation_show(self, obs_id: str) -> dict[str, Any]:
        for observation in self.snapshot.objects["observations"]:
            if observation["obs_id"] == obs_id:
                return _response(self.snapshot, data={
                    "observation": observation,
                    "evidence_type": "Observation",
                    "presentation": "RAW_ADVISORY_ONLY",
                    "task_fit_use": "EXCLUDED_UNTIL_INTELLIGENCE_GATE",
                })
        return _response(self.snapshot, status="EVIDENCE_NOT_FOUND", reason_code="EVIDENCE_NOT_FOUND", message=f"observation not present: {obs_id}")

    def provenance(self, provenance_ref: str | None = None) -> dict[str, Any]:
        values = self.snapshot.objects["provenance"]
        if provenance_ref is not None:
            values = [item for item in values if item["provenance_ref"] == provenance_ref]
            if not values:
                return _response(self.snapshot, status="EVIDENCE_NOT_FOUND", reason_code="EVIDENCE_NOT_FOUND", message=f"provenance not present: {provenance_ref}")
        return _response(self.snapshot, data=values)

    def pending_evidence_list(
        self,
        *,
        source_id: str | None = None,
        benchmark: str | None = None,
        task_id: str | None = None,
        harness_id: str | None = None,
    ) -> dict[str, Any]:
        values = list(self.snapshot.objects["pending_evidence"])
        if source_id is not None:
            values = [item for item in values if item["source_id"] == source_id]
        if benchmark is not None:
            values = [item for item in values if item["benchmark"]["id"] == benchmark]
        if task_id is not None:
            values = [item for item in values if isinstance(item.get("task_ref"), dict) and item["task_ref"].get("task_id") == task_id]
        if harness_id is not None:
            values = [item for item in values if _canonical_harness(item).get("harness_id") == harness_id]
        return _response(self.snapshot, data={
            "pending_evidence": values,
            "evidence_type": "PendingEvidence",
            "canonical_observation": False,
            "presentation": "RAW_UNRESOLVED_EVIDENCE",
        })

    def pending_evidence_show(self, pending_id: str) -> dict[str, Any]:
        for pending in self.snapshot.objects["pending_evidence"]:
            if pending["pending_id"] == pending_id:
                return _response(self.snapshot, data={
                    "pending_evidence": pending,
                    "evidence_type": "PendingEvidence",
                    "canonical_observation": False,
                    "presentation": "RAW_UNRESOLVED_EVIDENCE",
                })
        return _response(
            self.snapshot,
            status="EVIDENCE_NOT_FOUND",
            reason_code="EVIDENCE_NOT_FOUND",
            message=f"pending evidence not present: {pending_id}",
        )

    def conflicts(self, conflict_id: str | None = None) -> dict[str, Any]:
        values = self.snapshot.objects["conflicts"]
        if conflict_id is not None:
            values = [item for item in values if item["id"] == conflict_id]
        return _response(self.snapshot, data=values)

    def unresolved(self, seen_as: str | None = None) -> dict[str, Any]:
        values = self.snapshot.objects["unresolved_identities"]
        if seen_as is None:
            return _response(self.snapshot, data=values)
        values = [item for item in values if item["seen_as"] == seen_as]
        if not values:
            return _response(self.snapshot, status="IDENTITY_UNRESOLVED", reason_code="IDENTITY_UNRESOLVED", message=f"unresolved source identity not present: {seen_as}")
        return _response(self.snapshot, status="IDENTITY_UNRESOLVED", reason_code="IDENTITY_UNRESOLVED", data=values)

    def snapshot_info(self) -> dict[str, Any]:
        return _response(self.snapshot, data=self.snapshot.info())

    def freshness(self) -> dict[str, Any]:
        """Expose source timestamps/status without applying an unratified TTL policy."""

        source_rows = []
        for source in self.snapshot.manifest.get("sources", []):
            status = source.get("status")
            if status == "stale_carried":
                state = "STALE_CARRIED"
            elif status == "failed":
                state = "SOURCE_FAILED"
            elif status == "partial":
                state = "PARTIAL"
            elif source.get("as_of") is None:
                state = "UNKNOWN"
            else:
                state = "SOURCE_REPORTED"
            source_rows.append({
                "source_id": source.get("source_id"),
                "status": status,
                "as_of": source.get("as_of"),
                "state": state,
                "pending_count": source.get("pending_count", 0),
            })
        return _response(self.snapshot, data={
            "freshness_policy": "NOT_EVALUATED",
            "reason": "Foundation exposes source-reported status and time only; no freshness TTL is ratified.",
            "generated_at": self.snapshot.manifest.get("generated_at"),
            "sources": source_rows,
        })

    def _compare_observation_sets(self, model_keys: list[str]) -> dict[str, Any]:
        grouped: dict[str, dict[tuple[str, ...], list[dict[str, Any]]]] = {}
        for model_key in model_keys:
            grouped[model_key] = {}
            for observation in self.snapshot.objects["observations"]:
                if observation.get("subject", {}).get("model_key") != model_key:
                    continue
                grouped[model_key].setdefault(_observation_alignment_key(observation), []).append(observation)

        alignment_keys = sorted({key for values in grouped.values() for key in values})
        aligned: list[dict[str, Any]] = []
        comparable_count = 0
        for alignment_key in alignment_keys:
            left = grouped[model_keys[0]].get(alignment_key, [])
            right = grouped[model_keys[1]].get(alignment_key, [])
            row: dict[str, Any] = {
                "alignment": _observation_alignment_label((left or right)[0]),
                "evidence": {model_keys[0]: left, model_keys[1]: right},
                "status": "COMPARABLE",
                "reason_codes": [],
            }
            reasons: list[str] = []
            if not left or not right:
                reasons.append("MISSING_ALIGNED_OBSERVATION")
            elif len(left) != 1 or len(right) != 1:
                reasons.append("MULTIPLE_ALIGNED_OBSERVATIONS")
            else:
                left_harness = _canonical_harness(left[0])
                right_harness = _canonical_harness(right[0])
                if any(_unknown_value(left_harness[field]) or _unknown_value(right_harness[field]) for field in ("harness_id", "harness_version")):
                    reasons.append("HARNESS_UNKNOWN")
                elif left_harness != right_harness:
                    reasons.append("HARNESS_MISMATCH")

                left_metric = _observation_metric(left[0])
                right_metric = _observation_metric(right[0])
                if left_metric.get("unit") != right_metric.get("unit"):
                    reasons.append("METRIC_UNIT_MISMATCH")

                left_context = _invocation_context(left[0])
                right_context = _invocation_context(right[0])
                differing_context = {
                    field: {model_keys[0]: left_context[field], model_keys[1]: right_context[field]}
                    for field in INVOCATION_CONTEXT_FIELDS
                    if left_context[field] != right_context[field]
                }
                if differing_context:
                    row["differing_invocation_context"] = differing_context
                    reasons.append("INVOCATION_CONTEXT_MISMATCH")
                elif any(_unknown_value(left_context[field]) or _unknown_value(right_context[field]) for field in INVOCATION_CONTEXT_FIELDS):
                    row["differing_invocation_context"] = {}
                    reasons.append("INVOCATION_CONTEXT_UNKNOWN")
                reasons.extend(_temporal_comparison_reasons(left[0], right[0]))
            if reasons:
                row["status"] = "NOT_COMPARABLE"
                row["reason_codes"] = reasons
            else:
                comparable_count += 1
            aligned.append(row)

        overall_status = "COMPARABLE" if aligned and comparable_count == len(aligned) else "NOT_COMPARABLE"
        overall_reasons = sorted({reason for row in aligned for reason in row["reason_codes"]})
        if not aligned:
            overall_reasons = ["NO_ALIGNED_OBSERVATIONS"]
        return {
            "status": overall_status,
            "reason_codes": [] if overall_status == "COMPARABLE" else overall_reasons,
            "aligned": aligned,
        }

    def explain(self, subject: str) -> dict[str, Any]:
        model = next((item for item in self.snapshot.objects["model_records"] if item["model_key"] == subject), None)
        if model is None:
            return _response(self.snapshot, status="MODEL_NOT_FOUND", reason_code="MODEL_NOT_FOUND", message=f"explain requires an exact model_key: {subject}")
        observations = [item for item in self.snapshot.objects["observations"] if item["subject"]["model_key"] == subject]
        return _response(self.snapshot, data={
            "model_key": subject,
            "known_facts": {"model_record": True, "observation_count": len(observations)},
            "evidence": {"raw_observations": len(observations), "capability_evidence": 0},
            "insufficient_for": ["task_fit", "recommendation", "capability_ranking"],
            "message": "Foundation exposes facts and raw evidence; no ratified capability mapping is available.",
        })

    def dispatch(self, operation: str, **kwargs: Any) -> dict[str, Any]:
        operations = {
            "models.list": self.models_list, "models.show": self.model_show, "models.compare": self.models_compare,
            "observations.list": self.observations_list, "observations.show": self.observation_show,
            "pending_evidence.list": self.pending_evidence_list, "pending_evidence.show": self.pending_evidence_show,
            "provenance": self.provenance, "conflicts": self.conflicts, "unresolved": self.unresolved, "explain": self.explain,
            "snapshot.info": self.snapshot_info, "freshness": self.freshness,
        }
        function = operations.get(operation)
        if function is None or operation not in SUPPORTED_FOUNDATION_OPERATIONS:
            return _response(self.snapshot, status="UNSUPPORTED_FOUNDATION_OPERATION", reason_code="UNSUPPORTED_FOUNDATION_OPERATION", message=f"unsupported Foundation operation: {operation}")
        if not self._valid_operation_arguments(operation, kwargs):
            return _response(self.snapshot, status="UNSUPPORTED_FOUNDATION_OPERATION", reason_code="UNSUPPORTED_FOUNDATION_OPERATION", message=f"unsupported arguments for Foundation operation: {operation}")
        return function(**kwargs)

    @staticmethod
    def _valid_operation_arguments(operation: str, arguments: Mapping[str, Any]) -> bool:
        allowed = {
            "models.list": set(),
            "models.show": {"model_key"},
            "models.compare": {"model_keys"},
            "observations.list": {"model_key", "benchmark", "task_id", "harness_id", "aggregate_as_of", "observed_at", "window_start", "window_end", "since", "as_of"},
            "observations.show": {"obs_id"},
            "pending_evidence.list": {"source_id", "benchmark", "task_id", "harness_id"},
            "pending_evidence.show": {"pending_id"},
            "provenance": {"provenance_ref"},
            "conflicts": {"conflict_id"},
            "unresolved": {"seen_as"},
            "explain": {"subject"},
            "snapshot.info": set(),
            "freshness": set(),
        }.get(operation)
        required = {"models.show", "models.compare", "observations.show", "explain"}
        if allowed is None or not set(arguments).issubset(allowed) or (operation in required and set(arguments) != allowed):
            return False
        if operation in {"models.list", "snapshot.info", "freshness"}:
            return True
        if operation == "models.show":
            return isinstance(arguments["model_key"], str) and bool(arguments["model_key"])
        if operation == "models.compare":
            values = arguments["model_keys"]
            return isinstance(values, list) and bool(values) and all(isinstance(value, str) and bool(value) for value in values)
        if operation == "observations.list":
            return all(value is None or (isinstance(value, str) and bool(value)) for value in arguments.values()) and all(
                _query_datetime(arguments[field]) is not None
                for field in ("aggregate_as_of", "observed_at", "window_start", "window_end", "since", "as_of")
                if arguments.get(field) is not None
            )
        if operation == "pending_evidence.list":
            return all(value is None or (isinstance(value, str) and bool(value)) for value in arguments.values())
        if operation in {"observations.show", "pending_evidence.show", "provenance", "conflicts", "unresolved", "explain"}:
            if not arguments:
                return True
            value = next(iter(arguments.values()))
            return value is None or (isinstance(value, str) and bool(value))
        return False
