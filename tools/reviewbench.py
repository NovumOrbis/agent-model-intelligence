"""RB-1 private, offline ReviewBench AggregateMetrics ingestion.

Inputs are caller-held JSON bytes, an independently established canonical
registry, explicit acquisition time and immutable benchmark source identity.
Pairing results with a manifest is PRIVATE_CALLER_BOUND, never leaderboard
attestation. Scores describe model + harness + configuration + evaluator.
There is no acquisition, model creation, publication or production integration.
"""

from __future__ import annotations

import copy
import hashlib
import math
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Iterable, Mapping

from src.contract_validation import (
    LocalSchemaValidator,
    lint_execution_observation,
    lint_prohibited_fields,
    strict_json_dumps,
    strict_json_loads,
)
from src.ingest.openrouter import IngestionArtifact


SCHEMA_VERSION = "1.2.0"
SOURCE_ID = BENCHMARK_ID = "reviewbench"
ADAPTER_VERSION = "rb1-reviewbench-private-adapter-1.0.0"
UPSTREAM_REPOSITORY = "review-bench/ReviewBench"
UPSTREAM_COMMIT = "ceb0794a3768da6ef4a56e5311dfb4afd29e5dee"
UPSTREAM_TREE = "d7f1349aaccf9c170d9c5fcfb3e8da7acfb73fe1"
CLASSIFIER_VERSION = "3.0.0"
# Git blob identities of inspected contract code, not hashes of local results.
SOURCE_BLOBS = {
    "AGENT_CONTRACT.md": "475ab40f2484e5a0d25d66bb29d15d3808e23aa0",
    "schema/agent-manifest.schema.json": "914f39e69d357bcd53cf1697b9190576ef1e7a6e",
    "scripts/eval/eval.ts": "9a3a0e8fb6f00c1ddbc7b04de41749662f4040ff",
    "scripts/eval/scorer.ts": "91676c45ec9fa9b120f7ff75fc1ce6eaba1d78bd",
    "scripts/classifier/prompts.ts": "17c2226d10a094e3e4bfafa3226950f29a540505",
    "scripts/eval/matcher.ts": "5874fdd5b9ff305e3097bcdeafa9f3288db68186",
    "scripts/eval/judge-call.ts": "5ec8b67e873a1c92b5cbfb0845adabd0f78b33c9",
}
METRICS = (
    "grounded_precision", "grounded_recall", "augmented_precision", "augmented_recall",
)
EVAL_FIELDS = (
    "golden_hash", "classifier_model", "classifier_prompt_hash",
    "matcher_model", "matcher_prompt_hash", "evaluated_prs_hash",
)
EFFORT_KEYS = frozenset({"reasoning", "effort"})
# Existing schemas allow unknown private rights references. This is no grant.
RIGHTS_REF = "unknown"
_IMAGE_RE = re.compile(
    r"^ghcr\.io/[a-z0-9]+([._-][a-z0-9]+)*"
    r"(/[a-z0-9]+([._-][a-z0-9]+)*)+@sha256:[a-f0-9]{64}$"
)


class ReviewBenchError(ValueError):
    code = "REVIEWBENCH_SOURCE_VALIDATION_FAILED"


class EvalProvenanceError(ReviewBenchError):
    code = "REVIEWBENCH_EVAL_PROVENANCE_INCOMPLETE"


@dataclass(frozen=True)
class SourceIdentity:
    repository: str = UPSTREAM_REPOSITORY
    commit: str = UPSTREAM_COMMIT
    tree: str = UPSTREAM_TREE


@dataclass(frozen=True)
class CanonicalIdentity:
    model_key: str
    release: str | None


def _json(value: Any) -> str:
    return strict_json_dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _digest(raw: bytes) -> str:
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def _id(prefix: str, value: Any) -> str:
    return prefix + "-" + hashlib.sha256(_json(value).encode("utf-8")).hexdigest()[:24]


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ReviewBenchError("duplicate JSON object key")
        result[key] = value
    return result


def _object(raw: bytes, label: str) -> dict[str, Any]:
    if not isinstance(raw, bytes):
        raise ReviewBenchError(f"{label} must be exact UTF-8 JSON bytes")
    try:
        value = strict_json_loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
    except (UnicodeError, ValueError) as exc:
        raise ReviewBenchError(f"{label} must be strict UTF-8 JSON with unique keys") from exc
    if not isinstance(value, dict):
        raise ReviewBenchError(f"{label} must be a JSON object")
    return value


