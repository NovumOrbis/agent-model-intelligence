"""Minimal OpenRouter ingestion for the additive 1.2.0 contract.

This module intentionally stops at Layer 1: facts, raw observations, unresolved
identities, and provenance. It does not create BenchmarkSemantics, MappingRule,
CapabilityEvidence, recommendations, or routing decisions.

The adapters are strict about the source envelope and known fields. A source-shape
surprise fails the run before promotion, leaving the previous validated working state
untouched. Canonical identity is resolved only through an explicit F1 identity index;
display names and provider-like prefixes are never used as joins.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import stat
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from src.contract_validation import (
    stable_json as _stable_json,
    ALL_SCHEMAS,
    LocalSchemaValidator,
    PendingCanonicalization,
    canonicalize_pending_evidence,
    finite_numeric_findings,
    lint_execution_observation,
    lint_prohibited_fields,
    strict_json_dumps,
    strict_json_loads,
    sorted_findings,
)


SCHEMA_VERSION = "1.2.0"
ADAPTER_VERSION = "openrouter-adapter-1.2.0"
MODELS_SOURCE_ID = "openrouter-models"
BENCHMARKS_SOURCE_ID = "openrouter-benchmarks"
MODELS_ENDPOINT = "https://openrouter.ai/api/v1/models"
BENCHMARKS_ENDPOINT = "https://openrouter.ai/api/v1/benchmarks"
SOURCE_TIER = 2
ACQUISITION = "INGESTED"
UNKNOWN = "unknown"


class IngestionError(Exception):
    """Base error for a run that must not be promoted."""


class SourceSchemaError(IngestionError):
    """The external response is malformed or outside the authorized adapter shape."""


class FetchError(IngestionError):
    """A bounded source fetch failed."""


class PromotionError(IngestionError):
    """Validated output could not be safely promoted."""


@dataclass(frozen=True)
class IdentityBinding:
    """Project-assigned identity data supplied by F1/current canonical records."""

    model_key: str
    vendor: str
    family: str
    mapping_basis: str = "exact_id"
    confidence: str = "HIGH"
    release: dict[str, str] | None = None
    open_weights: bool = False
    weight_view: str | None = None


class IdentityIndex:
    """Source-scoped exact alias index; it never falls back to display-name matching."""

    def __init__(self, bindings: Mapping[tuple[str, str], IdentityBinding] | None = None):
        self._bindings: dict[tuple[str, str], IdentityBinding] = dict(bindings or {})

    def add(self, source: str, external_id: str, binding: IdentityBinding) -> None:
        key = (source, external_id)
        previous = self._bindings.get(key)
        if previous is not None and previous.model_key != binding.model_key:
            raise SourceSchemaError(f"identity alias maps to multiple model keys: {source}:{external_id}")
        self._bindings[key] = binding

    def resolve(self, source: str, external_id: str) -> IdentityBinding | None:
        binding = self._bindings.get((source, external_id))
        if binding is None:
            return None
        # Heuristic aliases remain quarantined even if a caller included them in the index.
        if binding.mapping_basis == "heuristic":
            return None
        return binding

    @classmethod
    def from_model_records(cls, paths: Iterable[Path]) -> "IdentityIndex":
        """Load only explicit aliases from current 1.1.0 ModelRecord fixtures.

        This is a private bootstrap convenience. It does not join by a filename,
        display_name, vendor, or family.
        """

        index = cls()
        for path in sorted(paths):
            try:
                value = strict_json_loads(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
                raise SourceSchemaError(f"cannot load identity record: {path}") from exc
            binding = IdentityBinding(
                model_key=value["model_key"],
                vendor=value["vendor"],
                family=value["family"],
                mapping_basis="exact_id",
                confidence="HIGH",
                release=value.get("release"),
                open_weights=value["open_weights"],
                weight_view=value.get("weight_view"),
            )
            for alias in value.get("aliases", []):
                if alias.get("mapping_basis") == "heuristic":
                    continue
                index.add(alias["source"], alias["id"], IdentityBinding(
                    model_key=binding.model_key,
                    vendor=binding.vendor,
                    family=binding.family,
                    mapping_basis=alias["mapping_basis"],
                    confidence=alias["confidence"],
                    release=binding.release,
                    open_weights=binding.open_weights,
                    weight_view=binding.weight_view,
                ))
        return index

    @classmethod
    def from_repository(cls, project_root: Path) -> "IdentityIndex":
        paths = project_root.glob("data/public-registry/model_records/*.json")
        return cls.from_model_records(paths)


@dataclass(frozen=True)
class SourceEnvelope:
    source_id: str
    endpoint: str
    payload: Mapping[str, Any]
    fetched_at: str
    raw_body: str | None = None


@dataclass
class IngestionArtifact:
    """Canonical Layer-1 output plus source provenance, not a release snapshot."""

    model_records: list[dict[str, Any]] = field(default_factory=list)
    observations: list[dict[str, Any]] = field(default_factory=list)
    unresolved_identities: list[dict[str, Any]] = field(default_factory=list)
    pending_evidence: list[dict[str, Any]] = field(default_factory=list)
    provenance: list[dict[str, Any]] = field(default_factory=list)
    source_status: dict[str, str] = field(default_factory=dict)
    source_metadata: dict[str, dict[str, Any]] = field(default_factory=dict)
    volatile_as_of_refs: set[str] = field(default_factory=set, repr=False)

    def sorted_copy(self) -> "IngestionArtifact":
        return IngestionArtifact(
            model_records=sorted(self.model_records, key=lambda item: item["model_key"]),
            observations=sorted(self.observations, key=lambda item: item["obs_id"]),
            unresolved_identities=sorted(
                self.unresolved_identities,
                key=lambda item: (item["appeared_in"], item["surface"], item["seen_as"]),
            ),
            pending_evidence=sorted(self.pending_evidence, key=lambda item: item["pending_id"]),
            provenance=sorted(self.provenance, key=lambda item: item["provenance_ref"]),
            source_status=dict(sorted(self.source_status.items())),
            source_metadata={key: dict(value) for key, value in sorted(self.source_metadata.items())},
            volatile_as_of_refs=set(self.volatile_as_of_refs),
        )

    def counts(self) -> dict[str, int]:
        return {
            "models": len(self.model_records),
            "observations": len(self.observations),
            "unresolved": len(self.unresolved_identities),
            "pending": len(self.pending_evidence),
            "provenance": len(self.provenance),
        }

    def semantic_value(self) -> dict[str, Any]:
        """Content used for no-change detection; retrieval time is deliberately volatile."""

        value = self.sorted_copy()

        def without_retrieval_time(node: Any) -> Any:
            if isinstance(node, dict):
                return {
                    key: without_retrieval_time(child)
                    for key, child in node.items()
                    if key != "fetched_at"
                }
            if isinstance(node, list):
                return [without_retrieval_time(child) for child in node]
            return node

        semantic = without_retrieval_time({
            "model_records": value.model_records,
            "observations": value.observations,
            "unresolved_identities": value.unresolved_identities,
            "pending_evidence": value.pending_evidence,
            "provenance": value.provenance,
            "source_status": value.source_status,
            "source_metadata": value.source_metadata,
        })
        for provenance in semantic["provenance"]:
            if provenance["provenance_ref"] in value.volatile_as_of_refs:
                provenance.pop("as_of", None)
        for observation in semantic["observations"]:
            if observation["provenance_ref"] in value.volatile_as_of_refs:
                observation.pop("as_of", None)
        for model in semantic["model_records"]:
            for surface in model.get("surfaces", []):
                pricing = surface.get("pricing")
                if pricing and pricing.get("provenance_ref") in value.volatile_as_of_refs:
                    pricing.pop("as_of", None)
        return semantic

    def content_digest(self) -> str:
        encoded = _stable_json(self.semantic_value()).encode("utf-8")
        return "sha256:" + hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True)
class PromotionResult:
    status: str
    content_digest: str | None
    previous_digest: str | None
    directory: Path | None = None
    error: str | None = None


@dataclass(frozen=True)
class IngestionRun:
    status: str
    promotion: PromotionResult
    artifact: IngestionArtifact | None = None
    error_code: str | None = None
    error: str | None = None


@dataclass(frozen=True)
class PendingPromotionResult:
    """Deterministic application of already-accepted aliases only."""

    observations: tuple[dict[str, Any], ...]
    remaining: tuple[dict[str, Any], ...]


def promote_pending_evidence(
    pending_evidence: Iterable[dict[str, Any]],
    identity_index: IdentityIndex,
) -> PendingPromotionResult:
    """Apply accepted aliases without creating or mutating identity mappings.

    A pending source ID is resolved only through ``IdentityIndex.resolve``. A miss
    remains pending; this function has no path that calls ``IdentityIndex.add``.
    """

    canonical = canonicalize_pending_evidence(pending_evidence)
    if canonical.collisions:
        raise PromotionError(
            "pending evidence identity collision: " + ", ".join(canonical.collisions)
        )
    if any(not isinstance(item.get("pending_id"), str) for item in canonical.records):
        raise PromotionError("pending evidence identity is missing or invalid")

    promoted: list[dict[str, Any]] = []
    remaining: list[dict[str, Any]] = []
    for pending in canonical.records:
        source_id = pending.get("source_id")
        binding = identity_index.resolve("openrouter", source_id) if isinstance(source_id, str) else None
        if binding is None:
            remaining.append(dict(pending))
            continue
        subject = {
            "model_key": binding.model_key,
            "release": binding.release["tag"] if binding.release else None,
            "surface_ref": {"surface_kind": "aggregator", "surface": "openrouter"},
            "identity_confidence": binding.confidence if binding.confidence in {"HIGH", "MEDIUM", "LOW", "UNKNOWN"} else "UNKNOWN",
        }
        observation = {
            "schema_version": "1.2.0",
            "obs_id": "",
            "subject": subject,
            "harness_ref": dict(pending["harness_ref"]),
            "task_ref": pending.get("task_ref"),
            "invocation_profile": dict(pending["invocation_profile"]),
            "source": f"pending-promotion/{pending['source_id']}",
            "benchmark": dict(pending["benchmark"]),
            "metric": dict(pending["metric"]),
            "aggregation": dict(pending["aggregation"]),
            "temporal": dict(pending["temporal"]),
            "as_of": pending.get("as_of"),
            "fetched_at": pending["fetched_at"],
            "attribution": pending["attribution"],
            "provenance_ref": pending["provenance_ref"],
        }
        observation["obs_id"] = _record_id(
            "obs-promoted",
            {key: value for key, value in observation.items() if key not in {"obs_id", "fetched_at"}},
        )
        promoted.append(observation)
    observation_findings = _identity_collision_findings("Observation", promoted, "obs_id")
    if observation_findings:
        raise PromotionError("promoted observation identity collision: " + " | ".join(observation_findings))
    return PendingPromotionResult(tuple(promoted), tuple(remaining))


def _record_id(prefix: str, identity_material: Mapping[str, Any]) -> str:
    """Create a deterministic ID from canonical semantic identity material."""

    digest = hashlib.sha256(_stable_json(identity_material).encode("utf-8")).hexdigest()[:24]
    return f"{prefix}-{digest}"


def _ensure_datetime(value: str, field_name: str) -> str:
    if not isinstance(value, str) or not value:
        raise SourceSchemaError(f"{field_name} must be a non-empty ISO-8601 date-time")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise SourceSchemaError(f"{field_name} is not a valid ISO-8601 date-time") from exc
    if parsed.tzinfo is None:
        raise SourceSchemaError(f"{field_name} must include a timezone")
    return value


def _now_utc() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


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


def _number(value: Any, label: str, *, required: bool = True) -> float | None:
    if value is None and not required:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SourceSchemaError(f"{label} must be a number")
    try:
        result = float(value)
    except OverflowError as exc:
        raise SourceSchemaError(f"{label} must be finite") from exc
    if not math.isfinite(result):
        raise SourceSchemaError(f"{label} must be finite")
    return result


def _decimal_price(value: Any, label: str) -> float:
    if not isinstance(value, (str, int, float, Decimal)) or isinstance(value, bool):
        raise SourceSchemaError(f"{label} must be a numeric string or number")
    try:
        parsed = Decimal(str(value)) * Decimal(1_000_000)
    except InvalidOperation as exc:
        raise SourceSchemaError(f"{label} is not numeric") from exc
    if not parsed.is_finite():
        raise SourceSchemaError(f"{label} must be finite")
    if parsed < 0:
        raise SourceSchemaError(f"{label} must not be negative")
    try:
        result = float(parsed)
    except OverflowError as exc:
        raise SourceSchemaError(f"{label} must be finite") from exc
    if not math.isfinite(result):
        raise SourceSchemaError(f"{label} must be finite")
    return result


def _payload_digest(envelope: SourceEnvelope) -> str:
    body = envelope.raw_body if envelope.raw_body is not None else _stable_json(envelope.payload)
    return "sha256:" + hashlib.sha256(body.encode("utf-8")).hexdigest()


def _source_schema_fingerprint(adapter_name: str, fields: Iterable[str]) -> str:
    material = _stable_json({"adapter": adapter_name, "fields": sorted(fields)}).encode("utf-8")
    return "sha256:" + hashlib.sha256(material).hexdigest()


def _ref(source_id: str, record_id: str, endpoint: str, as_of: str | None) -> str:
    # The reference identifies the source record, not one retrieval event. Volatile
    # acquisition metadata remains in the provenance object and is excluded from the
    # no-change digest where the source has not supplied an as_of value.
    del as_of
    material = "|".join((source_id, record_id, endpoint)).encode("utf-8")
    return "prov-" + hashlib.sha256(material).hexdigest()[:24]


def _provenance(
    *,
    source_id: str,
    record_id: str,
    endpoint: str,
    as_of: str | None,
    fetched_at: str,
    source_identity_seen: str,
    resolved_to: str | None,
    mapping_basis: str,
    attribution: str,
    rights_ref: str,
    payload_sha256: str | None = None,
    adapter_version: str = ADAPTER_VERSION,
    source_schema_fingerprint: str | None = None,
    source_snapshot_id: str | None = None,
) -> dict[str, Any]:
    value = {
        "schema_version": SCHEMA_VERSION,
        "provenance_ref": _ref(source_id, record_id, endpoint, as_of),
        "source_id": source_id,
        "source_tier": SOURCE_TIER,
        "endpoint": endpoint,
        "as_of": as_of,
        "fetched_at": fetched_at,
        "acquisition": ACQUISITION,
        "source_identity_seen": source_identity_seen,
        "resolved_to": resolved_to,
        "mapping_basis": mapping_basis,
        "attribution": attribution,
        "rights_ref": rights_ref,
        "adapter_version": adapter_version,
        "source_snapshot_id": source_snapshot_id,
    }
    if payload_sha256 is not None:
        value["payload_sha256"] = payload_sha256
    if source_schema_fingerprint is not None:
        value["source_schema_fingerprint"] = source_schema_fingerprint
    return value


def _alias(source: str, external_id: str, mapping_basis: str, confidence: str) -> dict[str, str]:
    return {
        "source": source,
        "id": external_id,
        "mapping_basis": mapping_basis,
        "confidence": confidence,
    }


class OpenRouterModelsAdapter:
    """Normalize only OpenRouter catalog facts established by `/api/v1/models`."""

    ROOT_FIELDS = {"data", "total_count", "links"}
    PRICING_FIELDS = {
        "prompt", "completion", "image", "request", "input_cache_read", "input_cache_write",
        "audio", "audio_output", "image_output", "input_audio_cache", "input_cache_write_1h",
        "internal_reasoning", "overrides", "web_search",
    }
    ITEM_FIELDS = {
        "architecture", "canonical_slug", "context_length", "created", "default_parameters",
        "description", "expiration_date", "id", "knowledge_cutoff", "links", "name",
        "per_request_limits", "pricing", "supported_parameters", "supported_voices",
        "top_provider", "benchmarks", "hugging_face_id", "reasoning", "alias_target",
    }
    REASONING_FIELDS = {
        "mandatory", "default_effort", "supported_efforts", "default_enabled", "supports_max_tokens",
    }
    ALIAS_TARGET_FIELDS = {"name", "slug"}

    def __init__(self, identity_index: IdentityIndex):
        self.identity_index = identity_index

    def normalize(self, envelope: SourceEnvelope) -> IngestionArtifact:
        payload = _require_dict(envelope.payload, "models response")
        _strict_keys(payload, self.ROOT_FIELDS, "models response")
        data = payload.get("data")
        if not isinstance(data, list):
            raise SourceSchemaError("models response.data must be an array")
        if "total_count" in payload and (isinstance(payload["total_count"], bool) or not isinstance(payload["total_count"], int) or payload["total_count"] < 0):
            raise SourceSchemaError("models response.total_count must be a non-negative integer")
        if "links" in payload and payload["links"] is not None:
            links = _require_dict(payload["links"], "models response.links")
            _strict_keys(links, {"next"}, "models response.links")
            if "next" in links and links["next"] is not None and not isinstance(links["next"], str):
                raise SourceSchemaError("models response.links.next must be a string or null")
        _ensure_datetime(envelope.fetched_at, "fetched_at")
        artifact = IngestionArtifact(
            source_status={MODELS_SOURCE_ID: "ok"},
            source_metadata={MODELS_SOURCE_ID: {
                "adapter_version": ADAPTER_VERSION,
                "payload_digest": _payload_digest(envelope),
                "record_count": len(data),
                "pending_count": 0,
                "source_schema_fingerprint": _source_schema_fingerprint("openrouter-models", self.ROOT_FIELDS | self.ITEM_FIELDS),
            }},
        )
        seen_external_ids: set[str] = set()
        for index, raw in enumerate(data):
            item = _require_dict(raw, f"models response.data[{index}]")
            _strict_keys(item, self.ITEM_FIELDS, f"models response.data[{index}]")
            external_id = _string(item.get("id"), f"models response.data[{index}].id")
            if external_id in seen_external_ids:
                raise SourceSchemaError(f"models response contains duplicate id: {external_id}")
            seen_external_ids.add(external_id)
            self._validate_live_extensions(item, index)
            self._normalize_item(item, envelope, artifact, index)
        artifact.source_metadata[MODELS_SOURCE_ID]["record_count"] = len(artifact.model_records)
        return artifact.sorted_copy()

    @staticmethod
    def _validate_live_extensions(item: dict[str, Any], index: int) -> None:
        prefix = f"models response.data[{index}]"
        if "hugging_face_id" in item:
            hugging_face_id = item.get("hugging_face_id")
            if hugging_face_id is not None and not isinstance(hugging_face_id, str):
                raise SourceSchemaError(f"{prefix}.hugging_face_id must be a string or null")
        reasoning = item.get("reasoning")
        if reasoning is not None:
            reasoning = _require_dict(reasoning, f"{prefix}.reasoning")
            _strict_keys(reasoning, OpenRouterModelsAdapter.REASONING_FIELDS, f"{prefix}.reasoning")
            if "mandatory" in reasoning and not isinstance(reasoning["mandatory"], bool):
                raise SourceSchemaError(f"{prefix}.reasoning.mandatory must be a boolean")
            if "default_enabled" in reasoning and not isinstance(reasoning["default_enabled"], bool):
                raise SourceSchemaError(f"{prefix}.reasoning.default_enabled must be a boolean")
            if "supports_max_tokens" in reasoning and not isinstance(reasoning["supports_max_tokens"], bool):
                raise SourceSchemaError(f"{prefix}.reasoning.supports_max_tokens must be a boolean")
            if "default_effort" in reasoning:
                _string(reasoning.get("default_effort"), f"{prefix}.reasoning.default_effort", required=False)
            if "supported_efforts" in reasoning:
                efforts = reasoning["supported_efforts"]
                if not isinstance(efforts, list) or not all(isinstance(value, str) and value for value in efforts):
                    raise SourceSchemaError(f"{prefix}.reasoning.supported_efforts must be string[]")
        alias_target = item.get("alias_target")
        if alias_target is not None:
            alias_target = _require_dict(alias_target, f"{prefix}.alias_target")
            _strict_keys(alias_target, OpenRouterModelsAdapter.ALIAS_TARGET_FIELDS, f"{prefix}.alias_target")
            _string(alias_target.get("name"), f"{prefix}.alias_target.name")
            _string(alias_target.get("slug"), f"{prefix}.alias_target.slug")

    def _normalize_item(
        self,
        item: dict[str, Any],
        envelope: SourceEnvelope,
        artifact: IngestionArtifact,
        index: int,
    ) -> None:
        external_id = _string(item.get("id"), f"models response.data[{index}].id")
        display_name = _string(item.get("name"), f"models response.data[{index}].name")
        canonical_slug = _string(item.get("canonical_slug"), "canonical_slug", required=False)
        # Resolve each label on its own. A row whose id and canonical_slug name
        # two different canonical models is a conflict, never a merge, and a
        # label that did not resolve does not inherit the other's confidence.
        id_binding = self.identity_index.resolve("openrouter", external_id)
        slug_binding = None
        if canonical_slug and canonical_slug != external_id:
            slug_binding = self.identity_index.resolve("openrouter", canonical_slug)
        conflict = (
            id_binding is not None
            and slug_binding is not None
            and id_binding.model_key != slug_binding.model_key
        )
        binding = None if conflict else (id_binding or slug_binding)
        as_of = None
        if binding is None:
            record_id = external_id
            provenance = _provenance(
                source_id=MODELS_SOURCE_ID,
                record_id=record_id,
                endpoint=envelope.endpoint,
                as_of=as_of,
                fetched_at=envelope.fetched_at,
                source_identity_seen=external_id,
                resolved_to=None,
                mapping_basis="exact_id",
                attribution="OpenRouter model catalog response; identity remains unresolved.",
                rights_ref="L0",
                payload_sha256=_payload_digest(envelope),
                source_schema_fingerprint=_source_schema_fingerprint("openrouter-models", self.ROOT_FIELDS | self.ITEM_FIELDS),
            )
            artifact.provenance.append(provenance)
            artifact.volatile_as_of_refs.add(provenance["provenance_ref"])
            artifact.unresolved_identities.append({
                "schema_version": SCHEMA_VERSION,
                "seen_as": external_id,
                "surface": "openrouter",
                "appeared_in": MODELS_SOURCE_ID,
                "note": (
                    f"IDENTITY_CONFLICT: id resolves to {id_binding.model_key} but canonical_slug "
                    f"{canonical_slug} resolves to {slug_binding.model_key}; held for review, not merged."
                    if conflict
                    else "No exact F1-authorized canonical alias; display name and namespace were not used to join."
                ),
            })
            return

        if binding.mapping_basis == "heuristic":
            raise SourceSchemaError("heuristic identity alias reached normalization")
        architecture = item.get("architecture")
        if architecture is not None:
            architecture = _require_dict(architecture, f"models response.data[{index}].architecture")
            _strict_keys(
                architecture,
                {"input_modalities", "modality", "output_modalities", "instruct_type", "tokenizer", "max_completion_tokens", "is_moderated"},
                f"models response.data[{index}].architecture",
            )
        supported = item.get("supported_parameters")
        if supported is not None:
            if not isinstance(supported, list) or not all(isinstance(value, str) and value for value in supported):
                raise SourceSchemaError(f"models response.data[{index}].supported_parameters must be string[]")
        context_tokens = item.get("context_length")
        if context_tokens is not None and (isinstance(context_tokens, bool) or not isinstance(context_tokens, int) or context_tokens < 1):
            raise SourceSchemaError(f"models response.data[{index}].context_length must be a positive integer")
        modalities = architecture.get("input_modalities", []) if architecture else []
        if not isinstance(modalities, list) or not all(isinstance(value, str) and value for value in modalities):
            raise SourceSchemaError(f"models response.data[{index}].architecture.input_modalities must be string[]")
        pricing = self._pricing(item.get("pricing"), index, envelope, external_id)
        provenance = _provenance(
            source_id=MODELS_SOURCE_ID,
            record_id=external_id,
            endpoint=envelope.endpoint,
            as_of=as_of,
            fetched_at=envelope.fetched_at,
            source_identity_seen=external_id,
            resolved_to=binding.model_key,
            mapping_basis=binding.mapping_basis,
            attribution="OpenRouter model catalog response.",
            rights_ref="L0",
            payload_sha256=_payload_digest(envelope),
            source_schema_fingerprint=_source_schema_fingerprint("openrouter-models", self.ROOT_FIELDS | self.ITEM_FIELDS),
        )
        artifact.provenance.append(provenance)
        artifact.volatile_as_of_refs.add(provenance["provenance_ref"])
        provenance_ref = provenance["provenance_ref"]
        aliases = []
        if id_binding is not None:
            aliases.append(_alias("openrouter", external_id, id_binding.mapping_basis, id_binding.confidence))
        if slug_binding is not None:
            aliases.append(_alias("openrouter", canonical_slug, slug_binding.mapping_basis, slug_binding.confidence))
        declared: dict[str, Any] = {}
        if context_tokens is not None:
            declared["context_tokens"] = {"value": context_tokens, "provenance_ref": provenance_ref}
        if modalities:
            declared["modalities_in"] = sorted(set(modalities))
        if supported is not None:
            supported_set = set(supported)
            declared["tools"] = bool({"tools", "tool_choice"} & supported_set)
            declared["structured_output"] = bool({"structured_outputs", "response_format"} & supported_set)
        surface = {
            "schema_version": SCHEMA_VERSION,
            "surface_kind": "aggregator",
            "surface": "openrouter",
            "surface_id": external_id,
            "label": display_name,
            "availability": "claimed_available",
            "serving_route": None,
            "pricing": pricing,
            "context_tokens": None,
            "lifecycle": [],
            "provenance_ref": provenance_ref,
            "note": "Listed by OpenRouter; callable status and backend route are not established by catalog ingestion.",
        }
        model: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "model_key": binding.model_key,
            "display_name": display_name,
            "vendor": binding.vendor,
            "family": binding.family,
            "record_state": "DISCOVERED",
            "aliases": sorted(aliases, key=lambda value: (value["source"], value["id"])),
            "surfaces": [surface],
            "open_weights": binding.open_weights,
            "weight_view": binding.weight_view,
        }
        if binding.release is not None:
            model["release"] = binding.release
        if declared:
            model["declared"] = declared
        artifact.model_records.append(model)

    @staticmethod
    def _pricing(
        value: Any,
        index: int,
        envelope: SourceEnvelope,
        external_id: str,
    ) -> dict[str, Any] | None:
        if value is None:
            return None
        pricing = _require_dict(value, f"models response.data[{index}].pricing")
        _strict_keys(pricing, OpenRouterModelsAdapter.PRICING_FIELDS, f"models response.data[{index}].pricing")
        for field_name, field_value in pricing.items():
            if field_name == "overrides":
                if not isinstance(field_value, list):
                    raise SourceSchemaError(f"models response.data[{index}].pricing.overrides must be an array")
            elif field_value is not None and (
                not isinstance(field_value, (str, int, float)) or isinstance(field_value, bool)
            ):
                raise SourceSchemaError(
                    f"models response.data[{index}].pricing.{field_name} must be a scalar price value or null"
                )
        if "prompt" not in pricing or "completion" not in pricing:
            return None
        ref = _ref(MODELS_SOURCE_ID, external_id, envelope.endpoint, envelope.fetched_at)
        return {
            "input_per_mtok": _decimal_price(pricing["prompt"], "pricing.prompt"),
            "output_per_mtok": _decimal_price(pricing["completion"], "pricing.completion"),
            "currency": "USD",
            "scope": "list",
            "as_of": envelope.fetched_at,
            "provenance_ref": ref,
        }


class OpenRouterBenchmarksAdapter:
    """Normalize source-defined benchmark measurements without semantic mapping."""

    ROOT_FIELDS = {"data", "meta"}
    META_FIELDS = {"as_of", "citation", "model_count", "source", "source_url", "task_type", "version", "policy_version", "arena", "category"}
    ITEM_FIELDS = {
        "source", "model_permaslug", "display_name", "citation", "source_url", "harness",
        "harness_version", "reasoning_config", "last_run_timestamp", "agentic_index", "coding_index",
        "intelligence_index", "accuracy", "accuracy_stddev", "avg_cost_per_task", "benchmark_type",
        "total_tasks", "elo", "win_rate", "rank", "arena", "category", "version", "task_type",
        "pricing", "avg_generation_time_ms", "tournament_stats", "policy_version",
    }

    def __init__(self, identity_index: IdentityIndex):
        self.identity_index = identity_index

    def normalize(self, envelope: SourceEnvelope) -> IngestionArtifact:
        payload = _require_dict(envelope.payload, "benchmarks response")
        _strict_keys(payload, self.ROOT_FIELDS, "benchmarks response")
        data = payload.get("data")
        if not isinstance(data, list):
            raise SourceSchemaError("benchmarks response.data must be an array")
        meta = payload.get("meta", {})
        meta = _require_dict(meta, "benchmarks response.meta")
        _strict_keys(meta, self.META_FIELDS, "benchmarks response.meta")
        if "model_count" in meta and meta["model_count"] is not None and (isinstance(meta["model_count"], bool) or not isinstance(meta["model_count"], int) or meta["model_count"] < 0):
            raise SourceSchemaError("benchmarks response.meta.model_count must be a non-negative integer")
        for field_name in ("citation", "source", "source_url", "task_type", "version", "policy_version", "arena", "category"):
            if field_name in meta and meta[field_name] is not None and not isinstance(meta[field_name], str):
                raise SourceSchemaError(f"benchmarks response.meta.{field_name} must be a string or null")
        fetched_at = _ensure_datetime(envelope.fetched_at, "fetched_at")
        meta_as_of = meta.get("as_of")
        if meta_as_of is not None:
            _ensure_datetime(meta_as_of, "benchmarks response.meta.as_of")
        artifact = IngestionArtifact(
            source_status={BENCHMARKS_SOURCE_ID: "ok"},
            source_metadata={BENCHMARKS_SOURCE_ID: {
                "adapter_version": ADAPTER_VERSION,
                "payload_digest": _payload_digest(envelope),
                "record_count": len(data),
                "pending_count": 0,
                "source_schema_fingerprint": _source_schema_fingerprint("openrouter-benchmarks", self.ROOT_FIELDS | self.META_FIELDS | self.ITEM_FIELDS),
            }},
        )
        for index, raw in enumerate(data):
            item = _require_dict(raw, f"benchmarks response.data[{index}]")
            _strict_keys(item, self.ITEM_FIELDS, f"benchmarks response.data[{index}]")
            self._validate_live_extensions(item, index)
            self._normalize_item(item, meta, envelope, artifact, index)
        artifact.source_metadata[BENCHMARKS_SOURCE_ID]["record_count"] = len(artifact.observations)
        return artifact.sorted_copy()

    @staticmethod
    def _validate_live_extensions(item: dict[str, Any], index: int) -> None:
        prefix = f"benchmarks response.data[{index}]"
        if "avg_generation_time_ms" in item and item["avg_generation_time_ms"] is not None:
            value = _number(item["avg_generation_time_ms"], f"{prefix}.avg_generation_time_ms")
            if value < 0:
                raise SourceSchemaError(f"{prefix}.avg_generation_time_ms must not be negative")
        tournament_stats = item.get("tournament_stats")
        if tournament_stats is not None:
            tournament_stats = _require_dict(tournament_stats, f"{prefix}.tournament_stats")
            _strict_keys(
                tournament_stats,
                {"first_place", "second_place", "third_place", "fourth_place", "total"},
                f"{prefix}.tournament_stats",
            )
            for field_name in ("first_place", "second_place", "third_place", "fourth_place", "total"):
                value = tournament_stats.get(field_name)
                if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                    raise SourceSchemaError(f"{prefix}.tournament_stats.{field_name} must be a non-negative integer")

    def _normalize_item(
        self,
        item: dict[str, Any],
        meta: dict[str, Any],
        envelope: SourceEnvelope,
        artifact: IngestionArtifact,
        index: int,
    ) -> None:
        source = _string(item.get("source"), f"benchmarks response.data[{index}].source")
        if source not in {"artificial-analysis", "design-arena", "openrouter"}:
            raise SourceSchemaError(f"unsupported authorized benchmark source: {source}")
        external_id = _string(item.get("model_permaslug"), f"benchmarks response.data[{index}].model_permaslug")
        binding = self.identity_index.resolve("openrouter", external_id)
        metrics = self._metrics(item, meta, source, index)
        if not metrics:
            raise SourceSchemaError(f"benchmarks response.data[{index}] has no supported typed metric")
        source_as_of = item.get("last_run_timestamp") or meta.get("as_of")
        if source_as_of is not None:
            _ensure_datetime(source_as_of, f"benchmarks response.data[{index}].as_of")
        as_of = source_as_of
        attribution = item.get("citation") or meta.get("citation") or item.get("source_url") or meta.get("source_url")
        if not isinstance(attribution, str) or not attribution:
            attribution = "OpenRouter benchmarks response; no item citation supplied."
        explicit_harness = item.get("harness")
        explicit_harness = explicit_harness if isinstance(explicit_harness, str) and explicit_harness else None
        explicit_harness_version = item.get("harness_version")
        explicit_harness_version = explicit_harness_version if isinstance(explicit_harness_version, str) and explicit_harness_version else None
        harness_ref = {
            "harness_id": explicit_harness,
            "harness_version": explicit_harness_version,
            "source_label": explicit_harness,
        }
        invocation = {
            "reasoning_config": item.get("reasoning_config") if isinstance(item.get("reasoning_config"), str) and item.get("reasoning_config") else UNKNOWN,
            "harness": explicit_harness or UNKNOWN,
            "harness_version": explicit_harness_version,
            "effort_label": None,
            "provider_ref": None,
        }
        version = item.get("version") or meta.get("version") or UNKNOWN
        if not isinstance(version, str) or not version:
            raise SourceSchemaError(f"benchmarks response.data[{index}].version must be a string when present")
        policy_version = item.get("policy_version") or meta.get("policy_version")
        if policy_version is not None and (not isinstance(policy_version, str) or not policy_version):
            raise SourceSchemaError(f"benchmarks response.data[{index}].policy_version must be a string when present")
        temporal = {
            "aggregate_as_of": source_as_of,
            "observed_at": item.get("last_run_timestamp") if item.get("last_run_timestamp") else None,
            "window_start": None,
            "window_end": None,
        }
        benchmark_base = {
            "version": version,
            "policy_version": policy_version,
            "source_label": source,
            "harness": explicit_harness,
        }
        task_ref = None
        aggregation_base = {
            "kind": "benchmark_aggregate",
            "window_size": None,
            "window_unit": None,
        }
        if binding is None:
            provenance = _provenance(
                source_id=BENCHMARKS_SOURCE_ID,
                record_id=_record_id(
                    "source-record",
                    {"source": source, "source_identity": external_id, "source_record": item},
                ),
                endpoint=envelope.endpoint,
                as_of=as_of,
                fetched_at=envelope.fetched_at,
                source_identity_seen=external_id,
                resolved_to=None,
                mapping_basis="exact_id",
                attribution=attribution,
                rights_ref="L1+L1b",
                payload_sha256=_payload_digest(envelope),
                source_schema_fingerprint=_source_schema_fingerprint("openrouter-benchmarks", self.ROOT_FIELDS | self.META_FIELDS | self.ITEM_FIELDS),
            )
            artifact.provenance.append(provenance)
            if source_as_of is None:
                artifact.volatile_as_of_refs.add(provenance["provenance_ref"])
            artifact.unresolved_identities.append({
                "schema_version": SCHEMA_VERSION,
                "seen_as": external_id,
                "surface": "openrouter",
                "appeared_in": f"{BENCHMARKS_SOURCE_ID}/{source}",
                "note": "No exact accepted canonical alias; execution evidence is retained as PendingEvidence and no false Observation was emitted.",
            })
            for metric_index, metric in enumerate(metrics):
                metric_value = {
                    "kind": metric["kind"],
                    "value": metric["value"],
                    "unit": metric["unit"],
                    "n": metric.get("n"),
                    "stddev": metric.get("stddev"),
                    "source_label": metric.get("source_label"),
                }
                aggregation = {**aggregation_base, "population_n": metric.get("n")}
                benchmark_value = {"id": metric["benchmark_id"], **benchmark_base}
                pending_identity = {
                    "source_id": external_id,
                    "source_identity_label": item.get("display_name") if isinstance(item.get("display_name"), str) and item.get("display_name") else external_id,
                    "benchmark": benchmark_value,
                    "task_ref": task_ref,
                    "harness_ref": harness_ref,
                    "invocation_profile": invocation,
                    "metric": metric_value,
                    "aggregation": aggregation,
                    "temporal": temporal,
                    "provenance_ref": provenance["provenance_ref"],
                }
                pending_id = _record_id("pending-or", pending_identity)
                artifact.pending_evidence.append({
                    "schema_version": SCHEMA_VERSION,
                    "pending_id": pending_id,
                    "source_identity_label": item.get("display_name") if isinstance(item.get("display_name"), str) and item.get("display_name") else external_id,
                    "source_id": external_id,
                    "task_ref": task_ref,
                    "harness_ref": harness_ref,
                    "invocation_profile": invocation,
                    "benchmark": benchmark_value,
                    "metric": metric_value,
                    "aggregation": aggregation,
                    "temporal": temporal,
                    "as_of": as_of,
                    "fetched_at": envelope.fetched_at,
                    "attribution": attribution,
                    "provenance_ref": provenance["provenance_ref"],
                })
            artifact.source_metadata[BENCHMARKS_SOURCE_ID]["pending_count"] += len(metrics)
            return
        for metric_index, metric in enumerate(metrics):
            benchmark_id = metric["benchmark_id"]
            metric_value = {
                "kind": metric["kind"],
                "value": metric["value"],
                "unit": metric["unit"],
                "n": metric.get("n"),
                "stddev": metric.get("stddev"),
                "source_label": metric.get("source_label"),
            }
            aggregation = {**aggregation_base, "population_n": metric.get("n")}
            benchmark_value = {"id": benchmark_id, **benchmark_base}
            identity_context = {
                "source": source,
                "source_identity": external_id,
                "benchmark": benchmark_value,
                "task_ref": task_ref,
                "harness_ref": harness_ref,
                "invocation_profile": invocation,
                "metric": metric_value,
                "aggregation": aggregation,
                "temporal": temporal,
            }
            record_id = _record_id(
                "source-record",
                {**identity_context, "metric_index": metric_index, "source_record": item},
            )
            provenance = _provenance(
                source_id=BENCHMARKS_SOURCE_ID,
                record_id=record_id,
                endpoint=envelope.endpoint,
                as_of=as_of,
                fetched_at=envelope.fetched_at,
                source_identity_seen=external_id,
                resolved_to=binding.model_key,
                mapping_basis=binding.mapping_basis,
                attribution=attribution,
                rights_ref="L1+L1b",
                payload_sha256=_payload_digest(envelope),
                source_schema_fingerprint=_source_schema_fingerprint("openrouter-benchmarks", self.ROOT_FIELDS | self.META_FIELDS | self.ITEM_FIELDS),
            )
            artifact.provenance.append(provenance)
            if source_as_of is None:
                artifact.volatile_as_of_refs.add(provenance["provenance_ref"])
            subject = {
                "model_key": binding.model_key,
                "release": binding.release["tag"] if binding.release else None,
                "surface_ref": {"surface_kind": "aggregator", "surface": "openrouter"},
                "identity_confidence": binding.confidence if binding.confidence in {"HIGH", "MEDIUM", "LOW", "UNKNOWN"} else "UNKNOWN",
            }
            observation = {
                "schema_version": SCHEMA_VERSION,
                "obs_id": "",
                "subject": subject,
                "harness_ref": harness_ref,
                "task_ref": task_ref,
                "invocation_profile": invocation,
                "source": f"{BENCHMARKS_SOURCE_ID}/{source}",
                "benchmark": benchmark_value,
                "metric": metric_value,
                "aggregation": aggregation,
                "temporal": temporal,
                "as_of": as_of,
                "fetched_at": envelope.fetched_at,
                "attribution": attribution,
                "provenance_ref": provenance["provenance_ref"],
            }
            observation["obs_id"] = _record_id(
                "obs-or",
                {key: value for key, value in observation.items() if key not in {"obs_id", "fetched_at"}},
            )
            artifact.observations.append(observation)

    @staticmethod
    def _metrics(item: dict[str, Any], meta: dict[str, Any], source: str, index: int) -> list[dict[str, Any]]:
        metrics: list[dict[str, Any]] = []
        if source == "artificial-analysis":
            for field_name in ("intelligence_index", "coding_index", "agentic_index"):
                value = item.get(field_name)
                if value is not None:
                    numeric = _number(value, f"benchmarks response.data[{index}].{field_name}")
                    metrics.append({
                        "benchmark_id": f"artificial-analysis/{field_name.replace('_', '-')}",
                        "kind": "index",
                        "value": numeric,
                        "unit": "aa-index-points",
                        "n": None,
                        "stddev": None,
                        "source_label": field_name,
                    })
        elif source == "openrouter":
            benchmark_type = _string(item.get("benchmark_type"), "benchmark_type", required=False)
            if item.get("accuracy") is not None or item.get("avg_cost_per_task") is not None:
                if not benchmark_type:
                    raise SourceSchemaError(f"benchmarks response.data[{index}] requires benchmark_type for OpenRouter metrics")
                n = item.get("total_tasks")
                if n is not None and (isinstance(n, bool) or not isinstance(n, int) or n < 1):
                    raise SourceSchemaError(f"benchmarks response.data[{index}].total_tasks must be a positive integer")
                stddev = item.get("accuracy_stddev")
                if stddev is not None:
                    stddev = _number(stddev, f"benchmarks response.data[{index}].accuracy_stddev")
                    if stddev < 0:
                        raise SourceSchemaError(f"benchmarks response.data[{index}].accuracy_stddev must not be negative")
                if item.get("accuracy") is not None:
                    accuracy = _number(item["accuracy"], f"benchmarks response.data[{index}].accuracy")
                    metrics.append({"benchmark_id": f"openrouter/{benchmark_type}", "kind": "accuracy", "value": accuracy, "unit": "fraction", "n": n, "stddev": stddev, "source_label": "accuracy"})
                if item.get("avg_cost_per_task") is not None:
                    cost = _number(item["avg_cost_per_task"], f"benchmarks response.data[{index}].avg_cost_per_task")
                    metrics.append({"benchmark_id": f"openrouter/{benchmark_type}", "kind": "cost_per_task", "value": cost, "unit": "USD/task", "n": n, "stddev": None, "source_label": "avg_cost_per_task"})
        elif source == "design-arena":
            if item.get("elo") is not None:
                elo = _number(item["elo"], f"benchmarks response.data[{index}].elo")
                arena = item.get("arena") or meta.get("arena")
                category = item.get("category") or meta.get("category")
                suffix = "/".join(str(value) for value in (arena, category) if isinstance(value, str) and value)
                benchmark_id = f"design-arena/{suffix}" if suffix else "design-arena/elo"
                metrics.append({"benchmark_id": benchmark_id, "kind": "elo", "value": elo, "unit": "elo", "n": None, "stddev": None, "source_label": "elo"})
        return metrics


def normalize_openrouter_payloads(
    *,
    models_payload: Mapping[str, Any],
    identity_index: IdentityIndex,
    fetched_at: str,
    benchmarks_payload: Mapping[str, Any] | None = None,
    benchmarks_fetched_at: str | None = None,
) -> IngestionArtifact:
    """Normalize one all-or-nothing source set from in-memory payloads."""

    models = OpenRouterModelsAdapter(identity_index).normalize(SourceEnvelope(
        source_id=MODELS_SOURCE_ID,
        endpoint=MODELS_ENDPOINT,
        payload=models_payload,
        fetched_at=fetched_at,
    ))
    if benchmarks_payload is not None:
        benchmarks = OpenRouterBenchmarksAdapter(identity_index).normalize(SourceEnvelope(
            source_id=BENCHMARKS_SOURCE_ID,
            endpoint=BENCHMARKS_ENDPOINT,
            payload=benchmarks_payload,
            fetched_at=benchmarks_fetched_at or fetched_at,
        ))
        models.model_records.extend(benchmarks.model_records)
        models.observations.extend(benchmarks.observations)
        models.unresolved_identities.extend(benchmarks.unresolved_identities)
        models.pending_evidence.extend(benchmarks.pending_evidence)
        models.provenance.extend(benchmarks.provenance)
        models.source_status.update(benchmarks.source_status)
        models.source_metadata.update(benchmarks.source_metadata)
    return models.sorted_copy()


def _identity_collision_findings(
    object_type: str,
    objects: Iterable[dict[str, Any]],
    identity_field: str,
) -> list[str]:
    """Reject duplicate IDs before any keyed artifact storage can overwrite data."""

    findings: list[str] = []
    first_by_id: dict[str, str] = {}
    for index, item in enumerate(objects):
        identity = item.get(identity_field)
        if not isinstance(identity, str):
            continue
        canonical = _stable_json(item)
        previous = first_by_id.get(identity)
        if previous is None:
            first_by_id[identity] = canonical
            continue
        label = {
            "Observation": "OBSERVATION",
            "PendingEvidence": "PENDING_EVIDENCE",
        }.get(object_type, object_type.upper())
        code = f"{label}_ID_DUPLICATE" if previous == canonical else f"{label}_ID_COLLISION"
        findings.append(f"{object_type}[{index}]: {code}: {identity}")
    return findings


def validate_artifact(artifact: IngestionArtifact, validator: LocalSchemaValidator | None = None) -> list[str]:
    """Validate canonical objects, provenance links, and P2 prohibited-field boundaries."""

    validator = validator or LocalSchemaValidator()
    value = artifact.sorted_copy()
    findings: list[str] = []
    findings.extend(finding.format() for finding in finite_numeric_findings(value.semantic_value()))
    if findings:
        return findings
    pending_canonicalization = canonicalize_pending_evidence(value.pending_evidence)
    provenance_by_ref = {item["provenance_ref"]: item for item in value.provenance}
    if len(provenance_by_ref) != len(value.provenance):
        findings.append("$: PROVENANCE_DUPLICATE: duplicate provenance_ref")
    for object_type, objects, schema_name in (
        ("ModelRecord", value.model_records, "model_record.schema.json"),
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
    for pending_id in pending_canonicalization.collisions:
        findings.append(f"PendingEvidence: PENDING_EVIDENCE_ID_COLLISION: {pending_id}")
    for index, model in enumerate(value.model_records):
        for surface in model["surfaces"]:
            if surface["surface_kind"] == "aggregator" and surface["serving_route"] is not None:
                # Routes may be represented by the schema, but P2 never creates one.
                findings.append(f"ModelRecord[{index}].surfaces: ROUTE_INVENTION: P2 output must not invent a serving route")
            if surface["provenance_ref"] not in provenance_by_ref:
                findings.append(f"ModelRecord[{index}].surfaces: PROVENANCE_MISSING: {surface['provenance_ref']}")
            if surface["pricing"] is not None and surface["pricing"]["provenance_ref"] not in provenance_by_ref:
                findings.append(f"ModelRecord[{index}].surfaces.pricing: PROVENANCE_MISSING: {surface['pricing']['provenance_ref']}")
        if "declared" in model:
            for field_name in ("context_tokens", "max_output_tokens"):
                if field_name in model["declared"] and model["declared"][field_name]["provenance_ref"] not in provenance_by_ref:
                    findings.append(f"ModelRecord[{index}].declared.{field_name}: PROVENANCE_MISSING")
    for index, observation in enumerate(value.observations):
        if observation["provenance_ref"] not in provenance_by_ref:
            findings.append(f"Observation[{index}]: PROVENANCE_MISSING: {observation['provenance_ref']}")
    for index, pending in enumerate(value.pending_evidence):
        if pending["provenance_ref"] not in provenance_by_ref:
            findings.append(f"PendingEvidence[{index}]: PROVENANCE_MISSING: {pending['provenance_ref']}")
    unresolved_keys = {(item["appeared_in"], item["surface"], item["seen_as"]) for item in value.unresolved_identities}
    for provenance in value.provenance:
        if provenance["resolved_to"] is None:
            expected = (provenance["source_id"], "openrouter", provenance["source_identity_seen"])
            if not any(
                (
                    key[0] == provenance["source_id"]
                    or key[0].startswith(provenance["source_id"] + "/")
                )
                and key[2] == provenance["source_identity_seen"]
                for key in unresolved_keys
            ):
                findings.append(f"Provenance[{provenance['provenance_ref']}]: UNRESOLVED_TRACE_MISSING")
    return findings


class AtomicPromoter:
    """Promote only validated output through an atomic pointer in local ignored storage."""

    _COLLECTIONS = (
        ("model_records", "models", "model_key"),
        ("observations", "observations", "obs_id"),
        ("pending_evidence", "pending", "pending_id"),
        ("unresolved_identities", "unresolved", None),
        ("provenance", "provenance", "provenance_ref"),
    )
    _MANIFEST_FIELDS = {
        "p2_artifact",
        "schema_version",
        "content_digest",
        "counts",
        "source_status",
        "sources",
    }
    _POINTER_FIELDS = {"schema_version", "content_digest", "directory"}
    _DIGEST_PREFIX = "sha256:"

    def __init__(self, root: Path, validator: LocalSchemaValidator | None = None):
        self.root = root
        self.snapshots = root / "snapshots"
        self.pointer = root / "CURRENT.json"
        self.validator = validator or LocalSchemaValidator()

    def _promotion_error(self, message: str) -> Exception:
        """Allow source-specific promoters to preserve their public error type."""

        return PromotionError(message)

    def _validate_stored_artifact(self, artifact: IngestionArtifact) -> list[str]:
        """Use the OpenRouter canonical validator for the shared state authority."""

        return validate_artifact(artifact, self.validator)

    @staticmethod
    def _read_json_object(path: Path, label: str) -> dict[str, Any]:
        try:
            path_mode = os.lstat(path).st_mode
        except OSError as exc:
            raise ValueError(f"{label} is not a regular file") from exc
        if not stat.S_ISREG(path_mode):
            raise ValueError(f"{label} is not a regular file")
        try:
            value = strict_json_loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
            raise ValueError(f"{label} is not valid JSON") from exc
        if not isinstance(value, dict):
            raise ValueError(f"{label} must be a JSON object")
        return value

    @classmethod
    def _valid_digest(cls, value: Any) -> bool:
        return (
            isinstance(value, str)
            and value.startswith(cls._DIGEST_PREFIX)
            and len(value) == len(cls._DIGEST_PREFIX) + 64
            and all(character in "0123456789abcdef" for character in value.removeprefix(cls._DIGEST_PREFIX))
        )

    def _contained_snapshot_directory(self, directory_name: Any, expected_digest: str | None = None) -> Path:
        if not isinstance(directory_name, str) or not directory_name:
            raise self._promotion_error("current pointer directory is invalid")
        identifier = Path(directory_name)
        if identifier.is_absolute() or len(identifier.parts) != 1 or identifier.name != directory_name:
            raise self._promotion_error("current pointer directory escapes snapshots root")
        snapshots_root = self.snapshots.absolute().resolve()
        lexical_target = (self.snapshots / identifier).absolute()
        try:
            resolved_target = lexical_target.resolve()
            resolved_target.relative_to(snapshots_root)
        except (OSError, RuntimeError, ValueError) as exc:
            raise self._promotion_error("current pointer directory escapes snapshots root") from exc
        if lexical_target.is_symlink():
            raise self._promotion_error("current pointer target must not be a symlink")
        if expected_digest is not None and directory_name != expected_digest.removeprefix(self._DIGEST_PREFIX):
            raise self._promotion_error("current pointer directory identity does not match content_digest")
        if not lexical_target.is_dir():
            raise self._promotion_error("current pointer target is missing; refusing to overwrite working state")
        return lexical_target

    @classmethod
    def _stored_volatile_refs(cls, provenance: Iterable[dict[str, Any]]) -> set[str]:
        """Recover the legacy OpenRouter volatile-as-of rule from stored provenance."""

        refs: set[str] = set()
        for item in provenance:
            source_id = item.get("source_id")
            provenance_ref = item.get("provenance_ref")
            if not isinstance(provenance_ref, str):
                continue
            if source_id == MODELS_SOURCE_ID or (source_id == BENCHMARKS_SOURCE_ID and item.get("as_of") is None):
                refs.add(provenance_ref)
        return refs

    @staticmethod
    def _identity_key(collection: str, item: dict[str, Any]) -> tuple[Any, ...]:
        if collection == "unresolved_identities":
            return (item.get("appeared_in"), item.get("surface"), item.get("seen_as"))
        field = {
            "model_records": "model_key",
            "observations": "obs_id",
            "pending_evidence": "pending_id",
            "provenance": "provenance_ref",
        }[collection]
        return (item.get(field),)

    def _validate_stored_directory(self, directory: Path, expected_digest: str) -> str:
        """Reconstruct trust from the authoritative bytes in one legacy snapshot."""

        try:
            manifest = self._read_json_object(directory / "manifest.json", "stored manifest")
            if set(manifest) != self._MANIFEST_FIELDS:
                raise ValueError("stored manifest has an unexpected shape")
            if manifest["p2_artifact"] is not True or manifest["schema_version"] != SCHEMA_VERSION:
                raise ValueError("stored manifest marker or schema_version is invalid")
            if not self._valid_digest(manifest["content_digest"]):
                raise ValueError("stored manifest content_digest is invalid")
            if manifest["content_digest"] != expected_digest:
                raise ValueError("stored manifest content_digest does not match expected digest")

            counts = manifest["counts"]
            if not isinstance(counts, dict) or set(counts) != {item[1] for item in self._COLLECTIONS}:
                raise ValueError("stored manifest counts are invalid")
            if any(isinstance(value, bool) or not isinstance(value, int) or value < 0 for value in counts.values()):
                raise ValueError("stored manifest counts must be non-negative integers")

            source_status = manifest["source_status"]
            if not isinstance(source_status, dict) or any(
                not isinstance(source_id, str) or not source_id or not isinstance(status, str) or not status
                for source_id, status in source_status.items()
            ):
                raise ValueError("stored source_status is invalid")
            sources = manifest["sources"]
            if not isinstance(sources, list):
                raise ValueError("stored sources must be an array")
            source_metadata: dict[str, dict[str, Any]] = {}
            for source in sources:
                if not isinstance(source, dict):
                    raise ValueError("stored source row must be an object")
                source_id = source.get("source_id")
                status = source.get("status")
                if not isinstance(source_id, str) or not source_id or not isinstance(status, str) or not status:
                    raise ValueError("stored source row identity/status is invalid")
                if source_id in source_metadata:
                    raise ValueError(f"duplicate stored source row: {source_id}")
                if source_id in source_status and source_status[source_id] != status:
                    raise ValueError(f"stored source status mismatch: {source_id}")
                source_metadata[source_id] = {
                    key: value for key, value in source.items() if key not in {"source_id", "status"}
                }

            allowed_entries = {"manifest.json", *(item[0] for item in self._COLLECTIONS)}
            for entry in directory.iterdir():
                if entry.name not in allowed_entries or entry.is_symlink():
                    raise ValueError(f"unexpected stored artifact entry: {entry.name}")
                if entry.name != "manifest.json" and not entry.is_dir():
                    raise ValueError(f"stored collection is not a directory: {entry.name}")

            collections: dict[str, list[dict[str, Any]]] = {}
            for collection, count_name, _ in self._COLLECTIONS:
                collection_dir = directory / collection
                if not collection_dir.exists():
                    if counts[count_name] != 0:
                        raise ValueError(f"non-empty stored collection is missing: {collection}")
                    collections[collection] = []
                    continue
                if collection_dir.is_symlink() or not collection_dir.is_dir():
                    raise ValueError(f"stored collection is invalid: {collection}")
                values: list[dict[str, Any]] = []
                for path in sorted(collection_dir.iterdir()):
                    if path.is_symlink() or not path.is_file() or path.suffix != ".json":
                        raise ValueError(f"unexpected stored collection entry: {path.name}")
                    values.append(self._read_json_object(path, f"stored {collection} object"))
                if len(values) != counts[count_name]:
                    raise ValueError(f"stored {collection} count does not match manifest")
                seen: set[tuple[Any, ...]] = set()
                for value in values:
                    identity = self._identity_key(collection, value)
                    if identity in seen:
                        raise ValueError(f"duplicate stored {collection} identity: {identity}")
                    seen.add(identity)
                collections[collection] = values

            stored = IngestionArtifact(
                model_records=collections["model_records"],
                observations=collections["observations"],
                unresolved_identities=collections["unresolved_identities"],
                pending_evidence=collections["pending_evidence"],
                provenance=collections["provenance"],
                source_status=dict(source_status),
                source_metadata=source_metadata,
                volatile_as_of_refs=self._stored_volatile_refs(collections["provenance"]),
            )
            pending = canonicalize_pending_evidence(stored.pending_evidence)
            if pending.collisions or len(pending.records) != len(stored.pending_evidence):
                raise ValueError("stored PendingEvidence is not canonically unique")
            stored = replace(stored, pending_evidence=list(pending.records))
            findings = self._validate_stored_artifact(stored)
            if findings:
                raise ValueError("stored canonical validation failed: " + " | ".join(findings))
            if stored.counts() != counts:
                raise ValueError("recomputed stored counts do not match manifest")
            recomputed_digest = stored.content_digest()
            if recomputed_digest != manifest["content_digest"] or recomputed_digest != expected_digest:
                raise ValueError("recomputed stored digest does not match manifest/pointer")
            if directory.name != recomputed_digest.removeprefix(self._DIGEST_PREFIX):
                raise ValueError("stored directory identity does not match recomputed digest")
            return recomputed_digest
        except (OSError, UnicodeError, ValueError, KeyError, TypeError) as exc:
            raise self._promotion_error(f"stored current artifact is invalid: {exc}") from exc

    def _current(self) -> tuple[str | None, Path | None]:
        try:
            pointer_mode = os.lstat(self.pointer).st_mode
        except FileNotFoundError:
            return None, None
        except OSError as exc:
            raise self._promotion_error(
                "current pointer cannot be inspected; refusing to overwrite working state"
            ) from exc
        if not stat.S_ISREG(pointer_mode):
            raise self._promotion_error("current pointer must be a regular file")
        try:
            pointer = self._read_json_object(self.pointer, "current pointer")
            if set(pointer) != self._POINTER_FIELDS:
                raise ValueError("current pointer has an unexpected shape")
            if pointer["schema_version"] != SCHEMA_VERSION or not self._valid_digest(pointer["content_digest"]):
                raise ValueError("current pointer schema_version or content_digest is invalid")
            digest = pointer["content_digest"]
            directory = self._contained_snapshot_directory(pointer["directory"], digest)
            validated_digest = self._validate_stored_directory(directory, digest)
            return validated_digest, directory
        except (OSError, UnicodeError, ValueError, KeyError, TypeError) as exc:
            raise self._promotion_error(
                "current pointer or stored artifact is invalid; refusing to overwrite working state"
            ) from exc

    def promote(self, artifact: IngestionArtifact) -> PromotionResult:
        finite_findings = finite_numeric_findings(artifact.semantic_value())
        if finite_findings:
            raise PromotionError(
                "canonical validation failed: " + " | ".join(f.format() for f in finite_findings)
            )
        pending_canonicalization = canonicalize_pending_evidence(artifact.pending_evidence)
        if pending_canonicalization.collisions:
            raise PromotionError(
                "pending evidence identity collision: "
                + ", ".join(pending_canonicalization.collisions)
            )
        artifact = replace(
            artifact,
            pending_evidence=list(pending_canonicalization.records),
        )
        findings = validate_artifact(artifact, self.validator)
        if findings:
            raise PromotionError("canonical validation failed: " + " | ".join(findings))
        digest = artifact.content_digest()
        previous_digest, _ = self._current()
        if previous_digest == digest:
            return PromotionResult("NO_CHANGE", digest, previous_digest, self.snapshots / digest.removeprefix("sha256:"))
        self.snapshots.mkdir(parents=True, exist_ok=True)
        directory = self.snapshots / digest.removeprefix("sha256:")
        if directory.exists() or directory.is_symlink():
            self._contained_snapshot_directory(directory.name, digest)
            self._validate_stored_directory(directory, digest)
        else:
            temporary = Path(tempfile.mkdtemp(prefix=".p2-stage-", dir=self.snapshots))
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
        pointer_payload = {
            "schema_version": SCHEMA_VERSION,
            "content_digest": digest,
            "directory": directory.name,
        }
        pointer_tmp = self.root / ".CURRENT.json.tmp"
        pointer_tmp.write_text(_stable_json(pointer_payload) + "\n", encoding="utf-8")
        os.replace(pointer_tmp, self.pointer)
        return PromotionResult("PROMOTED", digest, previous_digest, directory)

    @staticmethod
    def _write_json_once(path: Path, value: Any) -> None:
        """Write a keyed object without silently replacing a different object."""

        if path.exists():
            try:
                existing = strict_json_loads(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
                raise PromotionError(f"cannot inspect existing storage object: {path}") from exc
            if _stable_json(existing) == _stable_json(value):
                return
            raise PromotionError(f"identity collision at storage path: {path}")
        path.write_text(_stable_json(value) + "\n", encoding="utf-8")

    @staticmethod
    def _write_artifact(directory: Path, artifact: IngestionArtifact, digest: str) -> None:
        value = artifact.sorted_copy()
        manifest = {
            "p2_artifact": True,
            "schema_version": SCHEMA_VERSION,
            "content_digest": digest,
            "counts": value.counts(),
            "source_status": value.source_status,
            "sources": [
                {
                    "source_id": source_id,
                    **metadata,
                    "status": value.source_status.get(source_id, "ok"),
                }
                for source_id, metadata in sorted(value.source_metadata.items())
            ],
        }
        (directory / "model_records").mkdir()
        (directory / "observations").mkdir()
        (directory / "pending_evidence").mkdir()
        (directory / "unresolved_identities").mkdir()
        (directory / "provenance").mkdir()
        AtomicPromoter._write_json_once(directory / "manifest.json", manifest)
        for item in value.model_records:
            name = _safe_name(item["model_key"]) + ".json"
            AtomicPromoter._write_json_once(directory / "model_records" / name, item)
        for item in value.observations:
            AtomicPromoter._write_json_once(directory / "observations" / f"{item['obs_id']}.json", item)
        for item in value.pending_evidence:
            AtomicPromoter._write_json_once(directory / "pending_evidence" / f"{item['pending_id']}.json", item)
        for index, item in enumerate(value.unresolved_identities, start=1):
            name = f"{index:04d}_{_safe_name(item['seen_as'])}.json"
            AtomicPromoter._write_json_once(directory / "unresolved_identities" / name, item)
        for item in value.provenance:
            AtomicPromoter._write_json_once(directory / "provenance" / f"{item['provenance_ref']}.json", item)


def _safe_name(value: str) -> str:
    return "".join(char if char.isalnum() or char in "._-" else "_" for char in value)


class OpenRouterSourceClient:
    """Fetch both authorized endpoints, normalize all-or-nothing, then promote."""

    def __init__(
        self,
        identity_index: IdentityIndex,
        working_root: Path,
        *,
        timeout_seconds: float = 15.0,
        max_retries: int = 2,
        api_key_env: str = "OPENROUTER_API_KEY",
        sleep_fn: Callable[[float], None] = time.sleep,
    ):
        self.identity_index = identity_index
        self.working_root = working_root
        self.timeout_seconds = timeout_seconds
        self.max_retries = max(0, max_retries)
        self.api_key_env = api_key_env
        self.sleep_fn = sleep_fn

    def fetch(self, endpoint: str) -> SourceEnvelope:
        headers = {"Accept": "application/json", "User-Agent": "agent-model-intelligence-p2/0.1"}
        token = os.environ.get(self.api_key_env)
        if token:
            headers["Authorization"] = f"Bearer {token}"
        last_error = "unknown fetch failure"
        for attempt in range(self.max_retries + 1):
            request = urllib.request.Request(endpoint, headers=headers, method="GET")
            try:
                with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                    status = getattr(response, "status", 200)
                    body = response.read().decode("utf-8")
                if status < 200 or status >= 300:
                    raise FetchError(f"HTTP {status} from authorized source")
                fetched_at = _now_utc()
                return SourceEnvelope(
                    source_id=MODELS_SOURCE_ID if endpoint == MODELS_ENDPOINT else BENCHMARKS_SOURCE_ID,
                    endpoint=endpoint,
                    payload=_parse_json_body(body, endpoint),
                    fetched_at=fetched_at,
                    raw_body=body,
                )
            except urllib.error.HTTPError as exc:
                last_error = f"HTTP {exc.code} from authorized source"
                retryable = exc.code == 429 or 500 <= exc.code <= 599
            except FetchError as exc:
                last_error = str(exc)
                retryable = False
            except (urllib.error.URLError, TimeoutError) as exc:
                last_error = str(exc)
                retryable = True
            except UnicodeDecodeError as exc:
                raise FetchError("source response was not UTF-8") from exc
            if attempt >= self.max_retries or not retryable:
                break
            self.sleep_fn(min(2.0, 0.25 * (2**attempt)))
        raise FetchError(last_error)

    def run(self, *, include_benchmarks: bool = True) -> IngestionRun:
        raw_dir = self.working_root / "raw"
        raw_dir.mkdir(parents=True, exist_ok=True)
        try:
            model_envelope = self.fetch(MODELS_ENDPOINT)
            self._store_raw(raw_dir, model_envelope)
            benchmark_envelope = None
            if include_benchmarks:
                benchmark_envelope = self.fetch(BENCHMARKS_ENDPOINT)
                self._store_raw(raw_dir, benchmark_envelope)
            artifact = normalize_openrouter_payloads(
                models_payload=model_envelope.payload,
                benchmarks_payload=benchmark_envelope.payload if benchmark_envelope else None,
                identity_index=self.identity_index,
                fetched_at=model_envelope.fetched_at,
                benchmarks_fetched_at=benchmark_envelope.fetched_at if benchmark_envelope else None,
            )
            promotion = AtomicPromoter(self.working_root / "state").promote(artifact)
            return IngestionRun("OK", promotion, artifact)
        except SourceSchemaError as exc:
            promotion = PromotionResult("FAILED", None, _read_previous_digest(self.working_root / "state"), error=str(exc))
            return IngestionRun("FAILED", promotion, error_code="SOURCE_SCHEMA", error=str(exc))
        except FetchError as exc:
            promotion = PromotionResult("FAILED", None, _read_previous_digest(self.working_root / "state"), error=str(exc))
            return IngestionRun("FAILED", promotion, error_code="FETCH", error=str(exc))
        except (PromotionError, OSError) as exc:
            promotion = PromotionResult("FAILED", None, _read_previous_digest(self.working_root / "state"), error=str(exc))
            return IngestionRun("FAILED", promotion, error_code="PROMOTION", error=str(exc))

    @staticmethod
    def _store_raw(raw_dir: Path, envelope: SourceEnvelope) -> None:
        safe_source = _safe_name(envelope.source_id)
        safe_time = _safe_name(envelope.fetched_at)
        (raw_dir / f"{safe_source}-{safe_time}.json").write_text(envelope.raw_body or _stable_json(envelope.payload) + "\n", encoding="utf-8")


def _parse_json_body(body: str, endpoint: str) -> Mapping[str, Any]:
    try:
        value = strict_json_loads(body)
    except (json.JSONDecodeError, ValueError) as exc:
        raise FetchError(f"source returned malformed JSON: {endpoint}") from exc
    if not isinstance(value, dict):
        raise FetchError(f"source returned a non-object JSON envelope: {endpoint}")
    return value


def _read_previous_digest(state_root: Path) -> str | None:
    pointer = state_root / "CURRENT.json"
    try:
        value = strict_json_loads(pointer.read_text(encoding="utf-8"))
        digest = value.get("content_digest")
        return digest if isinstance(digest, str) else None
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError):
        return None
