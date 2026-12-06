"""Independent, fail-closed Codex Radar execution-observation adapter.

The adapter intentionally stops at source facts.  It emits only observations and
PendingEvidence, never BenchmarkSemantics, MappingRules, CapabilityEvidence, model
aliases, routing inputs, or recommendations.  The source model label is treated as
an external identity and is resolved only through an explicit ``IdentityIndex``
alias for ``codex-radar``.

The qualified source surface is the public JSON API at ``api.codexradar.com``.  The
website and DRadar CLI are deliberately not dependencies of this module.
"""

from __future__ import annotations

import email.utils
import hashlib
import json
import math
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping
from urllib.parse import urlencode, urlsplit

from src.contract_validation import (
    LocalSchemaValidator,
    canonicalize_pending_evidence,
    finite_numeric_findings,
    lint_execution_observation,
    lint_prohibited_fields,
    sorted_findings,
    strict_json_loads,
)
from src.ingest.openrouter import (
    AtomicPromoter,
    IdentityBinding,
    IdentityIndex,
    IngestionArtifact,
    IngestionRun,
    PromotionResult,
    SourceEnvelope,
    _now_utc,
    _record_id,
    _safe_name,
    _stable_json,
)


SCHEMA_VERSION = "1.2.0"
ADAPTER_VERSION = "codex-radar-adapter-1.0.0"
SOURCE_ID = "codex-radar"
SOURCE_CLASS = "LIVE_EXECUTION_OBSERVATION"
ACQUISITION = "INGESTED"
AUTHORITY = "OBSERVATION_ONLY"
SOURCE_TIER = 2
RIGHTS_REF = "codex-radar-public-read-rights-unresolved"
UNKNOWN = "unknown"
QUALIFIED_ROLLING_WINDOW = 3
QUALIFIED_ROLLING_WINDOW_UNIT = "runs"
API_HOST = "https://api.codexradar.com"
BENCHMARKS_ENDPOINT = f"{API_HOST}/api/v1/benchmarks"
TABLE_ENDPOINT = f"{API_HOST}/api/v1/table"
# Aliases make the qualified endpoint names explicit to callers without creating
# a second endpoint or allowing a website fallback.
BENCHMARK_CATALOG_ENDPOINT = BENCHMARKS_ENDPOINT
TABLE_ENDPOINT_BASE = TABLE_ENDPOINT


class CodexRadarIngestionError(Exception):
    """Base error for a Codex Radar run that must not be promoted."""


class SourceSchemaError(CodexRadarIngestionError):
    """The response is outside the accepted Codex Radar source contract."""


class FetchError(CodexRadarIngestionError):
    """A bounded public API fetch failed or returned an invalid envelope."""


class PromotionError(CodexRadarIngestionError):
    """Validated output could not be promoted atomically."""


@dataclass(frozen=True)
class BenchmarkDescriptor:
    benchmark_id: str
    label: str
    version: str | None
    policy_version: str | None
    rolling_window: int | None
    rolling_window_unit: str | None
    aggregate_as_of: str | None
    source_snapshot_id: str | None


@dataclass(frozen=True)
class CodexRadarCatalog:
    benchmarks: tuple[BenchmarkDescriptor, ...]
    source_schema_fingerprint: str
    payload_sha256: str
    aggregate_as_of: str | None
    default_benchmark: str | None = None

    def by_id(self, benchmark_id: str) -> BenchmarkDescriptor | None:
        return next((item for item in self.benchmarks if item.benchmark_id == benchmark_id), None)


@dataclass(frozen=True)
class _MetricObservation:
    kind: str
    value: float
    unit: str
    n: int | None
    source_label: str
    aggregation: dict[str, Any]


@dataclass
class _SourceCounters:
    cells_seen: int = 0
    scored_cells: int = 0
    skipped_cells: int = 0
    observations_emitted: int = 0
    pending_emitted: int = 0
    statuses: dict[str, int] = field(default_factory=dict)
    source_derived_fields: set[str] = field(default_factory=set)


def table_endpoint(benchmark_id: str) -> str:
    """Build the only accepted table endpoint using the exact benchmark ID."""

    if not isinstance(benchmark_id, str) or not benchmark_id:
        raise SourceSchemaError("benchmark_id must be a non-empty string")
    return f"{TABLE_ENDPOINT}?{urlencode({'benchmark': benchmark_id})}"