class ExactIdentityIndex:
    """Literal canonical identifiers only, with ambiguity retained until lookup.

    Index model_key, HIGH non-heuristic explicit alias IDs, and surface_id.
    Never index display labels, vendor/family names or serving-route metadata.
    The registry is supplied independently of ReviewBench; no mappings are added.
    """

    def __init__(self, model_records: Iterable[Mapping[str, Any]]):
        validator = LocalSchemaValidator()
        self._identifiers: dict[str, dict[str, CanonicalIdentity]] = {}
        records: dict[str, str] = {}
        for record in model_records:
            value = copy.deepcopy(dict(record))
            schema = "model_record_v1_3.schema.json" if value.get("schema_version") == "1.3.0" else "model_record.schema.json"
            if validator.validate(value, schema):
                raise ReviewBenchError("canonical registry contains an invalid ModelRecord")
            key = value["model_key"]
            encoded = _json(value)
            if key in records and records[key] != encoded:
                raise ReviewBenchError("canonical registry has conflicting records for one model_key")
            records[key] = encoded
            binding = CanonicalIdentity(key, value["release"]["tag"] if value.get("release") else None)
            identifiers = {key}
            identifiers.update(
                alias["id"] for alias in value["aliases"]
                if alias["mapping_basis"] in {"exact_id", "vendor_declared", "curated"}
                and alias["confidence"] == "HIGH"
            )
            identifiers.update(
                surface["surface_id"] for surface in value["surfaces"]
                if surface["surface_id"] is not None
            )
            for identifier in identifiers:
                self._identifiers.setdefault(identifier, {})[key] = binding

    def resolve(self, literal: str) -> tuple[str, CanonicalIdentity | None]:
        matches = self._identifiers.get(literal, {})
        if len(matches) > 1:
            return "AMBIGUOUS_IDENTITY", None
        if not matches:
            return "NO_MATCH", None
        return "EXACT_UNIQUE", next(iter(matches.values()))


def _agent(manifest: dict[str, Any]) -> tuple[str, str | None, list[dict[str, str]]]:
    # Validate only the reviewed fields we need; deliberately ignore personal
    # contact/credential/egress data. Missing/mutable image is quarantined below.
    name = manifest.get("name")
    if not isinstance(name, str) or re.fullmatch(r"[a-z0-9][a-z0-9._-]{1,63}", name) is None:
        raise ReviewBenchError("manifest.name violates the pinned source contract")
    image = manifest.get("image")
    if image is not None and (not isinstance(image, str) or not image):
        raise ReviewBenchError("manifest.image must be a nonempty string when present")
    configuration = manifest.get("configuration", [])
    if not isinstance(configuration, list) or len(configuration) > 6:
        raise ReviewBenchError("manifest.configuration must be a list of at most six items")
    labels = []
    for item in configuration:
        if not isinstance(item, dict) or set(item) - {"key", "value", "display_value"}:
            raise ReviewBenchError("configuration item violates the pinned source contract")
        key, value = item.get("key"), item.get("value")
        if not isinstance(key, str) or re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,31}", key) is None:
            raise ReviewBenchError("configuration key violates the pinned source contract")
        if not isinstance(value, str) or len(value) > 64:
            raise ReviewBenchError("configuration value violates the pinned source contract")
        if "display_value" in item and (
            not isinstance(item["display_value"], str) or len(item["display_value"]) > 64
        ):
            raise ReviewBenchError("configuration display value violates the pinned source contract")
        labels.append({"key": key, "value": value})
    return name, image, labels


def _result(payload: dict[str, Any]) -> tuple[int, dict[str, str], dict[str, Any]]:
    config = payload.get("eval_config")
    if not isinstance(config, dict) or any(
        not isinstance(config.get(key), str) or not config[key] for key in EVAL_FIELDS
    ):
        raise EvalProvenanceError("all six evaluator provenance fields are required")
    for key in EVAL_FIELDS:
        if key.endswith("hash") and re.fullmatch(r"[a-f0-9]{64}", config[key]) is None:
            raise EvalProvenanceError("evaluator hashes must be source-native lowercase SHA256 hex")
    count = payload.get("pr_count")
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        raise ReviewBenchError("pr_count must be a nonnegative integer")
    metrics: dict[str, Any] = {}
    for average in ("macro", "micro"):
        group = payload.get(average)
        overall = group.get("overall") if isinstance(group, dict) else None
        if not isinstance(overall, dict):
            raise ReviewBenchError("macro.overall and micro.overall are required")
        for metric in METRICS:
            if metric not in overall:
                raise ReviewBenchError("all four primitive overall metric fields are required")
            value = overall[metric]
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, (int, float))
                or not 0 <= value <= 1 or not math.isfinite(value) or count == 0
            ):
                raise ReviewBenchError("overall precision/recall must be null or a finite ratio in [0,1] for a nonempty run")
            metrics[f"{average}.{metric}"] = value
    # Deferred fields are neither interpreted nor persisted. Exact raw digest
    # binds their bytes, without mirroring findings, usage or personal metadata.
    return count, {key: config[key] for key in EVAL_FIELDS}, metrics


