"""Public Reference V3 export and consumer-side semantic validation."""
from __future__ import annotations

import copy
from typing import Any, Mapping

from src.contract_validation import LocalSchemaValidator
from src.ingest.openrouter import IngestionArtifact

V3_POLICY_ID = "ami-public-reference-v3-rights"
V3_REFERENCE_VERSION = "3.0.0"
V3_REASON_CODE = "PUBLIC_RIGHTS_NOT_RATIFIED"
V3_DYNAMIC_POLICY = "SOURCE_POLICY_ONLY_WITHHOLD_UNRATIFIED"
DYNAMIC_MODEL_VERSION = "1.3.0"

SOURCE_SCHEMA_VERSION = "1.3.0"
REFERENCE_SCHEMA = "models_reference_v3.schema.json"
_COUNTS = (
    "projection_model_count", "included_model_count", "seed_included_model_count", "dynamic_included_model_count",
    "excluded_model_count", "withheld_dynamic_identity_count", "projection_observation_count",
    "included_observation_count", "excluded_observation_count", "projection_provenance_count", "ratified_grant_count",
    "active_grant_count", "blocked_provenance_count", "excluded_ratified_provenance_count", "source_policy_provenance_count",
)


class ReferenceV3ExportError(ValueError):
    """A projected candidate or rights summary is not a valid V3 reference."""


def _count(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ReferenceV3ExportError(f"{label} must be a non-negative integer")
    return value


def validate_models_reference_v3_semantics(reference: Mapping[str, Any]) -> None:
    """Accounting identities and cross-field closure (no fixed historical totals)."""

    if reference.get("reference_version") != V3_REFERENCE_VERSION:
        raise ReferenceV3ExportError("V3 reference_version mismatch")
    rights = reference.get("rights")
    if not isinstance(rights, Mapping):
        raise ReferenceV3ExportError("V3 rights summary must be an object")
    for key, value in (("policy_id", V3_POLICY_ID), ("unknown_or_unlisted_provenance", "DENY"),
                       ("exclusion_granularity", "MODEL"), ("dynamic_identity_policy", V3_DYNAMIC_POLICY),
                       ("observation_exclusion_policy", "DROP_WITH_EXCLUDED_MODEL_AND_COUNT")):
        if rights.get(key) != value:
            raise ReferenceV3ExportError(f"V3 rights policy mismatch: {key}")
    numbers = {key: _count(rights.get(key), f"rights.{key}") for key in _COUNTS}
    models = reference.get("models")
    observations = reference.get("observations")
    exclusions = rights.get("exclusions")
    if not isinstance(models, list) or not isinstance(observations, list) or not isinstance(exclusions, list):
        raise ReferenceV3ExportError("V3 models, observations and exclusions must be arrays")
    keys = [model.get("model_key") for model in models]
    if keys != sorted(keys) or len(keys) != len(set(keys)) or not all(isinstance(key, str) and key for key in keys):
        raise ReferenceV3ExportError("V3 model list must be sorted and unique")
    dynamic = [model for model in models if model.get("schema_version") == DYNAMIC_MODEL_VERSION]
    for model in dynamic:
        if model.get("record_state") != "DISCOVERED":
            raise ReferenceV3ExportError("V3 auto-onboarded models must be DISCOVERED")
    excluded_keys = [item.get("model_key") for item in exclusions]
    if excluded_keys != sorted(excluded_keys) or len(excluded_keys) != len(set(excluded_keys)):
        raise ReferenceV3ExportError("V3 exclusion list must be sorted and unique")
    if set(keys) & set(excluded_keys):
        raise ReferenceV3ExportError("V3 included and excluded models overlap")
    blocked_sum = 0
    ratified_sum = 0
    for item in exclusions:
        if item.get("reason_code") != V3_REASON_CODE:
            raise ReferenceV3ExportError("V3 exclusion reason_code invalid")
        blocked_sum += _count(item.get("blocked_provenance_count"), "exclusion.blocked_provenance_count")
        ratified_sum += _count(item.get("ratified_but_excluded_provenance_count"), "exclusion.ratified_but_excluded_provenance_count")
    checks = (
        (numbers["included_model_count"] == len(models), "included_model_count"),
        (numbers["dynamic_included_model_count"] == len(dynamic), "dynamic_included_model_count"),
        (numbers["seed_included_model_count"] == len(models) - len(dynamic), "seed_included_model_count"),
        (numbers["excluded_model_count"] == len(exclusions), "excluded_model_count"),
        (numbers["projection_model_count"] == numbers["included_model_count"] + numbers["excluded_model_count"], "projection_model_count"),
        (numbers["included_observation_count"] == len(observations), "included_observation_count"),
        (numbers["projection_observation_count"] == numbers["included_observation_count"] + numbers["excluded_observation_count"], "projection_observation_count"),
        (numbers["projection_provenance_count"] == numbers["ratified_grant_count"] + numbers["blocked_provenance_count"], "projection_provenance_count"),
        (numbers["ratified_grant_count"] == numbers["active_grant_count"] + numbers["excluded_ratified_provenance_count"], "ratified_grant_count"),
        (blocked_sum == numbers["blocked_provenance_count"], "blocked_provenance_count"),
        (ratified_sum == numbers["excluded_ratified_provenance_count"], "excluded_ratified_provenance_count"),
    )
    for ok, label in checks:
        if not ok:
            raise ReferenceV3ExportError(f"V3 accounting mismatch: {label}")
    included = set(keys)
    for observation in observations:
        subject = observation.get("subject") if isinstance(observation, Mapping) else None
        if not isinstance(subject, Mapping) or subject.get("model_key") not in included:
            raise ReferenceV3ExportError("V3 observation references a non-public model")


def build_models_reference_v3(
    candidate: IngestionArtifact, fetched_at: str, generated_at: str, rights: Mapping[str, Any]
) -> dict[str, Any]:
    ordered = candidate.sorted_copy()
    reference: dict[str, Any] = {
        "reference_version": V3_REFERENCE_VERSION,
        "source_schema_version": SOURCE_SCHEMA_VERSION,
        "fetched_at": fetched_at,
        "generated_at": generated_at,
        "candidate_content_digest": candidate.content_digest(),
        "models": copy.deepcopy(ordered.model_records),
        "observations": copy.deepcopy(ordered.observations),
        "source_status": copy.deepcopy(ordered.source_status),
        "coverage": {
            "pending_evidence_count": len(ordered.pending_evidence),
            "unresolved_identity_count": len(ordered.unresolved_identities),
        },
        "rights": copy.deepcopy(dict(rights)),
    }
    findings = LocalSchemaValidator().validate(reference, REFERENCE_SCHEMA)
    if findings:
        raise ReferenceV3ExportError("V3 reference export failed schema validation: " + findings[0].format())
    validate_models_reference_v3_semantics(reference)
    return reference