def _require_dict(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise SourceSchemaError(f"{label} must be an object")
    return value


def _strict_keys(value: Mapping[str, Any], allowed: set[str], label: str) -> None:
    unknown = sorted(set(value) - allowed)
    if unknown:
        raise SourceSchemaError(f"{label} has unsupported fields: {', '.join(unknown)}")


def _string(value: Any, label: str, *, required: bool = True) -> str | None:
    if value is None and not required:
        return None
    if not isinstance(value, str) or not value:
        raise SourceSchemaError(f"{label} must be a non-empty string")
    return value


def _integer(value: Any, label: str, *, minimum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise SourceSchemaError(f"{label} must be an integer")
    if minimum is not None and value < minimum:
        raise SourceSchemaError(f"{label} must be >= {minimum}")
    return value


def _number(value: Any, label: str, *, minimum: float | None = None, maximum: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SourceSchemaError(f"{label} must be a number")
    try:
        result = float(value)
    except OverflowError as exc:
        raise SourceSchemaError(f"{label} must be finite") from exc
    if not math.isfinite(result):
        raise SourceSchemaError(f"{label} must be finite")
    if minimum is not None and result < minimum:
        raise SourceSchemaError(f"{label} must be >= {minimum}")
    if maximum is not None and result > maximum:
        raise SourceSchemaError(f"{label} must be <= {maximum}")
    return result


def _datetime(value: Any, label: str, *, required: bool = False) -> str | None:
    if value is None:
        if required:
            raise SourceSchemaError(f"{label} must be a date-time")
        return None
    if not isinstance(value, str) or not value:
        raise SourceSchemaError(f"{label} must be a date-time string")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise SourceSchemaError(f"{label} must be an ISO-8601 date-time") from exc
    if parsed.tzinfo is None:
        raise SourceSchemaError(f"{label} must include a timezone")
    return value


def _payload_digest(envelope: SourceEnvelope) -> str:
    body = envelope.raw_body if envelope.raw_body is not None else _stable_json(envelope.payload)
    return "sha256:" + hashlib.sha256(body.encode("utf-8")).hexdigest()


def _type_name(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, dict):
        return "object"
    if isinstance(value, list):
        return "array"
    return type(value).__name__


def _structural_paths(value: Any, path: str = "$") -> set[str]:
    """Return shape-only paths; no scalar values enter the fingerprint."""

    result = {f"{path}:{_type_name(value)}"}
    if isinstance(value, dict):
        for key in sorted(value):
            result.update(_structural_paths(value[key], f"{path}.{key}"))
    elif isinstance(value, list):
        # Array indices and incidental row values are intentionally absent.  The
        # element shapes are deduped so ordering and cardinality do not fingerprint.
        for item in value:
            result.update(_structural_paths(item, f"{path}[]"))
    return result


def _source_schema_fingerprint(adapter_name: str, payload: Mapping[str, Any]) -> str:
    material = _stable_json({"adapter": adapter_name, "shape": sorted(_structural_paths(payload))})
    return "sha256:" + hashlib.sha256(material.encode("utf-8")).hexdigest()


def _ref(record_id: str, endpoint: str) -> str:
    return "prov-" + hashlib.sha256(f"{SOURCE_ID}|{record_id}|{endpoint}".encode("utf-8")).hexdigest()[:24]


def _provenance(
    *,
    record_id: str,
    envelope: SourceEnvelope,
    source_identity_seen: str,
    resolved_to: str | None,
    mapping_basis: str,
    attribution: str,
    aggregate_as_of: str | None,
    payload_sha256: str,
    source_schema_fingerprint: str,
    source_snapshot_id: str | None,
) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "provenance_ref": _ref(record_id, envelope.endpoint),
        "source_id": SOURCE_ID,
        "source_tier": SOURCE_TIER,
        "endpoint": envelope.endpoint,
        "as_of": aggregate_as_of,
        "fetched_at": envelope.fetched_at,
        "acquisition": ACQUISITION,
        "source_identity_seen": source_identity_seen,
        "resolved_to": resolved_to,
        "mapping_basis": mapping_basis,
        "attribution": attribution,
        "rights_ref": RIGHTS_REF,
        "payload_sha256": payload_sha256,
        "adapter_version": ADAPTER_VERSION,
        "source_schema_fingerprint": source_schema_fingerprint,
        "source_snapshot_id": source_snapshot_id,
    }


CATALOG_ROOT_FIELDS = {
    "benchmarks", "data", "meta", "as_of", "generated_at", "source_generated_at", "snapshot_id",
    "default_benchmark",
}
CATALOG_META_FIELDS = {
    "as_of", "generated_at", "source_generated_at", "snapshot_id", "source", "version", "policy_version",
}
CATALOG_ITEM_FIELDS = {
    "id", "benchmark_id", "name", "label", "version", "benchmark_version", "policy_version",
    "rolling_window", "rolling_window_size", "rolling_window_unit", "as_of", "generated_at",
    "source_generated_at", "snapshot_id", "status", "source_url", "title", "short_title", "description",
    "task_count", "scoring_mode", "score_label", "model_config_count", "reference_task_id",
    "reference_url", "task_bundle", "default",
}
KNOWN_BENCHMARK_STATUSES = {"active", "available", "current", "published", "deprecated", "archived", "unknown"}


def _first_present(value: Mapping[str, Any], *names: str) -> Any:
    for name in names:
        if name in value:
            return value[name]
    return None


def _validate_optional_strings(value: Mapping[str, Any], names: Iterable[str], label: str) -> None:
    for name in names:
        if name in value and value[name] is not None:
            _string(value[name], f"{label}.{name}")


class CodexRadarCatalogAdapter:
    """Validate and normalize ``GET /api/v1/benchmarks`` without semantic mapping."""

    def normalize(self, envelope: SourceEnvelope) -> CodexRadarCatalog:
        payload = _require_dict(envelope.payload, "Codex Radar benchmark catalog")
        _strict_keys(payload, CATALOG_ROOT_FIELDS, "Codex Radar benchmark catalog")
        default_benchmark = _string(payload.get("default_benchmark"), "catalog.default_benchmark", required=False)
        source_items = [name for name in ("benchmarks", "data") if name in payload]
        if len(source_items) != 1:
            raise SourceSchemaError("benchmark catalog must contain exactly one of benchmarks or data")
        raw_items = payload[source_items[0]]
        if not isinstance(raw_items, list):
            raise SourceSchemaError("benchmark catalog records must be an array")
        meta = payload.get("meta", {})
        meta = _require_dict(meta, "Codex Radar benchmark catalog.meta")
        _strict_keys(meta, CATALOG_META_FIELDS, "Codex Radar benchmark catalog.meta")
        top_as_of = _datetime(_first_present(payload, "source_generated_at", "generated_at", "as_of"), "catalog aggregate time")
        meta_as_of = _datetime(_first_present(meta, "source_generated_at", "generated_at", "as_of"), "catalog.meta aggregate time")
        if top_as_of and meta_as_of and top_as_of != meta_as_of:
            raise SourceSchemaError("catalog aggregate times disagree")
        aggregate_as_of = top_as_of or meta_as_of
        top_snapshot = _first_present(payload, "snapshot_id")
        meta_snapshot = _first_present(meta, "snapshot_id")
        if top_snapshot is not None and meta_snapshot is not None and top_snapshot != meta_snapshot:
            raise SourceSchemaError("catalog snapshot IDs disagree")
        snapshot_id = _string(top_snapshot or meta_snapshot, "catalog snapshot_id", required=False)
        descriptors: list[BenchmarkDescriptor] = []
        seen_ids: set[str] = set()
        for index, raw in enumerate(raw_items):
            item = _require_dict(raw, f"Codex Radar benchmark catalog[{index}]")
            _strict_keys(item, CATALOG_ITEM_FIELDS, f"Codex Radar benchmark catalog[{index}]")
            benchmark_id = _first_present(item, "benchmark_id", "id")
            benchmark_id = _string(benchmark_id, f"catalog[{index}].id")
            alternate_id = item.get("id") if "benchmark_id" in item else None
            if alternate_id is not None and alternate_id != benchmark_id:
                raise SourceSchemaError(f"catalog[{index}] id and benchmark_id disagree")
            if benchmark_id in seen_ids:
                raise SourceSchemaError(f"benchmark catalog contains duplicate id: {benchmark_id}")
            seen_ids.add(benchmark_id)
            label = _string(_first_present(item, "label", "name", "short_title", "title"), f"catalog[{index}].label", required=False) or benchmark_id
            version = _first_present(item, "version", "benchmark_version")
            version = _string(version, f"catalog[{index}].version", required=False)
            if version is None:
                version = _string(meta.get("version"), "catalog.meta.version", required=False)
            policy_version = _first_present(item, "policy_version")
            if policy_version is None:
                policy_version = meta.get("policy_version")
            policy_version = _string(policy_version, f"catalog[{index}].policy_version", required=False)
            rolling_window = _first_present(item, "rolling_window", "rolling_window_size")
            if rolling_window is not None:
                rolling_window = _integer(rolling_window, f"catalog[{index}].rolling_window", minimum=1)
            rolling_unit = item.get("rolling_window_unit")
            rolling_unit = _string(rolling_unit, f"catalog[{index}].rolling_window_unit", required=False)
            if rolling_unit is not None and rolling_unit not in {"run", "runs"}:
                raise SourceSchemaError(f"catalog[{index}].rolling_window_unit has unsupported value: {rolling_unit}")
            item_as_of = _datetime(_first_present(item, "source_generated_at", "generated_at", "as_of"), f"catalog[{index}].as_of")
            item_snapshot = _string(item.get("snapshot_id"), f"catalog[{index}].snapshot_id", required=False) or snapshot_id
            status = item.get("status")
            if status is not None:
                status = _string(status, f"catalog[{index}].status")
                if status not in KNOWN_BENCHMARK_STATUSES:
                    raise SourceSchemaError(f"catalog[{index}].status has unsupported value: {status}")
            _validate_optional_strings(item, ("source_url",), f"catalog[{index}]")
            for field_name in ("title", "short_title", "description", "scoring_mode", "score_label", "reference_task_id", "reference_url"):
                if item.get(field_name) is not None:
                    _string(item[field_name], f"catalog[{index}].{field_name}")
            for field_name in ("task_count", "model_config_count"):
                if item.get(field_name) is not None:
                    _integer(item[field_name], f"catalog[{index}].{field_name}", minimum=0)
            if item.get("default") is not None and not isinstance(item["default"], bool):
                raise SourceSchemaError(f"catalog[{index}].default must be a boolean")
            task_bundle = item.get("task_bundle")
            if task_bundle is not None:
                task_bundle = _require_dict(task_bundle, f"catalog[{index}].task_bundle")
                _strict_keys(task_bundle, {"url", "sha256", "bytes", "format"}, f"catalog[{index}].task_bundle")
                _validate_optional_strings(task_bundle, ("url", "sha256", "format"), f"catalog[{index}].task_bundle")
                if task_bundle.get("bytes") is not None:
                    _integer(task_bundle["bytes"], f"catalog[{index}].task_bundle.bytes", minimum=0)
            descriptors.append(BenchmarkDescriptor(
                benchmark_id=benchmark_id,
                label=label,
                version=version,
                policy_version=policy_version,
                rolling_window=rolling_window,
                rolling_window_unit="runs" if rolling_unit == "run" else rolling_unit,
                aggregate_as_of=item_as_of or aggregate_as_of,
                source_snapshot_id=item_snapshot,
            ))
        if not descriptors:
            raise SourceSchemaError("benchmark catalog is empty")
        if default_benchmark is not None and default_benchmark not in seen_ids:
            raise SourceSchemaError("catalog.default_benchmark is absent from benchmark catalog")
        _datetime(envelope.fetched_at, "fetched_at", required=True)
        return CodexRadarCatalog(
            benchmarks=tuple(sorted(descriptors, key=lambda item: item.benchmark_id)),
            source_schema_fingerprint=_source_schema_fingerprint("codex-radar-benchmarks", payload),
            payload_sha256=_payload_digest(envelope),
            aggregate_as_of=aggregate_as_of,
            default_benchmark=default_benchmark,
        )


TABLE_ROOT_FIELDS = {
    "benchmark", "benchmark_id", "version", "policy_version", "rolling_window", "rolling_window_size",
    "rolling_window_unit", "as_of", "generated_at", "source_generated_at", "snapshot_id", "meta",
    "tasks", "rows", "data", "cells", "records", "table", "columns", "status", "source_url",
    "schema", "benchmarks", "combos", "tier_windows_usd", "token_pricing", "baseline_generated_at",
    "discrimination_generated_at", "discrimination_method", "reopen_after_hours", "scoring_mode",
    "score_label", "benchmark_policy_version", "idle_mult_credit_hours", "idle_mult_credit_before",
    "online_volunteers", "k",
}
TABLE_META_FIELDS = {
    "benchmark", "benchmark_id", "version", "policy_version", "rolling_window", "rolling_window_size",
    "rolling_window_unit", "as_of", "generated_at", "source_generated_at", "snapshot_id", "status", "source_url",
    "task_count", "cell_count", "model_count", "effort_count",
}
TABLE_ROW_FIELDS = {
    "task_id", "task", "revision", "model", "model_id", "model_label", "model_name", "effort",
    "effort_label", "reasoning_effort", "status", "harness", "harness_version", "graded_at",
    "graded_timestamp", "source_timestamp", "observed_at", "aggregate_as_of", "as_of", "window_start",
    "window_end", "recent", "rolling", "rolling_metric", "cumulative", "rate", "n", "recent_rate",
    "recent_n", "sample_count", "recent_sample_count", "cumulative_passed", "cumulative_total",
    "passed", "total", "cumulative_rate", "cumulative_n", "iq", "weight", "multiplier", "min",
    "cost", "cost_estimate", "source_label", "cells", "st", "p", "score_sum", "total_p", "total_n",
    "total_score", "mult", "last_graded_at", "last_points", "ran_by", "src", "ns", "base", "agent",
    "agent_version", "provider", "manual_only", "billing_mode", "cost_is_estimate", "reopen_after_hours",
    "reopen_results_before", "by", "expires_at", "holders",
}
RECENT_FIELDS = {"rate", "n", "sample_count", "count", "source_label", "window_size", "window_unit", "window_start", "window_end", "as_of", "observed_at"}
CUMULATIVE_FIELDS = {"passed", "pass_count", "successes", "total", "total_count", "n", "sample_count", "rate", "total_p", "total_n", "source_label", "as_of", "observed_at"}
LIVE_TABLE_BENCHMARK_FIELDS = {
    "id", "title", "short_title", "description", "task_count", "scoring_mode", "score_label",
    "rolling_window", "model_config_count", "reference_task_id", "reference_url", "task_bundle", "default",
}
LIVE_TABLE_COMBO_FIELDS = {"model", "effort", "provider", "agent", "agent_version", "manual_only", "billing_mode"}
LIVE_TABLE_TASK_FIELDS = {"id", "title", "language", "repo", "category", "discrimination", "revision", "label", "name", "slug"}
LIVE_TABLE_DISCRIMINATION_FIELDS = {"raw_score", "model", "effort", "monotonic", "config", "threshold", "confidence", "cells", "samples", "score"}
LIVE_TABLE_CELL_FIELDS = {
    "st", "n", "p", "score_sum", "rate", "total_n", "total_p", "total_score", "mult", "last_graded_at",
    "last_points", "ran_by", "cost", "min", "src", "ns", "base", "agent", "agent_version", "provider",
    "manual_only", "billing_mode", "cost_is_estimate", "reopen_after_hours", "reopen_results_before", "by",
    "expires_at", "holders",
}
KNOWN_CELL_STATUSES = {
    "scored", "graded", "complete", "completed", "success", "failed", "valid", "pass", "fail",
    "cooldown", "leased", "open", "queued", "running", "pending", "pending_review", "abnormal",
}
SCORED_STATUSES = {"scored", "graded", "complete", "completed", "success", "failed", "valid", "pass", "fail"}
PENDING_STATUSES = {"cooldown", "leased", "open", "queued", "running", "pending", "pending_review", "abnormal"}


def _source_object_id(
    value: Any,
    label: str,
    *,
    require_consistent_aliases: bool = False,
) -> tuple[str, str | None, str | None]:
    """Return exact source ID, display label, and optional revision."""

    if isinstance(value, str):
        return _string(value, label), None, None  # type: ignore[return-value]
    item = _require_dict(value, label)
    _strict_keys(item, {"id", "task_id", "label", "name", "revision", "slug"}, label)
    if require_consistent_aliases:
        identity_values = {
            field_name: _string(item[field_name], f"{label}.{field_name}")
            for field_name in ("id", "task_id", "slug")
            if field_name in item
        }
        source_id = _first_present(identity_values, "id", "task_id", "slug")
        if len(set(identity_values.values())) > 1:
            raise SourceSchemaError(f"{label} identity aliases disagree")
    else:
        source_id = _first_present(item, "id", "task_id", "slug")
    source_id = _string(source_id, f"{label}.id")
    display = _string(_first_present(item, "label", "name"), f"{label}.label", required=False)
    revision = _string(item.get("revision"), f"{label}.revision", required=False)
    return source_id, display, revision


def _cell_identity(raw: Mapping[str, Any], inherited: Mapping[str, Any] | None = None) -> tuple[str, str, str, str | None, str | None]:
    inherited = inherited or {}
    task_value = raw.get("task_id", raw.get("task"))
    task_id, _task_label, task_revision = _source_object_id(task_value, "table cell.task")
    if raw.get("revision") is not None:
        task_revision = _string(raw.get("revision"), "table cell.revision")
    model_value = raw.get("model_id", raw.get("model"))
    model_id, model_label, _ = _source_object_id(model_value, "table cell.model")
    if model_label is None:
        model_label = _string(raw.get("model_label", raw.get("model_name")), "table cell.model_label", required=False)
    if model_id is None:
        raise SourceSchemaError("table cell.model is required")
    effort_value = raw.get("effort", raw.get("effort_label", raw.get("reasoning_effort")))
    if effort_value is None:
        effort_value = inherited.get("effort")
    effort = _string(effort_value, "table cell.effort")
    if model_id is None:
        raise SourceSchemaError("table cell.model is required")
    if model_label is None:
        model_label = model_id
    return task_id, model_id, model_label, effort, task_revision


def _validate_metric_object(value: Any, allowed: set[str], label: str) -> dict[str, Any]:
    item = _require_dict(value, label)
    _strict_keys(item, allowed, label)
    return item


def _extract_recent(raw: Mapping[str, Any], index_label: str) -> tuple[float, int, str] | None:
    nested_name = next((name for name in ("recent", "rolling", "rolling_metric") if name in raw), None)
    if nested_name is not None:
        nested = _validate_metric_object(raw[nested_name], RECENT_FIELDS, f"{index_label}.{nested_name}")
        rate_value = nested.get("rate")
        n_value = nested.get("n", nested.get("sample_count", nested.get("count")))
        source_label = nested.get("source_label") or f"{nested_name}.rate"
        source_label = _string(source_label, f"{index_label}.{nested_name}.source_label")
    else:
        rate_value = raw.get("recent_rate", raw.get("rate"))
        n_value = raw.get("recent_n", raw.get("recent_sample_count", raw.get("n", raw.get("sample_count"))))
        source_label = raw.get("source_label") or "recent.rate"
        source_label = _string(source_label, f"{index_label}.source_label")
    if rate_value is None and (n_value is None or n_value == 0):
        return None
    if rate_value is None or n_value is None:
        raise SourceSchemaError(f"{index_label} recent rate and sample count must be provided together")
    rate = _number(rate_value, f"{index_label}.recent.rate", minimum=0.0, maximum=1.0)
    n = _integer(n_value, f"{index_label}.recent.n", minimum=1)
    return rate, n, source_label


def _extract_cumulative(raw: Mapping[str, Any], index_label: str) -> tuple[int, int, str] | None:
    nested_name = "cumulative" if "cumulative" in raw else None
    if nested_name is not None:
        nested = _validate_metric_object(raw[nested_name], CUMULATIVE_FIELDS, f"{index_label}.cumulative")
        passed_value = _first_present(nested, "passed", "pass_count", "successes", "total_p")
        total_value = _first_present(nested, "total", "total_count", "total_n")
        source_label = nested.get("source_label") or "cumulative.passed/cumulative.total"
        source_label = _string(source_label, f"{index_label}.cumulative.source_label")
    else:
        passed_value = _first_present(raw, "cumulative_passed", "passed", "total_p")
        total_value = _first_present(raw, "cumulative_total", "total", "total_n")
        source_label = raw.get("source_label") or "cumulative.passed/cumulative.total"
        source_label = _string(source_label, f"{index_label}.source_label")
    if passed_value is None and total_value is None:
        return None
    if passed_value is None or total_value is None:
        raise SourceSchemaError(f"{index_label} cumulative numerator and denominator must be provided together")
    passed = _integer(passed_value, f"{index_label}.cumulative.passed", minimum=0)
    total = _integer(total_value, f"{index_label}.cumulative.total", minimum=0)
    if passed > total:
        raise SourceSchemaError(f"{index_label} cumulative passed cannot exceed total")
    if total == 0:
        return None
    return passed, total, source_label


def _validate_table_metadata(payload: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    meta = _require_dict(payload.get("meta", {}), "Codex Radar table.meta")
    _strict_keys(meta, TABLE_META_FIELDS, "Codex Radar table.meta")
    return dict(payload), meta


def _validate_live_table_benchmark(value: Any, label: str) -> None:
    item = _require_dict(value, label)
    _strict_keys(item, LIVE_TABLE_BENCHMARK_FIELDS, label)
    _string(item.get("id"), f"{label}.id")
    for field_name in ("title", "short_title", "description", "scoring_mode", "score_label", "reference_task_id", "reference_url"):
        if item.get(field_name) is not None:
            _string(item[field_name], f"{label}.{field_name}")
    for field_name in ("task_count", "model_config_count"):
        if item.get(field_name) is not None:
            _integer(item[field_name], f"{label}.{field_name}", minimum=0)
    if item.get("rolling_window") is not None:
        _integer(item["rolling_window"], f"{label}.rolling_window", minimum=1)
    if item.get("default") is not None and not isinstance(item["default"], bool):
        raise SourceSchemaError(f"{label}.default must be a boolean")
    task_bundle = item.get("task_bundle")
    if task_bundle is not None:
        task_bundle = _require_dict(task_bundle, f"{label}.task_bundle")
        _strict_keys(task_bundle, {"url", "sha256", "bytes", "format"}, f"{label}.task_bundle")
        for field_name in ("url", "sha256", "format"):
            if task_bundle.get(field_name) is not None:
                _string(task_bundle[field_name], f"{label}.task_bundle.{field_name}")
        if task_bundle.get("bytes") is not None:
            _integer(task_bundle["bytes"], f"{label}.task_bundle.bytes", minimum=0)


def _validate_live_table_root(payload: Mapping[str, Any]) -> None:
    """Validate the explicitly observed object-keyed Codex Radar table envelope."""

    if not isinstance(payload.get("cells"), dict):
        return
    _integer(payload.get("schema"), "Codex Radar table.schema", minimum=1)
    _string(payload.get("benchmark_id"), "Codex Radar table.benchmark_id")
    benchmarks = payload.get("benchmarks")
    if not isinstance(benchmarks, list) or not benchmarks:
        raise SourceSchemaError("Codex Radar live table.benchmarks must be a non-empty array")
    for index, benchmark in enumerate(benchmarks):
        _validate_live_table_benchmark(benchmark, f"Codex Radar table.benchmarks[{index}]")
    combos = payload.get("combos")
    if not isinstance(combos, list) or not combos:
        raise SourceSchemaError("Codex Radar live table.combos must be a non-empty array")
    for index, combo in enumerate(combos):
        combo = _require_dict(combo, f"Codex Radar table.combos[{index}]")
        _strict_keys(combo, LIVE_TABLE_COMBO_FIELDS, f"Codex Radar table.combos[{index}]")
        _string(combo.get("model"), f"Codex Radar table.combos[{index}].model")
        _string(combo.get("effort"), f"Codex Radar table.combos[{index}].effort")
        for field_name in ("provider", "agent", "agent_version", "billing_mode"):
            if combo.get(field_name) is not None:
                _string(combo[field_name], f"Codex Radar table.combos[{index}].{field_name}")
        for field_name in ("manual_only",):
            if combo.get(field_name) is not None and not isinstance(combo[field_name], bool):
                raise SourceSchemaError(f"Codex Radar table.combos[{index}].{field_name} must be a boolean")
    tier_windows = payload.get("tier_windows_usd")
    if not isinstance(tier_windows, dict):
        raise SourceSchemaError("Codex Radar live table.tier_windows_usd must be an object")
    _strict_keys(tier_windows, {"plus", "pro-5x", "pro-20x"}, "Codex Radar table.tier_windows_usd")
    for key, value in tier_windows.items():
        _number(value, f"Codex Radar table.tier_windows_usd.{key}", minimum=0.0)
    token_pricing = _require_dict(payload.get("token_pricing"), "Codex Radar table.token_pricing")
    _strict_keys(token_pricing, {"version", "observed_at", "basis", "source", "usd_per_million"}, "Codex Radar table.token_pricing")
    for field_name in ("version", "basis", "source"):
        _string(token_pricing.get(field_name), f"Codex Radar table.token_pricing.{field_name}")
    _datetime(token_pricing.get("observed_at"), "Codex Radar table.token_pricing.observed_at", required=True)
    usd_per_million = _require_dict(token_pricing.get("usd_per_million"), "Codex Radar table.token_pricing.usd_per_million")
    for model_id, pricing in usd_per_million.items():
        _string(model_id, "Codex Radar table.token_pricing model")
        pricing = _require_dict(pricing, f"Codex Radar table.token_pricing.usd_per_million.{model_id}")
        _strict_keys(pricing, {"input", "cached_input", "output"}, f"Codex Radar table.token_pricing.usd_per_million.{model_id}")
        for field_name in ("input", "cached_input", "output"):
            _number(pricing.get(field_name), f"Codex Radar table.token_pricing.usd_per_million.{model_id}.{field_name}", minimum=0.0)
    for field_name in ("baseline_generated_at", "discrimination_generated_at", "idle_mult_credit_before"):
        if payload.get(field_name) is not None:
            _datetime(payload[field_name], f"Codex Radar table.{field_name}")
    for field_name in ("discrimination_method", "scoring_mode", "score_label", "benchmark_policy_version"):
        if payload.get(field_name) is not None:
            _string(payload[field_name], f"Codex Radar table.{field_name}")
    for field_name in ("reopen_after_hours", "idle_mult_credit_hours"):
        if payload.get(field_name) is not None:
            _number(payload[field_name], f"Codex Radar table.{field_name}", minimum=0.0)
    for field_name in ("online_volunteers", "k"):
        if payload.get(field_name) is not None:
            _integer(payload[field_name], f"Codex Radar table.{field_name}", minimum=0)
    if payload.get("rolling_window") is not None and _integer(payload["rolling_window"], "Codex Radar table.rolling_window", minimum=1) != QUALIFIED_ROLLING_WINDOW:
        raise SourceSchemaError("Codex Radar live table rolling_window changed from qualified value 3")


def _validate_live_cell_fields(value: Mapping[str, Any], label: str) -> None:
    """Validate current cell-native fields without interpreting them as intelligence."""

    _strict_keys(value, LIVE_TABLE_CELL_FIELDS | {"task_id", "task", "model_id", "model", "model_label", "model_name", "effort", "effort_label", "reasoning_effort", "revision"}, label)
    for field_name in ("st", "src", "agent", "agent_version", "provider", "billing_mode", "reopen_results_before", "expires_at", "last_graded_at"):
        if value.get(field_name) is not None:
            _string(value[field_name], f"{label}.{field_name}")
    for field_name in ("last_graded_at", "reopen_results_before", "expires_at"):
        if value.get(field_name) is not None:
            _datetime(value[field_name], f"{label}.{field_name}")
    for field_name in ("n", "p", "total_n", "total_p", "ns", "min"):
        if value.get(field_name) is not None:
            _integer(value[field_name], f"{label}.{field_name}", minimum=0)
    for field_name in ("score_sum", "rate", "total_score", "mult", "last_points", "cost", "reopen_after_hours"):
        if value.get(field_name) is not None:
            _number(value[field_name], f"{label}.{field_name}", minimum=0.0, maximum=1.0 if field_name == "rate" else None)
    for field_name in ("manual_only", "cost_is_estimate"):
        if value.get(field_name) is not None and not isinstance(value[field_name], bool):
            raise SourceSchemaError(f"{label}.{field_name} must be a boolean")
    for field_name in ("base", "ran_by", "holders"):
        if value.get(field_name) is not None and not isinstance(value[field_name], list):
            raise SourceSchemaError(f"{label}.{field_name} must be an array")
    if value.get("by") is not None:
        _require_dict(value["by"], f"{label}.by")


def _composite_cell_key(value: Any, label: str) -> tuple[str, str, str]:
    if not isinstance(value, str) or value.count("|") != 2:
        raise SourceSchemaError(f"{label} must be task|model|effort")
    parts = value.split("|")
    if any(not isinstance(part, str) or not part for part in parts):
        raise SourceSchemaError(f"{label} must contain non-empty task, model, and effort")
    return parts[0], parts[1], parts[2]


def _cross_check_composite_identity(raw: Mapping[str, Any], expected: tuple[str, str, str], label: str) -> None:
    task_id, model_id, effort = expected
    for field_name in ("task_id", "task"):
        if field_name in raw:
            actual, _, _ = _source_object_id(
                raw[field_name],
                f"{label}.{field_name}",
                require_consistent_aliases=True,
            )
            if actual != task_id:
                raise SourceSchemaError(f"{label}.{field_name} disagrees with composite key")
    for field_name in ("model_id", "model"):
        if field_name in raw:
            actual, _, _ = _source_object_id(
                raw[field_name],
                f"{label}.{field_name}",
                require_consistent_aliases=True,
            )
            if actual != model_id:
                raise SourceSchemaError(f"{label}.{field_name} disagrees with composite key")
    for field_name in ("effort", "effort_label", "reasoning_effort"):
        if field_name in raw:
            actual = _string(raw[field_name], f"{label}.{field_name}")
            if actual != effort:
                raise SourceSchemaError(f"{label}.{field_name} disagrees with composite key")


def _extract_table_records(payload: Mapping[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    table_wrapper = payload.get("table")
    if table_wrapper is not None:
        table_wrapper = _require_dict(table_wrapper, "Codex Radar table.table")
        _strict_keys(table_wrapper, {"rows", "data", "cells", "records", "columns"}, "Codex Radar table.table")
        source = table_wrapper
    else:
        source = payload
    candidates = [name for name in ("rows", "data", "cells", "records") if name in source]
    if len(candidates) != 1:
        raise SourceSchemaError("Codex Radar table must contain exactly one record array")
    records = source[candidates[0]]
    if candidates[0] == "cells" and isinstance(records, dict):
        flattened = []
        for key in sorted(records):
            expected = _composite_cell_key(key, f"Codex Radar table.cells key {key!r}")
            cell = _require_dict(records[key], f"Codex Radar table.cells[{key!r}]")
            _validate_live_cell_fields(cell, f"Codex Radar table.cells[{key!r}]")
            _cross_check_composite_identity(cell, expected, f"Codex Radar table.cells[{key!r}]")
            row = dict(cell)
            row.setdefault("task_id", expected[0])
            row.setdefault("model_id", expected[1])
            row.setdefault("effort", expected[2])
            flattened.append(row)
        records = flattened
    elif not isinstance(records, list):
        raise SourceSchemaError("Codex Radar table records must be an array")
    columns = source.get("columns", [])
    if columns:
        if not isinstance(columns, list) or not all(isinstance(item, str) and item for item in columns):
            raise SourceSchemaError("Codex Radar table.columns must be a non-empty string array")
    flattened: list[dict[str, Any]] = []
    task_definitions: list[dict[str, Any]] = []
    for index, raw in enumerate(records):
        if isinstance(raw, list):
            if not columns or len(raw) != len(columns):
                raise SourceSchemaError(f"table record[{index}] array does not match columns")
            raw = dict(zip(columns, raw))
        row = _require_dict(raw, f"Codex Radar table record[{index}]")
        _strict_keys(row, TABLE_ROW_FIELDS, f"Codex Radar table record[{index}]")
        nested_cells = row.get("cells")
        if nested_cells is None:
            flattened.append(row)
            continue
        if not isinstance(nested_cells, list):
            raise SourceSchemaError(f"table record[{index}].cells must be an array")
        inherited = {key: row[key] for key in ("model", "model_id", "model_label", "model_name", "effort", "effort_label", "reasoning_effort", "harness", "harness_version") if key in row}
        for cell_index, cell in enumerate(nested_cells):
            cell = _require_dict(cell, f"Codex Radar table record[{index}].cells[{cell_index}]")
            merged = dict(inherited)
            merged.update(cell)
            _strict_keys(merged, TABLE_ROW_FIELDS, f"Codex Radar table record[{index}].cells[{cell_index}]")
            flattened.append(merged)
    task_list = payload.get("tasks")
    if task_list is not None:
        if not isinstance(task_list, list):
            raise SourceSchemaError("Codex Radar table.tasks must be an array")
        for index, task in enumerate(task_list):
            task = _require_dict(task, f"Codex Radar table.tasks[{index}]")
            _strict_keys(task, LIVE_TABLE_TASK_FIELDS, f"Codex Radar table.tasks[{index}]")
            for field_name in ("id", "task_id", "revision", "label", "name", "slug", "title", "language", "repo", "category"):
                if task.get(field_name) is not None:
                    _string(task[field_name], f"Codex Radar table.tasks[{index}].{field_name}")
            discrimination = task.get("discrimination")
            if discrimination is not None:
                discrimination = _require_dict(discrimination, f"Codex Radar table.tasks[{index}].discrimination")
                _strict_keys(discrimination, LIVE_TABLE_DISCRIMINATION_FIELDS, f"Codex Radar table.tasks[{index}].discrimination")
                for field_name, value in discrimination.items():
                    if field_name == "cells":
                        _integer(value, f"Codex Radar table.tasks[{index}].discrimination.cells", minimum=0)
                    elif field_name == "samples":
                        _integer(value, f"Codex Radar table.tasks[{index}].discrimination.samples", minimum=0)
                    else:
                        _number(value, f"Codex Radar table.tasks[{index}].discrimination.{field_name}")
            task_definitions.append(task)
    declared_task_count = _first_present(payload.get("meta", {}) if isinstance(payload.get("meta", {}), dict) else {}, "task_count")
    if declared_task_count is not None:
        _integer(declared_task_count, "table.meta.task_count", minimum=1)
    return flattened, task_definitions


class CodexRadarTableAdapter:
    """Normalize a benchmark-scoped table into observations or PendingEvidence."""

    def __init__(self, identity_index: IdentityIndex, catalog: CodexRadarCatalog | None = None):
        self.identity_index = identity_index
        self.catalog = catalog

    def normalize(self, envelope: SourceEnvelope, *, benchmark_id: str | None = None) -> IngestionArtifact:
        payload = _require_dict(envelope.payload, "Codex Radar table")
        _strict_keys(payload, TABLE_ROOT_FIELDS, "Codex Radar table")
        _validate_live_table_root(payload)
        live_shape = isinstance(payload.get("cells"), dict)
        if "schema" in payload and "cells" in payload and not live_shape:
            raise SourceSchemaError("Codex Radar live table.cells must be an object keyed by task|model|effort")
        _datetime(envelope.fetched_at, "fetched_at", required=True)
        _payload, meta = _validate_table_metadata(payload)
        table_benchmark = payload.get("benchmark", meta.get("benchmark"))
        table_benchmark_id: str | None
        table_benchmark_label: str | None = None
        table_benchmark_version: str | None = None
        table_policy_version: str | None = None
        if isinstance(table_benchmark, dict):
            _strict_keys(table_benchmark, {"id", "benchmark_id", "name", "label", "version", "benchmark_version", "policy_version", "rolling_window", "rolling_window_size", "rolling_window_unit", "snapshot_id"}, "Codex Radar table.benchmark")
            table_benchmark_id = _string(_first_present(table_benchmark, "benchmark_id", "id"), "table.benchmark.id")
            table_benchmark_label = _string(_first_present(table_benchmark, "label", "name"), "table.benchmark.label", required=False)
            table_benchmark_version = _string(_first_present(table_benchmark, "version", "benchmark_version"), "table.benchmark.version", required=False)
            table_policy_version = _string(table_benchmark.get("policy_version"), "table.benchmark.policy_version", required=False)
            nested_window = _first_present(table_benchmark, "rolling_window", "rolling_window_size")
        elif table_benchmark is None:
            table_benchmark_id = None
            nested_window = None
        else:
            table_benchmark_id = _string(table_benchmark, "table.benchmark")
            nested_window = None
        candidates = [
            _string(payload.get("benchmark_id"), "table.benchmark_id", required=False),
            _string(meta.get("benchmark_id"), "table.meta.benchmark_id", required=False),
            table_benchmark_id,
            benchmark_id,
        ]
        chosen_ids = {value for value in candidates if value is not None}
        if len(chosen_ids) > 1:
            raise SourceSchemaError("table benchmark IDs disagree")
        chosen_benchmark_id = next(iter(chosen_ids), None)
        if chosen_benchmark_id is None:
            raise SourceSchemaError("table benchmark ID is required")
        descriptor = self.catalog.by_id(chosen_benchmark_id) if self.catalog else None
        if self.catalog and descriptor is None:
            raise SourceSchemaError(f"table benchmark is not present in catalog: {chosen_benchmark_id}")
        version = table_benchmark_version or _string(payload.get("version"), "table.version", required=False) or _string(meta.get("version"), "table.meta.version", required=False) or (descriptor.version if descriptor and descriptor.version is not None else UNKNOWN)
        policy_version = table_policy_version or _string(payload.get("policy_version"), "table.policy_version", required=False) or _string(payload.get("benchmark_policy_version"), "table.benchmark_policy_version", required=False) or _string(meta.get("policy_version"), "table.meta.policy_version", required=False) or (descriptor.policy_version if descriptor else None)
        if descriptor:
            if descriptor.version is not None and version != descriptor.version:
                raise SourceSchemaError("table benchmark version disagrees with catalog")
            if descriptor.policy_version is not None and policy_version != descriptor.policy_version:
                raise SourceSchemaError("table benchmark policy_version disagrees with catalog")
        rolling_window_value = nested_window
        if rolling_window_value is None:
            rolling_window_value = _first_present(payload, "rolling_window", "rolling_window_size")
        if rolling_window_value is None:
            rolling_window_value = _first_present(meta, "rolling_window", "rolling_window_size")
        if rolling_window_value is None and descriptor:
            rolling_window_value = descriptor.rolling_window
        for candidate_window, candidate_label in (
            (_first_present(payload, "rolling_window", "rolling_window_size"), "table.rolling_window"),
            (_first_present(meta, "rolling_window", "rolling_window_size"), "table.meta.rolling_window"),
            (nested_window, "table.benchmark.rolling_window"),
        ):
            if candidate_window is not None and _integer(candidate_window, candidate_label, minimum=1) != QUALIFIED_ROLLING_WINDOW:
                raise SourceSchemaError(f"{candidate_label} changed from qualified value 3")
        rolling_window = QUALIFIED_ROLLING_WINDOW if rolling_window_value is None else _integer(rolling_window_value, "table.rolling_window", minimum=1)
        if rolling_window != QUALIFIED_ROLLING_WINDOW:
            raise SourceSchemaError("table rolling_window changed from qualified value 3")
        rolling_unit = _first_present(payload, "rolling_window_unit") or _first_present(meta, "rolling_window_unit") or (descriptor.rolling_window_unit if descriptor else None)
        if rolling_unit is not None:
            rolling_unit = _string(rolling_unit, "table.rolling_window_unit")
            if rolling_unit not in {"run", "runs"}:
                raise SourceSchemaError(f"table rolling_window_unit has unsupported value: {rolling_unit}")
        aggregate_as_of = _datetime(_first_present(payload, "source_generated_at", "generated_at", "as_of", "baseline_generated_at"), "table aggregate time")
        meta_as_of = _datetime(_first_present(meta, "source_generated_at", "generated_at", "as_of"), "table.meta aggregate time")
        descriptor_as_of = descriptor.aggregate_as_of if descriptor else None
        if aggregate_as_of and meta_as_of and aggregate_as_of != meta_as_of:
            raise SourceSchemaError("table aggregate times disagree")
        aggregate_as_of = aggregate_as_of or meta_as_of or descriptor_as_of
        source_snapshot_id = _string(_first_present(payload, "snapshot_id"), "table.snapshot_id", required=False) or _string(meta.get("snapshot_id"), "table.meta.snapshot_id", required=False) or (descriptor.source_snapshot_id if descriptor else None)
        source_schema_fingerprint = _source_schema_fingerprint("codex-radar-table", payload)
        payload_sha256 = _payload_digest(envelope)
        records, task_definitions = _extract_table_records(payload)
        task_ids_from_definitions: set[str] = set()
        for index, task in enumerate(task_definitions):
            task_identity = {key: task[key] for key in ("id", "task_id", "label", "name", "revision", "slug") if key in task}
            task_id, _, _ = _source_object_id(task_identity, f"table.tasks[{index}]")
            if task_id in task_ids_from_definitions:
                raise SourceSchemaError(f"table.tasks contains duplicate task id: {task_id}")
            task_ids_from_definitions.add(task_id)
        counters = _SourceCounters()
        artifact = IngestionArtifact(
            source_status={f"{SOURCE_ID}/{chosen_benchmark_id}": "ok"},
            source_metadata={f"{SOURCE_ID}/{chosen_benchmark_id}": {
                "adapter_version": ADAPTER_VERSION,
                "source_class": SOURCE_CLASS,
                "acquisition": ACQUISITION,
                "authority": AUTHORITY,
                "capability_authority": False,
                "mapping_authority": False,
                "routing_authority": False,
                "payload_digest": payload_sha256,
                "source_schema_fingerprint": source_schema_fingerprint,
                "catalog_payload_digest": self.catalog.payload_sha256 if self.catalog else None,
                "catalog_schema_fingerprint": self.catalog.source_schema_fingerprint if self.catalog else None,
                "record_count": 0,
                "pending_count": 0,
                "task_count": len(task_ids_from_definitions),
                "rolling_window": QUALIFIED_ROLLING_WINDOW,
                "rolling_window_unit": QUALIFIED_ROLLING_WINDOW_UNIT,
                "aggregate_as_of": aggregate_as_of,
                "source_snapshot_id": source_snapshot_id,
            }},
        )
        if live_shape:
            live_metadata = artifact.source_metadata[f"{SOURCE_ID}/{chosen_benchmark_id}"]
            live_metadata.update({
                "policy_version": policy_version,
                "catalog_default_benchmark": self.catalog.default_benchmark if self.catalog else None,
                "source_times": {
                    key: payload[key]
                    for key in ("baseline_generated_at", "discrimination_generated_at")
                    if payload.get(key) is not None
                },
            })
        if self.catalog:
            catalog_meta = artifact.source_metadata[f"{SOURCE_ID}/{chosen_benchmark_id}"]
            catalog_meta["benchmark_catalog"] = [
                {"id": item.benchmark_id, "label": item.label, "version": item.version, "policy_version": item.policy_version}
                for item in self.catalog.benchmarks
            ]
        seen_cells: dict[tuple[str, str, str], str] = {}
        unresolved_seen: set[str] = set()
        for index, raw in enumerate(records):
            counters.cells_seen += 1
            label = f"table record[{index}]"
            task_id, model_id, model_label, effort, task_revision = _cell_identity(raw)
            if task_ids_from_definitions and task_id not in task_ids_from_definitions:
                raise SourceSchemaError(f"table cell task id is absent from declared task set: {task_id}")
            cell_key = (task_id, model_id, effort)
            cell_semantic = _stable_json(raw)
            if cell_key in seen_cells:
                if seen_cells[cell_key] != cell_semantic:
                    raise SourceSchemaError(f"conflicting duplicate task/model/effort cell: {'|'.join(cell_key)}")
                counters.cells_seen -= 1
                continue
            seen_cells[cell_key] = cell_semantic
            status = raw.get("status")
            source_status = raw.get("st")
            if status is not None and source_status is not None and status != source_status:
                raise SourceSchemaError(f"{label}.status and {label}.st disagree")
            status = status if status is not None else source_status
            if status is not None:
                status = _string(status, f"{label}.status")
                if status not in KNOWN_CELL_STATUSES:
                    raise SourceSchemaError(f"{label}.status has unsupported value: {status}")
                counters.statuses[status] = counters.statuses.get(status, 0) + 1
            recent = _extract_recent(raw, label)
            cumulative = _extract_cumulative(raw, label)
            if raw.get("iq") is not None:
                _number(raw["iq"], f"{label}.iq")
                counters.source_derived_fields.add("iq")
            for field_name in ("weight", "multiplier", "min", "cost", "cost_estimate", "p", "score_sum", "total_p", "total_n", "total_score", "mult", "ns", "last_points", "src"):
                if raw.get(field_name) is not None:
                    if field_name in {"p", "total_p", "total_n", "ns"}:
                        _integer(raw[field_name], f"{label}.{field_name}", minimum=0)
                    elif field_name == "src":
                        _string(raw[field_name], f"{label}.{field_name}")
                    else:
                        _number(raw[field_name], f"{label}.{field_name}", minimum=0.0)
                    counters.source_derived_fields.add(field_name)
            if recent is None and cumulative is None:
                counters.skipped_cells += 1
                continue
            counters.scored_cells += 1
            source_as_of = _datetime(_first_present(raw, "aggregate_as_of", "as_of"), f"{label}.as_of") or aggregate_as_of
            observed_at = _datetime(_first_present(raw, "graded_at", "graded_timestamp", "source_timestamp", "observed_at", "last_graded_at"), f"{label}.observed_at")
            window_start = _datetime(raw.get("window_start"), f"{label}.window_start")
            window_end = _datetime(raw.get("window_end"), f"{label}.window_end")
            if window_start and window_end and datetime.fromisoformat(window_start.replace("Z", "+00:00")) > datetime.fromisoformat(window_end.replace("Z", "+00:00")):
                raise SourceSchemaError(f"{label} window_start is after window_end")
            harness_label = _string(raw.get("harness"), f"{label}.harness", required=False)
            harness_version = _string(raw.get("harness_version"), f"{label}.harness_version", required=False)
            task_ref = {"task_id": task_id, "identity_state": "source_local", "revision": task_revision}
            harness_ref = {"harness_id": None, "harness_version": None, "source_label": harness_label}
            invocation = {
                "reasoning_config": UNKNOWN,
                "harness": UNKNOWN,
                "harness_version": None,
                "effort_label": effort,
                "provider_ref": None,
            }
            benchmark_value = {
                "id": chosen_benchmark_id,
                "version": version,
                "policy_version": policy_version,
                "source_label": table_benchmark_label or (descriptor.label if descriptor else chosen_benchmark_id),
                "harness": harness_label,
            }
            temporal = {
                "aggregate_as_of": source_as_of,
                "observed_at": observed_at,
                "window_start": window_start,
                "window_end": window_end,
            }
            binding = self.identity_index.resolve(SOURCE_ID, model_id)
            if binding is not None and binding.mapping_basis == "heuristic":
                raise SourceSchemaError("heuristic identity alias reached Codex Radar normalization")
            if binding is None and model_id not in unresolved_seen:
                unresolved_seen.add(model_id)
                artifact.unresolved_identities.append({
                    "schema_version": SCHEMA_VERSION,
                    "seen_as": model_id,
                    "surface": SOURCE_ID,
                    "appeared_in": f"{SOURCE_ID}/{chosen_benchmark_id}",
                    "note": "No exact accepted canonical alias; display labels, provider guesses, route guesses, and version guesses were not used.",
                })
            metric_values: list[_MetricObservation] = []
            if recent is not None:
                rate, n, source_label = recent
                metric_values.append(_MetricObservation(
                    kind="pass_rate", value=rate, unit="fraction", n=n, source_label=source_label,
                    aggregation={"kind": "rolling_count", "window_size": QUALIFIED_ROLLING_WINDOW, "window_unit": QUALIFIED_ROLLING_WINDOW_UNIT, "population_n": n},
                ))
            if cumulative is not None:
                passed, total, source_label = cumulative
                metric_values.append(_MetricObservation(
                    kind="pass_rate", value=passed / total, unit="fraction", n=total, source_label=source_label,
                    aggregation={"kind": "cumulative", "window_size": None, "window_unit": None, "population_n": total},
                ))
            for metric_index, metric in enumerate(metric_values):
                metric_value = {"kind": metric.kind, "value": metric.value, "unit": metric.unit, "n": metric.n, "stddev": None, "source_label": metric.source_label}
                identity_context = {
                    "benchmark": benchmark_value,
                    "task_ref": task_ref,
                    "model_id": model_id,
                    "effort": effort,
                    "metric": metric_value,
                    "aggregation": metric.aggregation,
                    "temporal": temporal,
                }
                record_id = _record_id("codex-radar-cell", identity_context)
                provenance = _provenance(
                    record_id=record_id,
                    envelope=envelope,
                    source_identity_seen=model_id,
                    resolved_to=binding.model_key if binding else None,
                    mapping_basis=binding.mapping_basis if binding else "exact_id",
                    attribution="Codex Radar public API table; execution result preserved as source observation only.",
                    aggregate_as_of=source_as_of,
                    payload_sha256=payload_sha256,
                    source_schema_fingerprint=source_schema_fingerprint,
                    source_snapshot_id=source_snapshot_id,
                )
                artifact.provenance.append(provenance)
                observation_or_pending = {
                    "schema_version": SCHEMA_VERSION,
                    "harness_ref": harness_ref,
                    "task_ref": task_ref,
                    "invocation_profile": invocation,
                    "benchmark": benchmark_value,
                    "metric": metric_value,
                    "aggregation": metric.aggregation,
                    "temporal": temporal,
                    "as_of": source_as_of,
                    "fetched_at": envelope.fetched_at,
                    "attribution": "Codex Radar public API table; execution result preserved as source observation only.",
                    "provenance_ref": provenance["provenance_ref"],
                }
                if binding is None:
                    pending_identity = {"source_id": model_id, "source_identity_label": model_label, **observation_or_pending}
                    pending_id = _record_id("pending-codex-radar", pending_identity)
                    artifact.pending_evidence.append({
                        "pending_id": pending_id,
                        "source_identity_label": model_label,
                        "source_id": model_id,
                        **observation_or_pending,
                    })
                    counters.pending_emitted += 1
                else:
                    subject = {
                        "model_key": binding.model_key,
                        "release": binding.release["tag"] if binding.release else None,
                        "surface_ref": {"surface_kind": "aggregator", "surface": SOURCE_ID},
                        "identity_confidence": binding.confidence if binding.confidence in {"HIGH", "MEDIUM", "LOW", "UNKNOWN"} else "UNKNOWN",
                    }
                    observation = {
                        "schema_version": SCHEMA_VERSION,
                        "obs_id": "",
                        "subject": subject,
                        "source": f"{SOURCE_ID}/{chosen_benchmark_id}",
                        **observation_or_pending,
                    }
                    observation["obs_id"] = _record_id("obs-codex-radar", {key: value for key, value in observation.items() if key not in {"obs_id", "fetched_at"}})
                    artifact.observations.append(observation)
                    counters.observations_emitted += 1
        declared_task_count = meta.get("task_count")
        if declared_task_count is not None and _integer(declared_task_count, "table.meta.task_count", minimum=1) != len({key[0] for key in seen_cells}):
            raise SourceSchemaError("table task_count does not match the exact source task identities")
        if task_definitions and len(task_definitions) != len({key[0] for key in seen_cells}):
            raise SourceSchemaError("table.tasks count does not match the exact source task identities")
        source_meta = artifact.source_metadata[f"{SOURCE_ID}/{chosen_benchmark_id}"]
        source_meta.update({
            "record_count": len(artifact.observations),
            "pending_count": len(artifact.pending_evidence),
            "cells_seen": counters.cells_seen,
            "scored_cells": counters.scored_cells,
            "skipped_cells": counters.skipped_cells,
            "status_counts": dict(sorted(counters.statuses.items())),
            "source_derived_fields": sorted(counters.source_derived_fields),
        })
        return artifact.sorted_copy()


def normalize_codex_radar_payloads(
    *,
    catalog_payload: Mapping[str, Any],
    table_payload: Mapping[str, Any],
    identity_index: IdentityIndex,
    benchmark_id: str | None = None,
    fetched_at: str,
    catalog_fetched_at: str | None = None,
    table_raw_body: str | None = None,
    catalog_raw_body: str | None = None,
) -> IngestionArtifact:
    """Normalize one deterministic catalog/table pair in memory."""

    catalog = CodexRadarCatalogAdapter().normalize(SourceEnvelope(
        source_id=SOURCE_ID,
        endpoint=BENCHMARKS_ENDPOINT,
        payload=catalog_payload,
        fetched_at=catalog_fetched_at or fetched_at,
        raw_body=catalog_raw_body,
    ))
    chosen_benchmark_id = benchmark_id
    if chosen_benchmark_id is None:
        table_benchmark = table_payload.get("benchmark") if isinstance(table_payload, Mapping) else None
        if isinstance(table_benchmark, str):
            chosen_benchmark_id = table_benchmark
        elif isinstance(table_benchmark, dict):
            chosen_benchmark_id = _first_present(table_benchmark, "benchmark_id", "id")
        if chosen_benchmark_id is None:
            root_id = table_payload.get("benchmark_id") if isinstance(table_payload, Mapping) else None
            chosen_benchmark_id = root_id if isinstance(root_id, str) else None
    if not isinstance(chosen_benchmark_id, str) or not chosen_benchmark_id:
        if len(catalog.benchmarks) != 1:
            raise SourceSchemaError("benchmark_id is required when catalog contains multiple benchmarks")
        chosen_benchmark_id = catalog.benchmarks[0].benchmark_id
    table = CodexRadarTableAdapter(identity_index, catalog).normalize(SourceEnvelope(
        source_id=SOURCE_ID,
        endpoint=table_endpoint(chosen_benchmark_id),
        payload=table_payload,
        fetched_at=fetched_at,
        raw_body=table_raw_body,
    ), benchmark_id=chosen_benchmark_id)
    catalog_metadata = table.source_metadata[f"{SOURCE_ID}/{chosen_benchmark_id}"]
    catalog_metadata["catalog_fetched_at"] = catalog_fetched_at or fetched_at
    return table.sorted_copy()


def _identity_collision_findings(object_type: str, objects: Iterable[dict[str, Any]], identity_field: str) -> list[str]:
    findings: list[str] = []
    first_by_id: dict[str, str] = {}
    for index, item in enumerate(objects):
        identity = item.get(identity_field)
        if not isinstance(identity, str):
            continue
        semantic = _stable_json(item)
        previous = first_by_id.get(identity)
        if previous is None:
            first_by_id[identity] = semantic
        elif previous != semantic:
            findings.append(f"{object_type}[{index}]: {object_type.upper()}_ID_COLLISION: {identity}")
    return findings


def validate_codex_radar_artifact(artifact: IngestionArtifact, validator: LocalSchemaValidator | None = None) -> list[str]:
    """Validate canonical output using the shared schema and pending policy."""

    validator = validator or LocalSchemaValidator()
    value = artifact.sorted_copy()
    findings: list[str] = []
    findings.extend(finding.format() for finding in finite_numeric_findings(value.semantic_value()))
    if findings:
        return sorted(findings)
    pending = canonicalize_pending_evidence(value.pending_evidence)
    findings.extend(f"PendingEvidence: PENDING_EVIDENCE_ID_COLLISION: {item}" for item in pending.collisions)
    provenance_by_ref = {item["provenance_ref"]: item for item in value.provenance}
    if len(provenance_by_ref) != len(value.provenance):
        findings.append("$: PROVENANCE_DUPLICATE: duplicate provenance_ref")
    for object_type, objects, schema_name in (
        ("Observation", value.observations, "observation.schema.json"),
        ("PendingEvidence", value.pending_evidence, "pending_evidence.schema.json"),
        ("UnresolvedIdentity", value.unresolved_identities, "unresolved_identity.schema.json"),
        ("Provenance", value.provenance, "provenance.schema.json"),
    ):
        for index, item in enumerate(objects):
            for finding in validator.validate(item, schema_name):
                findings.append(f"{object_type}[{index}] {finding.format()}")
            for finding in sorted_findings(lint_prohibited_fields(item)):
                findings.append(f"{object_type}[{index}] {finding.format()}")
            if object_type in {"Observation", "PendingEvidence"}:
                for finding in lint_execution_observation(item, pending=object_type == "PendingEvidence"):
                    findings.append(f"{object_type}[{index}] {finding.format()}")
    findings.extend(_identity_collision_findings("Observation", value.observations, "obs_id"))
    findings.extend(_identity_collision_findings("PendingEvidence", value.pending_evidence, "pending_id"))
    unresolved_keys = {(item["appeared_in"], item["surface"], item["seen_as"]) for item in value.unresolved_identities}
    for object_type, objects in (("Observation", value.observations), ("PendingEvidence", value.pending_evidence)):
        for index, item in enumerate(objects):
            if item["provenance_ref"] not in provenance_by_ref:
                findings.append(f"{object_type}[{index}]: PROVENANCE_MISSING: {item['provenance_ref']}")
    for provenance in value.provenance:
        if provenance["resolved_to"] is None and not any(
            key[0] == provenance["source_id"] or key[0].startswith(provenance["source_id"] + "/")
            for key in unresolved_keys
            if key[1] == SOURCE_ID and key[2] == provenance["source_identity_seen"]
        ):
            findings.append(f"Provenance[{provenance['provenance_ref']}]: UNRESOLVED_TRACE_MISSING")
    return sorted(findings)


class CodexRadarPromoter(AtomicPromoter):
    """Use the existing atomic JSON layout with Codex-specific validation."""

    def _promotion_error(self, message: str) -> Exception:
        return PromotionError(message)

    def _validate_stored_artifact(self, artifact: IngestionArtifact) -> list[str]:
        return validate_codex_radar_artifact(artifact, self.validator)

    def promote(self, artifact: IngestionArtifact) -> PromotionResult:
        finite_findings = finite_numeric_findings(artifact.semantic_value())
        if finite_findings:
            raise PromotionError(
                "canonical validation failed: " + " | ".join(f.format() for f in finite_findings)
            )
        canonical = canonicalize_pending_evidence(artifact.pending_evidence)
        if canonical.collisions:
            raise PromotionError("pending evidence identity collision: " + ", ".join(canonical.collisions))
        artifact = replace(artifact, pending_evidence=list(canonical.records))
        findings = validate_codex_radar_artifact(artifact, self.validator)
        if findings:
            raise PromotionError("canonical validation failed: " + " | ".join(findings))
        digest = artifact.content_digest()
        previous_digest, _ = self._current()
        if previous_digest == digest:
            return PromotionResult("NO_CHANGE", digest, previous_digest, self.snapshots / digest.removeprefix("sha256:"))
        self.snapshots.mkdir(parents=True, exist_ok=True)
        directory = self.snapshots / digest.removeprefix("sha256:")
        if not directory.exists():
            temporary = self.snapshots / f".codex-radar-stage-{os.getpid()}-{time.time_ns()}"
            temporary.mkdir()
            try:
                self._write_artifact(temporary, artifact, digest)
                os.replace(temporary, directory)
            except Exception:
                if temporary.exists():
                    for child in sorted(temporary.rglob("*"), reverse=True):
                        if child.is_file() or child.is_symlink():
                            child.unlink()
                        elif child.is_dir():
                            child.rmdir()
                    temporary.rmdir()
                raise
        pointer_payload = {"schema_version": SCHEMA_VERSION, "content_digest": digest, "directory": directory.name}
        pointer_tmp = self.root / ".CURRENT.json.tmp"
        self.root.mkdir(parents=True, exist_ok=True)
        pointer_tmp.write_text(_stable_json(pointer_payload) + "\n", encoding="utf-8")
        os.replace(pointer_tmp, self.pointer)
        return PromotionResult("PROMOTED", digest, previous_digest, directory)


class CodexRadarSourceClient:
    """Bounded, unauthenticated, read-only Codex Radar API client."""

    def __init__(
        self,
        identity_index: IdentityIndex,
        working_root: Path | None = None,
        *,
        timeout_seconds: float = 15.0,
        max_retries: int = 2,
        max_retry_delay_seconds: float = 2.0,
        sleep_fn: Callable[[float], None] = time.sleep,
        opener: Callable[..., Any] = urllib.request.urlopen,
    ):
        self.identity_index = identity_index
        self.working_root = working_root
        self.timeout_seconds = timeout_seconds
        self.max_retries = max(0, max_retries)
        self.max_retry_delay_seconds = max(0.0, max_retry_delay_seconds)
        self.sleep_fn = sleep_fn
        self.opener = opener

    def _assert_endpoint(self, endpoint: str) -> None:
        parsed = urlsplit(endpoint)
        if f"{parsed.scheme}://{parsed.netloc}" != API_HOST or parsed.path not in {"/api/v1/benchmarks", "/api/v1/table"}:
            raise FetchError(f"endpoint is outside qualified Codex Radar API: {endpoint}")

    @staticmethod
    def _retry_after(headers: Any) -> float | None:
        if headers is None:
            return None
        value = headers.get("Retry-After") if hasattr(headers, "get") else None
        if value is None:
            return None
        try:
            delay = float(value)
            return max(0.0, delay)
        except (TypeError, ValueError):
            try:
                retry_at = email.utils.parsedate_to_datetime(str(value))
                if retry_at.tzinfo is None:
                    retry_at = retry_at.replace(tzinfo=timezone.utc)
                return max(0.0, (retry_at - datetime.now(timezone.utc)).total_seconds())
            except (TypeError, ValueError, OverflowError):
                return None

    def fetch(self, endpoint: str) -> SourceEnvelope:
        self._assert_endpoint(endpoint)
        headers = {"Accept": "application/json", "User-Agent": "agent-model-intelligence-codex-radar/1.0"}
        last_error = "unknown Codex Radar fetch failure"
        for attempt in range(self.max_retries + 1):
            request = urllib.request.Request(endpoint, headers=headers, method="GET")
            try:
                with self.opener(request, timeout=self.timeout_seconds) as response:
                    status = getattr(response, "status", 200)
                    response_headers = getattr(response, "headers", None)
                    content_type = response_headers.get("Content-Type", "") if response_headers is not None and hasattr(response_headers, "get") else ""
                    body_bytes = response.read()
                if status == 401 or status == 403:
                    raise FetchError("SOURCE_AUTH_REQUIRED: Codex Radar public endpoint requires authentication")
                if status == 429:
                    retry_after = self._retry_after(response_headers)
                    last_error = "HTTP 429 from Codex Radar"
                    if attempt < self.max_retries:
                        self.sleep_fn(min(self.max_retry_delay_seconds, retry_after if retry_after is not None else 0.25 * (2**attempt)))
                        continue
                    break
                if status < 200 or status >= 300:
                    last_error = f"HTTP {status} from Codex Radar"
                    if 500 <= status <= 599 and attempt < self.max_retries:
                        self.sleep_fn(min(self.max_retry_delay_seconds, 0.25 * (2**attempt)))
                        continue
                    break
                if "json" not in content_type.lower():
                    raise FetchError(f"SOURCE_CONTENT_TYPE: Codex Radar returned non-JSON content type {content_type or '<missing>'}")
                try:
                    body = body_bytes.decode("utf-8")
                except UnicodeDecodeError as exc:
                    raise FetchError("SOURCE_ENCODING: Codex Radar response was not UTF-8") from exc
                if body.lstrip().startswith("<"):
                    raise FetchError("SOURCE_HTML: Codex Radar returned HTML instead of JSON")
                payload = _parse_json_body(body, endpoint)
                source_id = SOURCE_ID
                return SourceEnvelope(source_id, endpoint, payload, _now_utc(), raw_body=body)
            except urllib.error.HTTPError as exc:
                if exc.code in {401, 403}:
                    raise FetchError("SOURCE_AUTH_REQUIRED: Codex Radar public endpoint requires authentication") from exc
                retry_after = self._retry_after(getattr(exc, "headers", None))
                last_error = f"HTTP {exc.code} from Codex Radar"
                retryable = exc.code == 429 or 500 <= exc.code <= 599
                if retryable and attempt < self.max_retries:
                    self.sleep_fn(min(self.max_retry_delay_seconds, retry_after if retry_after is not None else 0.25 * (2**attempt)))
                    continue
            except FetchError:
                raise
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last_error = f"NETWORK: {exc}"
                if attempt < self.max_retries:
                    self.sleep_fn(min(self.max_retry_delay_seconds, 0.25 * (2**attempt)))
                    continue
            break
        raise FetchError(last_error)

    def run(self, *, benchmark_id: str) -> IngestionRun:
        try:
            catalog_envelope = self.fetch(BENCHMARKS_ENDPOINT)
            table_envelope = self.fetch(table_endpoint(benchmark_id))
            catalog = CodexRadarCatalogAdapter().normalize(catalog_envelope)
            artifact = CodexRadarTableAdapter(self.identity_index, catalog).normalize(table_envelope, benchmark_id=benchmark_id)
            if self.working_root is None:
                promotion = PromotionResult("VALIDATED", artifact.content_digest(), None, None)
            else:
                promotion = CodexRadarPromoter(self.working_root / "state").promote(artifact)
            return IngestionRun("OK", promotion, artifact)
        except SourceSchemaError as exc:
            previous = _read_previous_digest(self.working_root / "state") if self.working_root else None
            return IngestionRun("FAILED", PromotionResult("FAILED", None, previous, error=str(exc)), error_code="SOURCE_SCHEMA", error=str(exc))
        except FetchError as exc:
            previous = _read_previous_digest(self.working_root / "state") if self.working_root else None
            return IngestionRun("FAILED", PromotionResult("FAILED", None, previous, error=str(exc)), error_code="FETCH", error=str(exc))
        except (PromotionError, OSError) as exc:
            previous = _read_previous_digest(self.working_root / "state") if self.working_root else None
            return IngestionRun("FAILED", PromotionResult("FAILED", None, previous, error=str(exc)), error_code="PROMOTION", error=str(exc))


def _parse_json_body(body: str, endpoint: str) -> Mapping[str, Any]:
    try:
        value = strict_json_loads(body)
    except (json.JSONDecodeError, ValueError) as exc:
        raise FetchError(f"SOURCE_JSON: Codex Radar returned malformed JSON: {endpoint}") from exc
    if not isinstance(value, dict):
        raise FetchError(f"SOURCE_JSON: Codex Radar returned a non-object JSON envelope: {endpoint}")
    return value


def _read_previous_digest(state_root: Path) -> str | None:
    pointer = state_root / "CURRENT.json"
    try:
        value = strict_json_loads(pointer.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError):
        return None
    digest = value.get("content_digest")
    return digest if isinstance(digest, str) else None


# Public aliases for callers that prefer source-specific names.
CodexRadarAdapter = CodexRadarTableAdapter
CodexRadarBenchmarkAdapter = CodexRadarCatalogAdapter
CodexRadarHTTPClient = CodexRadarSourceClient