def normalize_reviewbench(
    results_bytes: bytes,
    manifest_bytes: bytes,
    identity_index: ExactIdentityIndex,
    *,
    fetched_at: str,
    source_identity: SourceIdentity,
) -> IngestionArtifact:
    """Normalize local source bytes into private observations/pending evidence.

    Invalid source/provenance fails before any artifact is returned. Identity or
    attribution insufficiency produces only private PendingEvidence and metadata.
    The raw inputs stay with the caller; only their digests are retained.
    """
    if source_identity != SourceIdentity():
        raise ReviewBenchError("RB-1 requires the exact frozen repository, commit and tree")
    validator = LocalSchemaValidator()
    try:
        if not isinstance(fetched_at, str) or datetime.fromisoformat(fetched_at.replace("Z", "+00:00")).tzinfo is None:
            raise ValueError("timezone required")
    except ValueError as exc:
        raise ReviewBenchError("fetched_at must be an explicit date-time with timezone") from exc
    payload, manifest = _object(results_bytes, "results"), _object(manifest_bytes, "manifest")
    count, eval_config, metrics = _result(payload)
    name, image, labels = _agent(manifest)
    models = [item["value"] for item in labels if item["key"] == "model"]
    efforts = [item["value"] for item in labels if item["key"] in EFFORT_KEYS]
    effort = efforts[0] if len(efforts) == 1 and efforts[0] else None
    image_pinned = image is not None and _IMAGE_RE.fullmatch(image) is not None
    binding = None
    if len(models) != 1 or not models[0]:
        resolution = "MODEL_CONFIG_NOT_SINGLE"
    elif not image_pinned:
        resolution = "IMAGE_NOT_DIGEST_PINNED"
    else:
        resolution, binding = identity_index.resolve(models[0])
    source_label = models[0] if len(models) == 1 and models[0] else f"reviewbench-agent:{name}"
    image_digest = image.split("@", 1)[1] if image_pinned else None
    # Existing AMI lint requires legacy/canonical harness IDs and versions to
    # agree. Use the namespaced ID in both; preserve exact name and image below.
    harness = {
        "harness_id": f"reviewbench-agent:{name}",
        "harness_version": image_digest if image_pinned else image,
        "source_label": name,
    }
    invocation = {
        "reasoning_config": effort or "unknown", "effort_label": effort,
        "harness": harness["harness_id"], "harness_version": harness["harness_version"],
        "provider_ref": None,
    }
    benchmark = {
        "id": BENCHMARK_ID, "version": UPSTREAM_COMMIT, "policy_version": None,
        "source_label": "ReviewBench private caller-bound aggregate", "harness": None,
    }
    temporal = {"aggregate_as_of": None, "observed_at": None, "window_start": None, "window_end": None}
    aggregation = {"kind": "benchmark_aggregate", "population_n": count or None, "window_size": None, "window_unit": None}
    result_digest, manifest_digest = _digest(results_bytes), _digest(manifest_bytes)
    fingerprint = _digest(_json({"adapter": ADAPTER_VERSION, "blobs": SOURCE_BLOBS, "metrics": METRICS, "effort_keys": sorted(EFFORT_KEYS)}).encode("utf-8"))
    provenance_ref = _id("prov-reviewbench", {
        "results": result_digest, "manifest": manifest_digest, "commit": UPSTREAM_COMMIT,
        "adapter": ADAPTER_VERSION, "resolved_to": binding.model_key if binding else None,
    })
    attribution = "Private caller-bound ReviewBench result; model + reviewer harness + configuration + container + judge/matcher; no official leaderboard attestation."
    artifact = IngestionArtifact(
        source_status={SOURCE_ID: "ok" if binding else "partial"},
        source_metadata={SOURCE_ID: {
            "mode": "PRIVATE_CANONICAL_ONLY", "adapter_version": ADAPTER_VERSION,
            "upstream_repository": UPSTREAM_REPOSITORY, "upstream_commit": UPSTREAM_COMMIT,
            "upstream_tree": UPSTREAM_TREE, "source_blobs": dict(SOURCE_BLOBS),
            "classifier_version": CLASSIFIER_VERSION, "eval_config": eval_config,
            "result_sha256": result_digest, "agent_manifest_sha256": manifest_digest,
            "source_schema_fingerprint": fingerprint, "fetched_at": fetched_at,
            "agent_name": name, "image": image, "image_digest": image_digest,
            "model_labels": models, "effort_label": effort, "resolution": resolution,
            "model_attribution_allowed": binding is not None,
            "result_binding_strength": "PRIVATE_CALLER_BOUND", "official_leaderboard_result": False,
            "rights_ref": RIGHTS_REF, "publication": False, "pr_count": count,
            "overall_metrics": metrics, "omitted_null_metric_count": sum(v is None for v in metrics.values()),
        }},
        provenance=[{
            "schema_version": SCHEMA_VERSION, "provenance_ref": provenance_ref,
            "source_id": SOURCE_ID, "source_tier": 3, "endpoint": None,
            "as_of": None, "fetched_at": fetched_at, "acquisition": "INGESTED",
            "source_identity_seen": source_label, "resolved_to": binding.model_key if binding else None,
            "mapping_basis": "exact_id", "attribution": attribution, "rights_ref": RIGHTS_REF,
            "payload_sha256": result_digest, "adapter_version": ADAPTER_VERSION,
            "source_schema_fingerprint": fingerprint, "source_snapshot_id": UPSTREAM_COMMIT,
        }],
    )
    if not binding:
        artifact.unresolved_identities.append({
            "schema_version": SCHEMA_VERSION, "seen_as": source_label, "surface": "reviewbench",
            "appeared_in": SOURCE_ID, "note": f"{resolution}; private evidence retained; no canonical identity created.",
        })
    for label, value in metrics.items():
        if value is None:
            continue
        common = {
            "schema_version": SCHEMA_VERSION, "task_ref": None,
            "harness_ref": copy.deepcopy(harness), "invocation_profile": copy.deepcopy(invocation),
            "benchmark": dict(benchmark), "aggregation": dict(aggregation), "temporal": dict(temporal),
            "metric": {"kind": "source_defined", "source_label": label, "value": value, "unit": "ratio", "n": None, "stddev": None},
            "as_of": None, "fetched_at": fetched_at, "attribution": attribution, "provenance_ref": provenance_ref,
        }
        if binding:
            common.update({"source": SOURCE_ID, "subject": {
                "model_key": binding.model_key, "release": binding.release,
                "surface_ref": None, "identity_confidence": "HIGH",
            }})
            common["obs_id"] = _id("obs-reviewbench", {k: v for k, v in common.items() if k != "fetched_at"})
            artifact.observations.append(common)
        else:
            common.update({"source_id": SOURCE_ID, "source_identity_label": source_label})
            common["pending_id"] = _id("pending-reviewbench", {k: v for k, v in common.items() if k != "fetched_at"})
            artifact.pending_evidence.append(common)
    for records, schema in (
        (artifact.observations, "observation.schema.json"),
        (artifact.pending_evidence, "pending_evidence.schema.json"),
        (artifact.provenance, "provenance.schema.json"),
        (artifact.unresolved_identities, "unresolved_identity.schema.json"),
    ):
        for record in records:
            findings = validator.validate(record, schema) + lint_prohibited_fields(record)
            if schema in {"observation.schema.json", "pending_evidence.schema.json"}:
                findings += lint_execution_observation(record, pending=schema == "pending_evidence.schema.json")
            if findings:
                raise ReviewBenchError("normalized output violates existing AMI contract: " + " | ".join(f.format() for f in findings))
    return artifact.sorted_copy()


def serialize_artifact(artifact: IngestionArtifact) -> bytes:
    """Canonical full artifact bytes, including acquisition time and metadata."""
    value = artifact.sorted_copy()
    return (_json({
        "model_records": value.model_records, "observations": value.observations,
        "pending_evidence": value.pending_evidence, "unresolved_identities": value.unresolved_identities,
        "provenance": value.provenance, "source_status": value.source_status,
        "source_metadata": value.source_metadata,
    }) + "\n").encode("utf-8")
