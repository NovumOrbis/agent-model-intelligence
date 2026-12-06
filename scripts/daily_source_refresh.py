#!/usr/bin/env python3
"""Local-only daily orchestration for the three V0 source adapters.

The orchestrator calls adapter interfaces, writes their bounded result
envelopes, merges already-normalized canonical objects, and optionally stages a
disposable local candidate.  It contains no source parsing logic and has no
remote publication, commit, push, release, or dispatch path.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from src.contract_validation import (  # noqa: E402
    stable_json as _stable_json,
    finite_numeric_findings,
    lint_prohibited_fields,
    strict_json_dumps,
    strict_json_loads,
)
from src.ingest import SOURCE_RUN_STATUSES, SourceRunResult  # noqa: E402
from src.ingest import artificial_analysis as artificial_analysis_adapter  # noqa: E402
from src.ingest import swe_bench as swe_bench_adapter  # noqa: E402
from src.ingest.aider_polyglot import (  # noqa: E402
    ADAPTER_VERSION as AIDER_ADAPTER_VERSION,
    RIGHTS_REF as AIDER_RIGHTS_REF,
    SOURCE_ID as AIDER_SOURCE_ID,
    acquire_replay,
    load_fixture as load_aider_fixture,
    normalize_rows,
    validate_aider_polyglot_artifact,
)
from src.ingest.openrouter import (  # noqa: E402
    IdentityIndex,
    IngestionArtifact,
    validate_artifact,
)
from src.canonical_registry import (  # noqa: E402
    CanonicalRegistry,
    CanonicalRegistryError,
    load_canonical_registry,
)
from src.snapshot_publication import LocalSnapshotPublisher  # noqa: E402
from src.foundation import FoundationError, FoundationSnapshot  # noqa: E402


SCHEMA_VERSION = "1.2.0"
DAILY_ADAPTER_VERSION = "daily-source-refresh-1.0.0"
EXPECTED_SOURCE_IDS = (AIDER_SOURCE_ID, artificial_analysis_adapter.SOURCE_ID, swe_bench_adapter.SOURCE_ID)
SUCCESS_STATUSES = frozenset({"SUCCESS", "NO_CHANGE"})


class DailyRefreshError(Exception):
    """An orchestration or candidate-merge failure."""


def _now_utc() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _ensure_datetime(value: str | None, label: str) -> str:
    result = value or _now_utc()
    try:
        parsed = datetime.fromisoformat(result.replace("Z", "+00:00"))
    except ValueError as exc:
        raise DailyRefreshError(f"{label} must be an ISO-8601 date-time") from exc
    if parsed.tzinfo is None:
        raise DailyRefreshError(f"{label} must include a timezone")
    return result


def _artifact_to_dict(artifact: IngestionArtifact) -> dict[str, Any]:
    value = artifact.sorted_copy()
    return {
        "model_records": value.model_records,
        "observations": value.observations,
        "unresolved_identities": value.unresolved_identities,
        "pending_evidence": value.pending_evidence,
        "provenance": value.provenance,
        "source_status": value.source_status,
        "source_metadata": value.source_metadata,
    }


def _artifact_from_dict(value: Mapping[str, Any]) -> IngestionArtifact:
    return IngestionArtifact(
        model_records=[dict(item) for item in value.get("model_records", [])],
        observations=[dict(item) for item in value.get("observations", [])],
        unresolved_identities=[dict(item) for item in value.get("unresolved_identities", [])],
        pending_evidence=[dict(item) for item in value.get("pending_evidence", [])],
        provenance=[dict(item) for item in value.get("provenance", [])],
        source_status=dict(value.get("source_status", {})),
        source_metadata={key: dict(item) for key, item in value.get("source_metadata", {}).items()},
    )


def _aider_result(
    *,
    mode: str,
    fetched_at: str,
    fixture_dir: Path | None = None,
    identity_index: IdentityIndex | None = None,
) -> SourceRunResult:
    """Call the existing OFF-01 interface; do not duplicate its parser."""

    try:
        project_root = PROJECT_ROOT
        source = (
            load_aider_fixture(fixture_dir or project_root / "fixtures" / AIDER_SOURCE_ID, fetched_at=fetched_at)
            if mode == "fixture"
            else acquire_replay(fetched_at=fetched_at)
        )
        artifact = normalize_rows(source, identity_index or IdentityIndex.from_repository(project_root))
        findings = validate_aider_polyglot_artifact(artifact)
        if findings:
            raise DailyRefreshError("; ".join(findings))
        metadata = {key: dict(value) for key, value in artifact.source_metadata.items()}
        source_metadata = metadata[AIDER_SOURCE_ID]
        source_metadata.update({
            "adapter_version": AIDER_ADAPTER_VERSION,
            "record_count": len(source.rows),
            "pending_count": len(artifact.pending_evidence),
            "payload_digest": source.source_sha256,
            "attribution": "Aider-AI/aider official Polyglot leaderboard",
            "rights_ref": AIDER_RIGHTS_REF,
        })
        artifact.source_metadata = metadata
        artifact = artifact.sorted_copy()
        return SourceRunResult(
            source_id=AIDER_SOURCE_ID,
            adapter_version=AIDER_ADAPTER_VERSION,
            status="SUCCESS",
            source_contract_version="off01-aider-polyglot-contract-1.0.0",
            fetched_at=source.fetched_at,
            provenance=tuple(artifact.provenance),
            source_digest=source.source_sha256,
            observation_count=len(artifact.observations),
            pending_evidence_count=len(artifact.pending_evidence),
            rights_state="REVIEWED_APACHE_2_0_SOURCE_REUSE",
            artifact=artifact,
        )
    except DailyRefreshError:
        raise
    except Exception as exc:  # noqa: BLE001 - convert adapter failure to an envelope
        raise DailyRefreshError(f"OFF-01 adapter failed: {type(exc).__name__}") from None


def _run_source(
    source_id: str,
    *,
    mode: str,
    fetched_at: str,
    fixture_dir: Path | None = None,
    identity_index: IdentityIndex | None = None,
) -> SourceRunResult:
    if source_id == AIDER_SOURCE_ID:
        try:
            return _aider_result(
                mode=mode,
                fetched_at=fetched_at,
                fixture_dir=fixture_dir,
                identity_index=identity_index,
            )
        except DailyRefreshError as exc:
            return SourceRunResult(
                source_id=AIDER_SOURCE_ID,
                adapter_version=AIDER_ADAPTER_VERSION,
                status="SOURCE_DRIFT",
                source_contract_version="off01-aider-polyglot-contract-1.0.0",
                fetched_at=fetched_at,
                error_code="AIDER_SOURCE_ADAPTER_FAILED",
                rights_state="UNKNOWN",
                error=str(exc),
            )
    if source_id == artificial_analysis_adapter.SOURCE_ID:
        return artificial_analysis_adapter.run_artificial_analysis(
            mode=mode,
            fixture_dir=fixture_dir,
            identity_index=IdentityIndex.from_repository(PROJECT_ROOT),
            fetched_at=fetched_at,
        )
    if source_id == swe_bench_adapter.SOURCE_ID:
        return swe_bench_adapter.run_swe_bench(mode=mode, fixture_dir=fixture_dir, fetched_at=fetched_at)
    raise DailyRefreshError(f"unsupported source id: {source_id}")


def _merge_collection(
    target: list[dict[str, Any]],
    incoming: Iterable[dict[str, Any]],
    *,
    label: str,
    key: Callable[[Mapping[str, Any]], Any],
) -> None:
    by_key = {key(item): item for item in target}
    for item in incoming:
        identity = key(item)
        previous = by_key.get(identity)
        if previous is not None:
            if _stable_json(previous) != _stable_json(item):
                raise DailyRefreshError(f"conflicting {label} identity: {identity}")
            continue
        target.append(dict(item))
        by_key[identity] = target[-1]


def merge_successful_artifacts(results: Iterable[SourceRunResult]) -> IngestionArtifact:
    """Merge only successful normalized artifacts; never substitute empty output."""

    ordered = sorted(results, key=lambda item: item.source_id)
    if len({item.source_id for item in ordered}) != len(ordered):
        raise DailyRefreshError("duplicate source result envelope")
    if any(item.status not in SUCCESS_STATUSES or item.artifact is None for item in ordered):
        raise DailyRefreshError("cannot merge a blocked or failed source result")
    merged = IngestionArtifact()
    for result in ordered:
        artifact = result.artifact.sorted_copy()
        _merge_collection(merged.model_records, artifact.model_records, label="ModelRecord", key=lambda item: item["model_key"])
        _merge_collection(merged.observations, artifact.observations, label="Observation", key=lambda item: item["obs_id"])
        _merge_collection(
            merged.unresolved_identities,
            artifact.unresolved_identities,
            label="UnresolvedIdentity",
            key=lambda item: (item["appeared_in"], item["surface"], item["seen_as"]),
        )
        _merge_collection(merged.pending_evidence, artifact.pending_evidence, label="PendingEvidence", key=lambda item: item["pending_id"])
        _merge_collection(merged.provenance, artifact.provenance, label="Provenance", key=lambda item: item["provenance_ref"])
        for source_id, status in artifact.source_status.items():
            previous = merged.source_status.get(source_id)
            if previous is not None and previous != status:
                raise DailyRefreshError(f"conflicting source status: {source_id}")
            merged.source_status[source_id] = status
        for source_id, metadata in artifact.source_metadata.items():
            previous = merged.source_metadata.get(source_id)
            if previous is not None and _stable_json(previous) != _stable_json(metadata):
                raise DailyRefreshError(f"conflicting source metadata: {source_id}")
            merged.source_metadata[source_id] = dict(metadata)
    findings = validate_artifact(merged.sorted_copy())
    findings.extend(finding.format() for finding in finite_numeric_findings(merged.semantic_value()))
    for collection in (merged.model_records, merged.observations, merged.pending_evidence, merged.provenance):
        for item in collection:
            findings.extend(finding.format() for finding in lint_prohibited_fields(item))
    if findings:
        raise DailyRefreshError("merged candidate failed validation: " + "; ".join(sorted(set(findings))))
    return merged.sorted_copy()


def _recursive_field_values(value: Any, field_name: str) -> list[Any]:
    """Collect exact contract fields without interpreting source payload text."""

    values: list[Any] = []
    if isinstance(value, Mapping):
        for key, child in value.items():
            if key == field_name:
                values.append(child)
            values.extend(_recursive_field_values(child, field_name))
    elif isinstance(value, list):
        for child in value:
            values.extend(_recursive_field_values(child, field_name))
    return values


def _candidate_model_keys(candidate: IngestionArtifact) -> set[str]:
    """Derive canonical model dependencies from the normalized candidate."""

    model_keys: set[str] = set()
    for observation in candidate.observations:
        subject = observation.get("subject")
        if isinstance(subject, Mapping):
            model_key = subject.get("model_key")
            if model_key is not None:
                if not isinstance(model_key, str) or not model_key:
                    raise DailyRefreshError("MODEL_MISSING: invalid observation subject model_key")
                model_keys.add(model_key)
    for provenance in candidate.provenance:
        resolved_to = provenance.get("resolved_to")
        if resolved_to is not None:
            if not isinstance(resolved_to, str) or not resolved_to:
                raise DailyRefreshError("MODEL_MISSING: invalid provenance resolved_to")
            model_keys.add(resolved_to)
    for model_record in candidate.model_records:
        model_key = model_record.get("model_key")
        if model_key is not None:
            if not isinstance(model_key, str) or not model_key:
                raise DailyRefreshError("MODEL_MISSING: invalid ModelRecord model_key")
            model_keys.add(model_key)
    return model_keys


def _unique_registry_index(
    values: Iterable[Mapping[str, Any]],
    *,
    identity_field: str,
    label: str,
) -> dict[str, dict[str, Any]]:
    """Index a registry collection while retaining fail-closed identity checks."""

    grouped: dict[str, list[dict[str, Any]]] = {}
    for value in values:
        identity = value.get(identity_field)
        if not isinstance(identity, str) or not identity:
            raise DailyRefreshError(f"{label}_MISSING: invalid {identity_field}")
        grouped.setdefault(identity, []).append(dict(value))
    ambiguous = sorted(identity for identity, matches in grouped.items() if len(matches) != 1)
    if ambiguous:
        raise DailyRefreshError(f"{label}_AMBIGUOUS: {', '.join(ambiguous)}")
    return {identity: matches[0] for identity, matches in grouped.items()}


def hydrate_canonical_dependencies(
    candidate: IngestionArtifact,
    registry: CanonicalRegistry,
) -> IngestionArtifact:
    """Hydrate only the canonical dependency closure referenced by ``candidate``."""

    models_by_key = _unique_registry_index(
        registry.model_records,
        identity_field="model_key",
        label="MODEL",
    )
    provenance_by_ref = _unique_registry_index(
        registry.provenance,
        identity_field="provenance_ref",
        label="PROVENANCE",
    )

    referenced_model_keys = _candidate_model_keys(candidate)
    selected_models: dict[str, dict[str, Any]] = {}
    required_provenance_refs: set[str] = set()
    selected_provenance: dict[str, dict[str, Any]] = {}
    pending_model_keys = set(referenced_model_keys)

    while pending_model_keys or required_provenance_refs - set(selected_provenance):
        for model_key in sorted(pending_model_keys):
            model_record = models_by_key.get(model_key)
            if model_record is None:
                raise DailyRefreshError(f"MODEL_MISSING: {model_key}")
            selected_models[model_key] = model_record
            required_provenance_refs.update(
                value
                for value in _recursive_field_values(model_record, "provenance_ref")
                if value is not None
            )
        pending_model_keys.clear()

        for provenance_ref in sorted(required_provenance_refs - set(selected_provenance)):
            if not isinstance(provenance_ref, str) or not provenance_ref:
                raise DailyRefreshError(f"PROVENANCE_MISSING: {provenance_ref!r}")
            provenance = provenance_by_ref.get(provenance_ref)
            if provenance is None:
                raise DailyRefreshError(f"PROVENANCE_MISSING: {provenance_ref}")
            selected_provenance[provenance_ref] = provenance
            resolved_to = provenance.get("resolved_to")
            if resolved_to is not None:
                if not isinstance(resolved_to, str) or not resolved_to:
                    raise DailyRefreshError(f"MODEL_MISSING: invalid resolved_to for {provenance_ref}")
                if resolved_to not in selected_models:
                    pending_model_keys.add(resolved_to)

    hydrated = candidate.sorted_copy()
    _merge_collection(
        hydrated.model_records,
        (selected_models[key] for key in sorted(selected_models)),
        label="ModelRecord",
        key=lambda item: item["model_key"],
    )
    _merge_collection(
        hydrated.provenance,
        (selected_provenance[ref] for ref in sorted(selected_provenance)),
        label="Provenance",
        key=lambda item: item["provenance_ref"],
    )
    hydrated = hydrated.sorted_copy()
    findings = validate_artifact(hydrated)
    findings.extend(finding.format() for finding in finite_numeric_findings(hydrated.semantic_value()))
    if findings:
        raise DailyRefreshError("hydrated candidate failed validation: " + "; ".join(sorted(set(findings))))
    return hydrated


def _validate_registry_root_pair(
    model_registry_root: Path | None,
    canonical_provenance_root: Path | None,
) -> None:
    if (model_registry_root is None) != (canonical_provenance_root is None):
        raise DailyRefreshError(
            "--model-registry-root and --canonical-provenance-root must be supplied together"
        )


def _load_registry_for_pair(
    model_registry_root: Path,
    canonical_provenance_root: Path,
) -> CanonicalRegistry:
    try:
        return load_canonical_registry(model_registry_root, canonical_provenance_root)
    except CanonicalRegistryError as exc:
        raise DailyRefreshError(f"canonical registry load failed: {exc}") from None


def aggregate_source_results(results: Iterable[SourceRunResult]) -> dict[str, Any]:
    """Return a machine-readable aggregate with a candidate only when safe."""

    ordered = sorted(results, key=lambda item: item.source_id)
    seen = {item.source_id for item in ordered}
    duplicate = len(seen) != len(ordered)
    missing = sorted(set(EXPECTED_SOURCE_IDS) - seen)
    blocked = sorted(item.source_id for item in ordered if item.status in {"BLOCKED_SECRET", "BLOCKED_RIGHTS"})
    failed = sorted(item.source_id for item in ordered if item.status in {"FAILED_SOURCE", "SOURCE_DRIFT"})
    ready = not duplicate and not missing and not blocked and not failed and all(item.status in SUCCESS_STATUSES for item in ordered)
    candidate: IngestionArtifact | None = None
    merge_error: str | None = None
    if ready:
        try:
            candidate = merge_successful_artifacts(ordered)
        except DailyRefreshError as exc:
            merge_error = str(exc)
            ready = False
            failed = ["aggregator"]
    if ready:
        status = "SUCCESS"
    elif failed:
        status = "FAILED"
    else:
        status = "BLOCKED"
    return {
        "schema_version": SCHEMA_VERSION,
        "adapter_version": DAILY_ADAPTER_VERSION,
        "status": status,
        "source_results": [item.to_dict() for item in ordered],
        "missing_sources": missing,
        "blocked_sources": blocked,
        "failed_sources": failed,
        "candidate_ready": candidate is not None,
        "preserve_prior_state": candidate is None,
        "merge_error": merge_error,
        "candidate": candidate,
    }


def _write_json(path: Path, value: Any) -> None:
    path.write_text(_stable_json(value) + "\n", encoding="utf-8")


def _rights_ref(result: SourceRunResult) -> str | None:
    if result.artifact is not None:
        metadata = result.artifact.source_metadata.get(result.source_id)
        if isinstance(metadata, Mapping) and isinstance(metadata.get("rights_ref"), str):
            return metadata["rights_ref"]
    if result.source_id == AIDER_SOURCE_ID:
        return AIDER_RIGHTS_REF
    if result.source_id == artificial_analysis_adapter.SOURCE_ID:
        return artificial_analysis_adapter.RIGHTS_REF
    if result.source_id == swe_bench_adapter.SOURCE_ID:
        return swe_bench_adapter.RIGHTS_REF
    return None


def _write_source_output(output_dir: Path, result: SourceRunResult) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    _write_json(output_dir / "RUN_RESULT.json", result.to_dict())
    _write_json(output_dir / "manifest.json", {
        "schema_version": SCHEMA_VERSION,
        "source_id": result.source_id,
        "adapter_version": result.adapter_version,
        "source_contract_version": result.source_contract_version,
        "status": result.status,
        "fetched_at": result.fetched_at,
        "source_digest": result.source_digest,
        "observation_count": result.observation_count,
        "pending_evidence_count": result.pending_evidence_count,
        "error_code": result.error_code,
        "rights_state": result.rights_state,
        "rights_ref": _rights_ref(result),
        "artifact_present": result.artifact is not None,
    })
    _write_json(output_dir / "provenance.json", {
        "schema_version": SCHEMA_VERSION,
        "source_id": result.source_id,
        "adapter_version": result.adapter_version,
        "source_contract_version": result.source_contract_version,
        "source_digest": result.source_digest,
        "rights_state": result.rights_state,
        "rights_ref": _rights_ref(result),
        "provenance": list(result.provenance),
    })
    if result.artifact is None:
        _write_json(output_dir / "VALIDATION.json", {
            "status": result.status,
            "source_id": result.source_id,
            "findings": [],
            "artifact_present": False,
        })
        return
    artifact = result.artifact
    _write_json(output_dir / "NORMALIZED_OUTPUT.json", {
        "schema_version": SCHEMA_VERSION,
        "content_digest": artifact.content_digest(),
        "artifact": _artifact_to_dict(artifact),
        "canonical": artifact.semantic_value(),
    })
    _write_json(output_dir / "SOURCE_PROVENANCE.json", {
        "schema_version": SCHEMA_VERSION,
        "source_id": result.source_id,
        "adapter_version": result.adapter_version,
        "source_contract_version": result.source_contract_version,
        "source_digest": result.source_digest,
        "rights_state": result.rights_state,
        "provenance": list(result.provenance),
    })
    _write_json(output_dir / "VALIDATION.json", {
        "status": "PASS",
        "source_id": result.source_id,
        "findings": [],
        "artifact_present": True,
    })


def _result_from_output(path: Path) -> SourceRunResult:
    try:
        result = strict_json_loads((path / "RUN_RESULT.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise DailyRefreshError(f"cannot read source result at {path}: {type(exc).__name__}") from None
    if not isinstance(result, Mapping):
        raise DailyRefreshError(f"source result at {path} is not an object")
    source_id = result.get("source_id")
    if source_id not in EXPECTED_SOURCE_IDS:
        raise DailyRefreshError(f"source result at {path} has an unsupported source_id")
    for field in ("adapter_version", "source_contract_version", "fetched_at"):
        if not isinstance(result.get(field), str) or not result[field]:
            raise DailyRefreshError(f"source result at {path} has invalid {field}")
    status = result.get("status")
    if not isinstance(status, str):
        raise DailyRefreshError(f"source result at {path} has invalid status")
    fetched_at = _ensure_datetime(result["fetched_at"], f"{path}/fetched_at")
    artifact = None
    if status in SUCCESS_STATUSES:
        try:
            normalized = strict_json_loads((path / "NORMALIZED_OUTPUT.json").read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            raise DailyRefreshError(f"cannot read normalized source result at {path}: {type(exc).__name__}") from None
        if (
            not isinstance(normalized, Mapping)
            or normalized.get("schema_version") != SCHEMA_VERSION
            or not isinstance(normalized.get("artifact"), Mapping)
            or not isinstance(normalized.get("content_digest"), str)
        ):
            raise DailyRefreshError(f"normalized source result at {path} has no artifact")
        artifact = _artifact_from_dict(normalized["artifact"])
        expected_digest = artifact.content_digest()
        if normalized["content_digest"] != expected_digest:
            raise DailyRefreshError(f"normalized source result at {path} content_digest mismatch")
        if source_id == AIDER_SOURCE_ID:
            findings = validate_aider_polyglot_artifact(artifact)
        elif source_id == artificial_analysis_adapter.SOURCE_ID:
            findings = artificial_analysis_adapter.validate_artificial_analysis_artifact(artifact)
        else:
            findings = swe_bench_adapter.validate_swe_bench_artifact(artifact)
        if findings:
            raise DailyRefreshError(f"source result at {path} failed source validation: {'; '.join(findings)}")
    elif status not in SOURCE_RUN_STATUSES:
        raise DailyRefreshError(f"source result at {path} has unsupported status: {status}")
    provenance = result.get("provenance", [])
    if not isinstance(provenance, list) or any(not isinstance(item, Mapping) for item in provenance):
        raise DailyRefreshError(f"source result at {path} has invalid provenance")
    source_digest = result.get("source_digest")
    if source_digest is not None and not isinstance(source_digest, str):
        raise DailyRefreshError(f"source result at {path} has invalid source_digest")
    for field in ("observation_count", "pending_evidence_count"):
        value = result.get(field, 0)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise DailyRefreshError(f"source result at {path} has invalid {field}")
    error_code = result.get("error_code")
    if error_code is not None and not isinstance(error_code, str):
        raise DailyRefreshError(f"source result at {path} has invalid error_code")
    rights_state = result.get("rights_state", "UNKNOWN")
    if not isinstance(rights_state, str) or not rights_state:
        raise DailyRefreshError(f"source result at {path} has invalid rights_state")
    if artifact is not None:
        if len(artifact.observations) != result.get("observation_count", 0):
            raise DailyRefreshError(f"source result at {path} observation_count mismatch")
        if len(artifact.pending_evidence) != result.get("pending_evidence_count", 0):
            raise DailyRefreshError(f"source result at {path} pending_evidence_count mismatch")
        if _stable_json(list(artifact.provenance)) != _stable_json(provenance):
            raise DailyRefreshError(f"source result at {path} provenance mismatch")
    return SourceRunResult(
        source_id=source_id,
        adapter_version=result["adapter_version"],
        status=status,
        source_contract_version=result["source_contract_version"],
        fetched_at=fetched_at,
        provenance=tuple(dict(item) for item in provenance),
        source_digest=source_digest,
        observation_count=result.get("observation_count", 0),
        pending_evidence_count=result.get("pending_evidence_count", 0),
        error_code=error_code,
        rights_state=rights_state,
        artifact=artifact,
        error=result.get("error"),
    )


def load_source_results(input_dir: Path) -> list[SourceRunResult]:
    paths = sorted({path.parent for path in input_dir.rglob("RUN_RESULT.json")})
    if not paths:
        raise DailyRefreshError(f"no source result envelopes found under {input_dir}")
    return [_result_from_output(path) for path in paths]


def _publication_dict(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    result = asdict(value)
    for key in ("snapshot_dir", "pointer_path"):
        if isinstance(result.get(key), Path):
            result[key] = str(result[key])
    return result


def _stable_factual_digest(candidate: IngestionArtifact) -> str:
    """Digest source facts while excluding volatile retrieval timestamps."""

    return candidate.content_digest()


def _no_change_from_local_state(staging_root: Path, candidate: IngestionArtifact) -> dict[str, Any] | None:
    """Avoid canonical snapshot churn when only fetched_at/generated_at changed."""

    marker = staging_root / ".ami-v0-daily-factual-state.json"
    if not marker.exists():
        return None
    try:
        state = strict_json_loads(marker.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise DailyRefreshError(f"local factual state is invalid: {type(exc).__name__}") from None
    if not isinstance(state, Mapping) or state.get("factual_digest") != _stable_factual_digest(candidate):
        return None
    pointer_path = staging_root / "channels" / "latest.json"
    try:
        pointer = strict_json_loads(pointer_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise DailyRefreshError(f"local latest pointer is invalid: {type(exc).__name__}") from None
    if not isinstance(pointer, Mapping):
        raise DailyRefreshError("local latest pointer is not an object")
    snapshot_id = pointer.get("snapshot_id")
    content_digest = pointer.get("content_digest")
    if not isinstance(snapshot_id, str) or not isinstance(content_digest, str):
        raise DailyRefreshError("local latest pointer is incomplete")
    snapshot_digest = pointer.get("snapshot_digest")
    try:
        FoundationSnapshot.resolve(
            snapshot_root=staging_root,
            snapshot_id=snapshot_id,
            expected_content_digest=content_digest,
            expected_snapshot_digest=snapshot_digest if isinstance(snapshot_digest, str) else None,
        )
    except FoundationError as exc:
        # NO_CHANGE asserts that the published snapshot is still readable. A
        # damaged or substituted snapshot must surface as a failure, not be
        # masked by an unchanged factual digest.
        raise DailyRefreshError(f"local latest snapshot is not loadable: {exc.code}: {exc.message}") from None
    return {
        "status": "NO_CHANGE",
        "snapshot_id": snapshot_id,
        "content_digest": content_digest,
        "previous_snapshot_id": snapshot_id,
        "previous_content_digest": content_digest,
        "snapshot_digest": pointer.get("snapshot_digest"),
        "previous_snapshot_digest": pointer.get("snapshot_digest"),
        "snapshot_dir": str(staging_root / "snapshots" / snapshot_id),
        "pointer_path": str(pointer_path),
        "diff": None,
        "error": None,
    }


def _write_local_factual_state(staging_root: Path, candidate: IngestionArtifact) -> None:
    staging_root.mkdir(parents=True, exist_ok=True)
    marker = staging_root / ".ami-v0-daily-factual-state.json"
    _write_json(marker, {
        "schema_version": SCHEMA_VERSION,
        "factual_digest": _stable_factual_digest(candidate),
        "volatile_fields": ["fetched_at", "generated_at"],
    })


def run_daily_refresh(
    *,
    mode: str = "fixture",
    output_dir: Path,
    fetched_at: str | None = None,
    generated_at: str | None = None,
    staging_root: Path | None = None,
    only_source: str | None = None,
    fixture_dir: Path | None = None,
    input_dir: Path | None = None,
    model_registry_root: Path | None = None,
    canonical_provenance_root: Path | None = None,
) -> dict[str, Any]:
    _validate_registry_root_pair(model_registry_root, canonical_provenance_root)
    timestamp = _ensure_datetime(fetched_at, "fetched_at")
    generated = _ensure_datetime(generated_at or timestamp, "generated_at")
    output_dir.mkdir(parents=True, exist_ok=True)
    if input_dir is not None:
        results = load_source_results(input_dir)
    else:
        source_ids = [only_source] if only_source else list(EXPECTED_SOURCE_IDS)
        legacy_identity_index = (
            IdentityIndex()
            if only_source is None and model_registry_root is None and canonical_provenance_root is None
            else None
        )
        results = [
            _run_source(
                source_id,
                mode=mode,
                fetched_at=timestamp,
                fixture_dir=fixture_dir,
                identity_index=legacy_identity_index if source_id == AIDER_SOURCE_ID else None,
            )
            for source_id in source_ids
        ]
        for result in results:
            _write_source_output(output_dir / result.source_id, result)
    aggregate = aggregate_source_results(results) if only_source is None and input_dir is None else {
        "schema_version": SCHEMA_VERSION,
        "adapter_version": DAILY_ADAPTER_VERSION,
        "status": results[0].status if len(results) == 1 else "SUCCESS",
        "source_results": [item.to_dict() for item in sorted(results, key=lambda item: item.source_id)],
        "candidate_ready": False,
        "preserve_prior_state": True,
        "candidate": None,
    }
    if input_dir is not None:
        aggregate = aggregate_source_results(results)
    publication = None
    candidate = aggregate.get("candidate")
    if isinstance(candidate, IngestionArtifact):
        if model_registry_root is not None and canonical_provenance_root is not None:
            registry = _load_registry_for_pair(model_registry_root, canonical_provenance_root)
            candidate = hydrate_canonical_dependencies(candidate, registry)
            aggregate["candidate"] = candidate
        _write_json(output_dir / "CANDIDATE.json", _artifact_to_dict(candidate))
        if staging_root is not None:
            publication = _no_change_from_local_state(staging_root, candidate)
            if publication is None:
                publication_result = LocalSnapshotPublisher(staging_root).publish(
                    candidate,
                    generated_at=generated,
                    commit_sha=None,
                )
                publication = _publication_dict(publication_result)
                _write_local_factual_state(staging_root, candidate)
                if publication_result.status == "NO_CHANGE":
                    aggregate["status"] = "NO_CHANGE"
            else:
                aggregate["status"] = "NO_CHANGE"
    aggregate["candidate"] = None
    aggregate["publication"] = publication
    aggregate["fetched_at"] = timestamp
    aggregate["generated_at"] = generated
    _write_json(output_dir / "AGGREGATE_RESULT.json", aggregate)
    return aggregate


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="AMI V0 local daily source refresh")
    parser.add_argument("--mode", choices=("fixture", "live"), default="fixture")
    parser.add_argument("--output-dir", type=Path, default=Path("daily-source-refresh-output"))
    parser.add_argument("--staging-root", type=Path, default=None, help="Disposable local snapshot root; never a remote publication target")
    parser.add_argument("--model-registry-root", type=Path, default=None)
    parser.add_argument("--canonical-provenance-root", type=Path, default=None)
    parser.add_argument("--fixture-dir", type=Path, default=None)
    parser.add_argument("--fetched-at", default=None)
    parser.add_argument("--generated-at", default=None)
    parser.add_argument("--only-source", choices=EXPECTED_SOURCE_IDS, default=None)
    parser.add_argument("--aggregate-input-dir", type=Path, default=None)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.aggregate_input_dir is not None and args.only_source is not None:
        print("--aggregate-input-dir and --only-source are mutually exclusive", file=sys.stderr)
        return 2
    try:
        result = run_daily_refresh(
            mode=args.mode,
            output_dir=args.output_dir,
            fetched_at=args.fetched_at,
            generated_at=args.generated_at,
            staging_root=args.staging_root,
            only_source=args.only_source,
            fixture_dir=args.fixture_dir,
            input_dir=args.aggregate_input_dir,
            model_registry_root=args.model_registry_root,
            canonical_provenance_root=args.canonical_provenance_root,
        )
    except (DailyRefreshError, OSError, ValueError) as exc:
        print(f"DAILY_SOURCE_REFRESH_FAILED: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    print(_stable_json(result))
    return 0 if result.get("status") in {"SUCCESS", "NO_CHANGE"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
