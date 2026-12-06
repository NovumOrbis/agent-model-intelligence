"""Public Reference V3 projection: seed scope (unchanged rights) + authoritative dynamic scope.

A model is public iff its canonical identity is valid, its authoritative
provenance is valid and every public rights requirement holds. Aider evidence is
not required: models may be public with zero observations. Seed rights use the
frozen V2/V1 grant machinery unchanged. Dynamic (auto-onboarded) rights come only
from ratified source policies plus re-verified immutable upstream evidence;
dynamic identities that fail rights are withheld and counted without keys.
All counts are computed from the validated runtime state; none are pinned.
"""
from __future__ import annotations

import copy
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping

from src.auto_onboard.rights import RightsDenied, RightsResult, authorize_dynamic_provenance
from src.contract_validation import LocalSchemaValidator, strict_json_loads
from src.ingest.aider_polyglot import SOURCE_ID as AIDER_SOURCE_ID
from src.ingest.openrouter import IngestionArtifact
from src.public_data_policy import (
    SURFACE_BENCHMARK_OBSERVATION,
    SURFACE_BENCHMARK_PENDING,
    SURFACE_SOURCE_METADATA,
    PublicDataPolicyError,
    _iter_refs,
    _model_ref_contexts,
    authorize_public_provenance,
    authorize_public_rights,
    project_public_aliases,
)
from src.public_rights_projection import required_projection_surface_classes, select_projection_model_records

from src.reference_export_v3 import (  # noqa: E402  (contract constants live with the consumer validator)
    DYNAMIC_MODEL_VERSION,
    V3_DYNAMIC_POLICY,
    V3_POLICY_ID,
    V3_REASON_CODE,
    V3_REFERENCE_VERSION,
)
_POLICY_KEYS = frozenset({
    "schema_version", "policy_id", "reference_version", "mode", "unknown_or_unlisted_provenance",
    "exclusion_granularity", "observation_exclusion_policy", "dynamic_identity_policy", "runtime_counts", "seed_scope",
})
_SEED_SCOPE_KEYS = frozenset({
    "model_registry_root", "canonical_provenance_root", "projection_manifest", "ratification_dossier", "excluded_models",
})


class PublicReferenceV3Error(ValueError):
    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}{': ' + detail if detail else ''}")
        self.code = code


def load_v3_policy(path: Path) -> dict[str, Any]:
    if not path.is_absolute() or path.is_symlink() or not path.is_file():
        raise PublicReferenceV3Error("V3_POLICY_PATH_INVALID")
    try:
        policy = strict_json_loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        raise PublicReferenceV3Error("V3_POLICY_MALFORMED") from None
    if not isinstance(policy, dict) or set(policy) != _POLICY_KEYS or set(policy["seed_scope"]) != _SEED_SCOPE_KEYS:
        raise PublicReferenceV3Error("V3_POLICY_KEYS_INVALID")
    expected = {
        "schema_version": "1.0.0", "policy_id": V3_POLICY_ID, "reference_version": V3_REFERENCE_VERSION,
        "mode": "FAIL_CLOSED", "unknown_or_unlisted_provenance": "DENY", "exclusion_granularity": "MODEL",
        "observation_exclusion_policy": "DROP_WITH_EXCLUDED_MODEL_AND_COUNT",
        "dynamic_identity_policy": V3_DYNAMIC_POLICY, "runtime_counts": "COMPUTED_FROM_VALIDATED_STATE",
    }
    for key, value in expected.items():
        if policy[key] != value:
            raise PublicReferenceV3Error("V3_POLICY_MISMATCH", key)
    return policy


@dataclass(frozen=True)
class SeedPlan:
    closure_keys: frozenset[str]
    included_keys: frozenset[str]
    excluded_keys: frozenset[str]
    blocked_refs: frozenset[str]
    grants: Mapping[str, Mapping[str, Any]]
    active_grant_refs: frozenset[str]
    excluded_ratified_refs: frozenset[str]
    exclusions: tuple[dict[str, Any], ...]
    records: Mapping[str, Mapping[str, Any]]
    provenance: Mapping[str, Mapping[str, Any]]


def build_seed_plan(
    *,
    model_records: Iterable[Mapping[str, Any]],
    canonical_provenance: Iterable[Mapping[str, Any]],
    grants: Mapping[str, Mapping[str, Any]],
    blocked_refs: Iterable[str],
    policy: Mapping[str, Any],
) -> SeedPlan:
    records = tuple(model_records)
    provenance = tuple(canonical_provenance)
    closure = select_projection_model_records(records)
    required = required_projection_surface_classes(records, provenance)
    blocked = frozenset(blocked_refs)
    grant_refs = frozenset(grants)
    if blocked & grant_refs:
        raise PublicReferenceV3Error("V3_SEED_BLOCKED_AND_GRANTED")
    if blocked | grant_refs != frozenset(required):
        raise PublicReferenceV3Error("V3_SEED_RIGHTS_PARTITION_MISMATCH")

    contexts: dict[str, dict[str, set[str]]] = {}
    for model in closure:
        dynamic: dict[str, set[str]] = defaultdict(set)
        _model_ref_contexts(model, dynamic)
        contexts[model["model_key"]] = {ref: set(values) for ref, values in dynamic.items()}
    owners: dict[str, set[str]] = {}
    for key, model_contexts in contexts.items():
        for ref in model_contexts:
            owners.setdefault(ref, set()).add(key)
    excluded = frozenset(owner for ref in blocked for owner in owners.get(ref, set()))

    declared = policy["seed_scope"]["excluded_models"]
    declared_keys = [entry["model_key"] for entry in declared]
    if declared_keys != sorted(declared_keys) or set(declared_keys) != set(excluded):
        raise PublicReferenceV3Error("V3_SEED_EXCLUSION_MISMATCH")
    exclusions = []
    for entry in declared:
        refs = entry["blocked_provenance_refs"]
        if entry["reason_code"] != V3_REASON_CODE or sorted(refs) != refs or not set(refs) <= blocked:
            raise PublicReferenceV3Error("V3_SEED_EXCLUSION_INVALID", entry["model_key"])
        model_refs = set(contexts[entry["model_key"]])
        if set(refs) != model_refs & blocked:
            raise PublicReferenceV3Error("V3_SEED_EXCLUSION_REFS_MISMATCH", entry["model_key"])
        exclusions.append({
            "model_key": entry["model_key"],
            "reason_code": V3_REASON_CODE,
            "blocked_provenance_count": len(refs),
            "ratified_but_excluded_provenance_count": len(model_refs & grant_refs),
            "blocked_surface_classes": sorted({surface for ref in refs for surface in required[ref]}),
        })

    included = frozenset(contexts) - excluded
    active: set[str] = set()
    excluded_ratified: set[str] = set()
    for key, model_contexts in contexts.items():
        refs = set(model_contexts)
        if key in excluded:
            excluded_ratified |= refs & grant_refs
            continue
        missing = refs - grant_refs
        if missing or not refs:
            raise PublicReferenceV3Error("V3_SEED_INCLUDED_NOT_FULLY_GRANTED", key)
        for ref, surfaces in model_contexts.items():
            if set(grants[ref].get("surface_classes", [])) != surfaces:
                raise PublicReferenceV3Error("V3_SEED_GRANT_SURFACE_MISMATCH", key)
        active |= refs
    return SeedPlan(
        closure_keys=frozenset(contexts),
        included_keys=included,
        excluded_keys=excluded,
        blocked_refs=blocked,
        grants=grants,
        active_grant_refs=frozenset(active),
        excluded_ratified_refs=frozenset(excluded_ratified),
        exclusions=tuple(exclusions),
        records={record["model_key"]: record for record in records},
        provenance={item["provenance_ref"]: item for item in provenance},
    )


def _dynamic_public_aliases(record: Mapping[str, Any], allowed_sources: frozenset[str]) -> list[dict[str, Any]]:
    aliases = []
    for alias in record["aliases"]:
        if alias["source"] not in allowed_sources:
            raise PublicReferenceV3Error("V3_DYNAMIC_ALIAS_SOURCE_NOT_ALLOWED")
        if alias["mapping_basis"] != "exact_id":
            raise PublicReferenceV3Error("V3_DYNAMIC_ALIAS_NOT_EXACT")
        aliases.append(copy.deepcopy(dict(alias)))
    return aliases


def project_v3(
    *,
    seed: SeedPlan,
    aider: IngestionArtifact,
    dynamic_records: Iterable[Mapping[str, Any]],
    dynamic_provenance: Iterable[Mapping[str, Any]],
    policies: Mapping[str, Mapping[str, Any]],
    rights: RightsResult,
    withheld_dynamic_identity_count: int,
    source_status: Mapping[str, str],
) -> tuple[IngestionArtifact, dict[str, Any]]:
    dynamic_records = [copy.deepcopy(dict(record)) for record in dynamic_records]
    dynamic_by_ref = {item["provenance_ref"]: dict(item) for item in dynamic_provenance}
    eligible_keys = set(rights.eligible_by_key())
    allowed_alias_sources = frozenset({*policies, AIDER_SOURCE_ID})

    models: list[dict[str, Any]] = []
    for key in sorted(seed.included_keys):
        record = copy.deepcopy(dict(seed.records[key]))
        record["aliases"] = project_public_aliases(record.get("aliases", []), model_key=key)
        models.append(record)
    seed_keys = {model["model_key"] for model in models}
    for record in dynamic_records:
        key = record["model_key"]
        if record.get("schema_version") != DYNAMIC_MODEL_VERSION or record.get("record_state") != "DISCOVERED":
            raise PublicReferenceV3Error("V3_DYNAMIC_RECORD_INVALID", key)
        if key in seed.records or key in seed_keys:
            raise PublicReferenceV3Error("V3_DYNAMIC_KEY_SHADOWS_SEED", key)
        if key not in eligible_keys:
            raise PublicReferenceV3Error("V3_DYNAMIC_RECORD_NOT_ELIGIBLE", key)
        record["aliases"] = _dynamic_public_aliases(record, allowed_alias_sources)
        models.append(record)
    models.sort(key=lambda item: item["model_key"])
    included_keys = {model["model_key"] for model in models}
    if len(included_keys) != len(models):
        raise PublicReferenceV3Error("V3_DUPLICATE_MODEL")

    candidate = aider.sorted_copy()
    projection_observation_count = len(candidate.observations)
    observations = [item for item in candidate.observations if item["subject"]["model_key"] in included_keys]
    excluded_observation_count = projection_observation_count - len(observations)

    contexts: dict[str, set[str]] = {}
    model_ref_sources: dict[str, str] = {}
    for model in models:
        dynamic: dict[str, set[str]] = defaultdict(set)
        _model_ref_contexts(model, dynamic)
        for ref, surfaces in dynamic.items():
            contexts.setdefault(ref, set()).update(surfaces)
            model_ref_sources[ref] = "dynamic" if model.get("schema_version") == DYNAMIC_MODEL_VERSION else "seed"
    for observation in observations:
        for ref in _iter_refs(observation):
            contexts.setdefault(ref, set()).add(SURFACE_BENCHMARK_OBSERVATION)
    for pending in candidate.pending_evidence:
        for ref in _iter_refs(pending):
            contexts.setdefault(ref, set()).add(SURFACE_BENCHMARK_PENDING)

    aider_provenance = {item["provenance_ref"]: item for item in candidate.provenance}
    provenance: dict[str, dict[str, Any]] = {}
    dynamic_ref_count = 0
    for ref, surfaces in sorted(contexts.items()):
        origin = model_ref_sources.get(ref)
        if origin == "dynamic":
            item = dynamic_by_ref.get(ref)
            if item is None:
                raise PublicReferenceV3Error("V3_DYNAMIC_PROVENANCE_MISSING")
            for surface in sorted(surfaces):
                try:
                    authorize_dynamic_provenance(item, surface, policies=policies, rights=rights)
                except RightsDenied as exc:
                    raise PublicReferenceV3Error("V3_DYNAMIC_RIGHTS_DENIED", exc.code) from None
            dynamic_ref_count += 1
        else:
            item = seed.provenance.get(ref) if origin == "seed" else aider_provenance.get(ref)
            if item is None:
                raise PublicReferenceV3Error("V3_PROVENANCE_MISSING")
            for surface in sorted(surfaces):
                try:
                    authorize_public_provenance(item, surface, seed.grants if origin == "seed" else None)
                except PublicDataPolicyError as exc:
                    raise PublicReferenceV3Error("V3_PUBLIC_RIGHTS_DENIED", str(exc).split(":")[0]) from None
        provenance[ref] = dict(item)

    metadata = candidate.source_metadata.get(AIDER_SOURCE_ID, {})
    try:
        authorize_public_rights(AIDER_SOURCE_ID, SURFACE_SOURCE_METADATA, metadata.get("rights_ref"))
    except PublicDataPolicyError:
        raise PublicReferenceV3Error("V3_AIDER_SOURCE_METADATA_DENIED") from None
    if set(candidate.source_metadata) != {AIDER_SOURCE_ID}:
        raise PublicReferenceV3Error("V3_UNEXPECTED_SOURCE_METADATA")

    status = {AIDER_SOURCE_ID: candidate.source_status.get(AIDER_SOURCE_ID, "failed")}
    status.update({source_id: value for source_id, value in source_status.items()})
    projected = IngestionArtifact(
        model_records=models,
        observations=observations,
        unresolved_identities=candidate.unresolved_identities,
        pending_evidence=candidate.pending_evidence,
        provenance=sorted(provenance.values(), key=lambda item: item["provenance_ref"]),
        source_status=dict(sorted(status.items())),
        source_metadata={AIDER_SOURCE_ID: dict(metadata)},
        volatile_as_of_refs=set(candidate.volatile_as_of_refs) & set(provenance),
    ).sorted_copy()

    validator = LocalSchemaValidator()
    for model in projected.model_records:
        schema = "model_record_v1_3.schema.json" if model.get("schema_version") == DYNAMIC_MODEL_VERSION else "model_record.schema.json"
        if validator.validate(model, schema):
            raise PublicReferenceV3Error("V3_MODEL_SCHEMA_INVALID", model["model_key"])
    for observation in projected.observations:
        if validator.validate(observation, "observation.schema.json"):
            raise PublicReferenceV3Error("V3_OBSERVATION_SCHEMA_INVALID")
    for item in projected.provenance:
        if validator.validate(item, "provenance.schema.json"):
            raise PublicReferenceV3Error("V3_PROVENANCE_SCHEMA_INVALID")

    dynamic_count = sum(1 for model in projected.model_records if model.get("schema_version") == DYNAMIC_MODEL_VERSION)
    rights_summary = {
        "policy_id": V3_POLICY_ID,
        "unknown_or_unlisted_provenance": "DENY",
        "exclusion_granularity": "MODEL",
        "observation_exclusion_policy": "DROP_WITH_EXCLUDED_MODEL_AND_COUNT",
        "dynamic_identity_policy": V3_DYNAMIC_POLICY,
        "projection_model_count": len(projected.model_records) + len(seed.excluded_keys),
        "included_model_count": len(projected.model_records),
        "seed_included_model_count": len(projected.model_records) - dynamic_count,
        "dynamic_included_model_count": dynamic_count,
        "excluded_model_count": len(seed.excluded_keys),
        "withheld_dynamic_identity_count": withheld_dynamic_identity_count,
        "projection_observation_count": projection_observation_count,
        "included_observation_count": len(projected.observations),
        "excluded_observation_count": excluded_observation_count,
        "projection_provenance_count": len(seed.grants) + len(seed.blocked_refs),
        "ratified_grant_count": len(seed.grants),
        "active_grant_count": len(seed.active_grant_refs),
        "blocked_provenance_count": len(seed.blocked_refs),
        "excluded_ratified_provenance_count": len(seed.excluded_ratified_refs),
        "source_policy_provenance_count": dynamic_ref_count,
        "exclusions": [dict(item) for item in seed.exclusions],
    }
    return projected, rights_summary
