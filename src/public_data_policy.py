"""Fail-closed rights policy for AMI's redistributable public reference surface.

Public publication is authorized by an exact (source, surface-class, rights-ref)
rule or by an exact, separately reviewed projection grant bound to one canonical
provenance ref. Source recognition alone never grants redistribution. Private
connectors remain usable elsewhere; unknown, restricted, and unresolved-rights
material fails closed.
"""
from __future__ import annotations

import copy
from collections import defaultdict
from typing import Any, Iterable, Mapping

from src.ingest.aider_polyglot import RIGHTS_REF as AIDER_RIGHTS_REF
from src.ingest.openrouter import IngestionArtifact, validate_artifact

AIDER_SOURCE_ID = "aider-polyglot"
PUBLIC_FACT_SOURCE_IDS = frozenset({AIDER_SOURCE_ID})
PUBLIC_ALIAS_SOURCE_IDS = frozenset({AIDER_SOURCE_ID})
PRIVATE_ALIAS_SOURCE_IDS = frozenset({
    "legacy-2026-08-08-cn-expansion-v1.2",
    "openai-deprecations",
})
RESTRICTED_SOURCE_IDS = frozenset({
    "artificial-analysis-language",
    "swe-bench-leaderboard",
    "openrouter-models",
    "openrouter-benchmarks",
})
KNOWN_CANONICAL_SOURCE_IDS = frozenset({
    "alibaba-model-studio",
    "anthropic-model-catalog",
    "deepseek-api-docs",
    "google-gemini-model-catalog",
    "google-gemini-release-notes",
    "meta-llama-models",
    "mistral-models",
    "openai-api-reference",
    "openai-deprecations",
    "openai-help",
    "openai-model-catalog",
    "openhands-model-card",
    "qwen-official-repositories",
})
KNOWN_SOURCE_IDS = frozenset(
    set(PUBLIC_FACT_SOURCE_IDS) | set(KNOWN_CANONICAL_SOURCE_IDS) | set(RESTRICTED_SOURCE_IDS)
)
UNRESOLVED_RIGHTS_REFS = frozenset({"L0", "L1", "L1b"})
PUBLIC_OUTPUT_FILENAMES = frozenset({"models-reference.json"})

SURFACE_SOURCE_METADATA = "source-metadata"
SURFACE_BENCHMARK_OBSERVATION = "benchmark-observation"
SURFACE_BENCHMARK_PENDING = "benchmark-pending-evidence"
SURFACE_MODEL_METADATA = "model-metadata"
SURFACE_MODEL_SURFACE = "model-surface-metadata"
SURFACE_MODEL_PRICING = "model-pricing-metadata"
SURFACE_MODEL_LIFECYCLE = "model-lifecycle-metadata"
SURFACE_MODEL_DECLARED = "model-declared-metadata"
PUBLIC_SURFACE_CLASSES = frozenset({
    SURFACE_SOURCE_METADATA,
    SURFACE_BENCHMARK_OBSERVATION,
    SURFACE_BENCHMARK_PENDING,
    SURFACE_MODEL_METADATA,
    SURFACE_MODEL_SURFACE,
    SURFACE_MODEL_PRICING,
    SURFACE_MODEL_LIFECYCLE,
    SURFACE_MODEL_DECLARED,
})

PUBLIC_PERMISSIVE = "PUBLIC_PERMISSIVE"

# Production policy is intentionally conservative. These are the only exact
# source/surface/rights combinations currently ratified without a projection
# grant for the universal public/commercial-compatible profile.
PUBLIC_RIGHTS_RULES = {
    (AIDER_SOURCE_ID, SURFACE_SOURCE_METADATA, AIDER_RIGHTS_REF): PUBLIC_PERMISSIVE,
    (AIDER_SOURCE_ID, SURFACE_BENCHMARK_OBSERVATION, AIDER_RIGHTS_REF): PUBLIC_PERMISSIVE,
    (AIDER_SOURCE_ID, SURFACE_BENCHMARK_PENDING, AIDER_RIGHTS_REF): PUBLIC_PERMISSIVE,
}


class PublicDataPolicyError(ValueError):
    pass


def _source_error(source_id: object, context: str) -> PublicDataPolicyError:
    code = "PUBLIC_RESTRICTED_SOURCE" if source_id in RESTRICTED_SOURCE_IDS else "PUBLIC_UNKNOWN_SOURCE"
    return PublicDataPolicyError(f"{code}: {context}: {source_id!r}")


def _rights_error(source_id: object, surface_class: str, rights_ref: object) -> PublicDataPolicyError:
    return PublicDataPolicyError(
        "PUBLIC_RIGHTS_STATE_NOT_ALLOWED: "
        f"source={source_id!r} surface={surface_class!r} rights_ref={rights_ref!r}"
    )


def authorize_public_rights(
    source_id: object,
    surface_class: str,
    rights_ref: object,
) -> str:
    """Return the public classification only for an exact ratified rule."""

    if source_id in RESTRICTED_SOURCE_IDS:
        raise _source_error(source_id, f"rights surface {surface_class}")
    if source_id not in KNOWN_SOURCE_IDS:
        raise _source_error(source_id, f"rights surface {surface_class}")
    if surface_class not in PUBLIC_SURFACE_CLASSES:
        raise PublicDataPolicyError(f"PUBLIC_UNKNOWN_SURFACE_CLASS: {surface_class!r}")
    if not isinstance(rights_ref, str) or not rights_ref or rights_ref in UNRESOLVED_RIGHTS_REFS:
        raise _rights_error(source_id, surface_class, rights_ref)
    classification = PUBLIC_RIGHTS_RULES.get((source_id, surface_class, rights_ref))
    if classification is None:
        raise PublicDataPolicyError(
            "PUBLIC_RIGHTS_RULE_NOT_FOUND: "
            f"source={source_id!r} surface={surface_class!r} rights_ref={rights_ref!r}"
        )
    return classification


def authorize_public_provenance(
    item: Mapping[str, Any],
    surface_class: str,
    projection_grants: Mapping[str, Mapping[str, Any]] | None = None,
) -> str:
    """Authorize one provenance-backed public surface, including exact grants.

    Projection grants never rewrite the canonical provenance record. They only
    provide a second, independently reviewed publication-rights basis while
    guarding the canonical source and rights state against drift.
    """

    if surface_class not in PUBLIC_SURFACE_CLASSES:
        raise PublicDataPolicyError(f"PUBLIC_UNKNOWN_SURFACE_CLASS: {surface_class!r}")
    ref = item.get("provenance_ref")
    if not isinstance(ref, str) or not ref:
        raise PublicDataPolicyError("PUBLIC_PROVENANCE_REF_INVALID")
    source_id = item.get("source_id")
    rights_ref = item.get("rights_ref")

    grant = projection_grants.get(ref) if projection_grants is not None else None
    if grant is None:
        return authorize_public_rights(source_id, surface_class, rights_ref)

    if source_id in RESTRICTED_SOURCE_IDS:
        raise _source_error(source_id, f"projection provenance {ref}")
    if source_id not in KNOWN_CANONICAL_SOURCE_IDS:
        raise _source_error(source_id, f"projection provenance {ref}")
    if (
        grant.get("canonical_source_id") != source_id
        or grant.get("canonical_rights_ref") != rights_ref
    ):
        raise PublicDataPolicyError(
            "PUBLIC_RIGHTS_PROJECTION_CANONICAL_DRIFT: "
            f"{ref}: expected=({grant.get('canonical_source_id')},{grant.get('canonical_rights_ref')}) "
            f"actual=({source_id},{rights_ref})"
        )
    allowed_surfaces = grant.get("surface_classes")
    if not isinstance(allowed_surfaces, list) or surface_class not in allowed_surfaces:
        raise PublicDataPolicyError(
            f"PUBLIC_RIGHTS_PROJECTION_SURFACE_NOT_ALLOWED: {ref}:{surface_class}"
        )
    classification = grant.get("classification")
    if classification != PUBLIC_PERMISSIVE:
        raise PublicDataPolicyError(
            f"PUBLIC_RIGHTS_PROJECTION_CLASSIFICATION_NOT_ALLOWED: {ref}"
        )
    return classification


def validate_public_rights_inventory(provenance: Iterable[Mapping[str, Any]]) -> None:
    """Legacy strict check retained for regression evidence.

    This deliberately requires every canonical record to carry a directly
    ratified rights state. Production preflight now uses the narrower executable
    projection manifest instead of requiring the entire private canonical
    registry to be redistributable.
    """

    blocked: list[str] = []
    for item in provenance:
        source_id = item.get("source_id")
        ref = item.get("provenance_ref")
        rights_ref = item.get("rights_ref")
        if source_id in RESTRICTED_SOURCE_IDS:
            blocked.append(f"{ref}:restricted:{source_id}")
            continue
        if source_id not in KNOWN_CANONICAL_SOURCE_IDS:
            blocked.append(f"{ref}:unknown-source:{source_id}")
            continue
        if not isinstance(rights_ref, str) or not rights_ref or rights_ref in UNRESOLVED_RIGHTS_REFS:
            blocked.append(f"{ref}:unresolved-rights:{rights_ref}")
            continue
        matched = any(
            rule_source == source_id and rule_rights == rights_ref
            for rule_source, _surface, rule_rights in PUBLIC_RIGHTS_RULES
        )
        if not matched:
            blocked.append(f"{ref}:no-public-rule:{source_id}:{rights_ref}")
    if blocked:
        preview = ", ".join(sorted(blocked)[:8])
        suffix = "" if len(blocked) <= 8 else f", ... (+{len(blocked) - 8} more)"
        raise PublicDataPolicyError(
            f"PUBLIC_RIGHTS_INVENTORY_BLOCKED: count={len(blocked)}: {preview}{suffix}"
        )


def _iter_refs(value: Any):
    if isinstance(value, Mapping):
        for key, child in value.items():
            if key == "provenance_ref":
                if not isinstance(child, str) or not child:
                    raise PublicDataPolicyError("PUBLIC_PROVENANCE_REF_INVALID")
                yield child
            yield from _iter_refs(child)
    elif isinstance(value, list):
        for child in value:
            yield from _iter_refs(child)


def _record_ref(
    contexts: dict[str, set[str]],
    ref: object,
    surface_class: str,
    context: str,
) -> None:
    if not isinstance(ref, str) or not ref:
        raise PublicDataPolicyError(f"PUBLIC_PROVENANCE_REF_INVALID: {context}")
    contexts[ref].add(surface_class)


def _model_ref_contexts(model: Mapping[str, Any], contexts: dict[str, set[str]]) -> None:
    # Model identity fields have no top-level provenance_ref in the frozen
    # schema. Treat each explicit surface provenance as also supporting the
    # model-level identity metadata, so identity facts cannot bypass rights
    # authorization merely because the schema stores provenance lower down.
    for surface in model.get("surfaces", []):
        if not isinstance(surface, Mapping):
            raise PublicDataPolicyError("PUBLIC_MODEL_SURFACE_INVALID")
        ref = surface.get("provenance_ref")
        _record_ref(contexts, ref, SURFACE_MODEL_METADATA, "model metadata")
        _record_ref(contexts, ref, SURFACE_MODEL_SURFACE, "model surface")
        pricing = surface.get("pricing")
        if isinstance(pricing, Mapping):
            _record_ref(
                contexts,
                pricing.get("provenance_ref"),
                SURFACE_MODEL_PRICING,
                "model pricing",
            )
        for lifecycle in surface.get("lifecycle", []):
            if not isinstance(lifecycle, Mapping):
                raise PublicDataPolicyError("PUBLIC_MODEL_LIFECYCLE_INVALID")
            _record_ref(
                contexts,
                lifecycle.get("provenance_ref"),
                SURFACE_MODEL_LIFECYCLE,
                "model lifecycle",
            )
    declared = model.get("declared")
    if isinstance(declared, Mapping):
        for value in declared.values():
            if isinstance(value, Mapping) and "provenance_ref" in value:
                _record_ref(
                    contexts,
                    value.get("provenance_ref"),
                    SURFACE_MODEL_DECLARED,
                    "model declared metadata",
                )


def project_public_aliases(
    aliases: Iterable[Mapping[str, Any]],
    *,
    model_key: object,
) -> list[dict[str, Any]]:
    """Retain only aliases from explicitly public source surfaces."""

    projected: list[dict[str, Any]] = []
    for alias in aliases:
        source_id = alias.get("source")
        if source_id in PUBLIC_ALIAS_SOURCE_IDS:
            projected.append(copy.deepcopy(dict(alias)))
        elif source_id in PRIVATE_ALIAS_SOURCE_IDS:
            continue
        else:
            raise _source_error(source_id, f"alias for {model_key}")
    return projected


def project_public_candidate(
    candidate: IngestionArtifact,
    *,
    projection_grants: Mapping[str, Mapping[str, Any]] | None = None,
) -> IngestionArtifact:
    if not isinstance(candidate, IngestionArtifact):
        raise TypeError("candidate must be an IngestionArtifact")
    findings = validate_artifact(candidate)
    if findings:
        raise PublicDataPolicyError("PUBLIC_CANDIDATE_INVALID: " + "; ".join(findings))

    for surface_name, values in (
        ("source_status", set(candidate.source_status)),
        ("source_metadata", set(candidate.source_metadata)),
    ):
        if values != PUBLIC_FACT_SOURCE_IDS:
            unexpected = sorted(values - PUBLIC_FACT_SOURCE_IDS)
            if unexpected:
                raise _source_error(unexpected[0], surface_name)
            raise PublicDataPolicyError(f"PUBLIC_REQUIRED_SOURCE_MISSING: {surface_name}")

    metadata = candidate.source_metadata.get(AIDER_SOURCE_ID)
    rights_ref = metadata.get("rights_ref") if isinstance(metadata, Mapping) else None
    authorize_public_rights(AIDER_SOURCE_ID, SURFACE_SOURCE_METADATA, rights_ref)

    contexts: dict[str, set[str]] = defaultdict(set)
    for observation in candidate.observations:
        if observation.get("source") != AIDER_SOURCE_ID:
            raise _source_error(observation.get("source"), f"observation {observation.get('obs_id')}")
        for ref in _iter_refs(observation):
            contexts[ref].add(SURFACE_BENCHMARK_OBSERVATION)
    for pending in candidate.pending_evidence:
        benchmark = pending.get("benchmark")
        benchmark_id = benchmark.get("id") if isinstance(benchmark, Mapping) else None
        if benchmark_id != AIDER_SOURCE_ID:
            raise _source_error(benchmark_id, "pending evidence")
        for ref in _iter_refs(pending):
            contexts[ref].add(SURFACE_BENCHMARK_PENDING)
    for unresolved in candidate.unresolved_identities:
        if unresolved.get("appeared_in") != AIDER_SOURCE_ID:
            raise _source_error(unresolved.get("appeared_in"), "unresolved identity")
    for model in candidate.model_records:
        _model_ref_contexts(model, contexts)

    provenance: dict[str, Mapping[str, Any]] = {}
    for item in candidate.provenance:
        ref = item.get("provenance_ref")
        source_id = item.get("source_id")
        if not isinstance(ref, str) or not ref:
            raise PublicDataPolicyError("PUBLIC_PROVENANCE_INVALID")
        if ref in provenance:
            raise PublicDataPolicyError(f"PUBLIC_PROVENANCE_DUPLICATE: {ref}")
        if source_id in RESTRICTED_SOURCE_IDS or source_id not in KNOWN_SOURCE_IDS:
            raise _source_error(source_id, f"provenance {ref}")
        if source_id != AIDER_SOURCE_ID and item.get("acquisition") != "CURATED":
            raise PublicDataPolicyError(f"PUBLIC_ACQUISITION_NOT_ALLOWED: {source_id}")
        provenance[ref] = item

    for ref, surface_classes in sorted(contexts.items()):
        item = provenance.get(ref)
        if item is None:
            raise PublicDataPolicyError(f"PUBLIC_PROVENANCE_MISSING: {ref}")
        for surface_class in sorted(surface_classes):
            authorize_public_provenance(item, surface_class, projection_grants)

    unreferenced = sorted(set(provenance) - set(contexts))
    if unreferenced:
        raise PublicDataPolicyError(
            "PUBLIC_PROVENANCE_UNUSED: " + ", ".join(unreferenced[:8])
        )

    projected = candidate.sorted_copy()
    models = []
    for model in projected.model_records:
        value = copy.deepcopy(model)
        value["aliases"] = project_public_aliases(
            value.get("aliases", []),
            model_key=value.get("model_key"),
        )
        for surface in value.get("surfaces", []):
            if surface.get("serving_route") is not None:
                raise PublicDataPolicyError(
                    f"PUBLIC_SERVING_ROUTE_NOT_ALLOWED: {value.get('model_key')}"
                )
        models.append(value)
    projected.model_records = models
    projected = projected.sorted_copy()

    model_keys = {model.get("model_key") for model in projected.model_records}
    for observation in projected.observations:
        subject = observation.get("subject") or {}
        if subject.get("model_key") not in model_keys:
            raise PublicDataPolicyError("PUBLIC_REFERENTIAL_CLOSURE_FAILED")
    findings = validate_artifact(projected)
    if findings:
        raise PublicDataPolicyError("PUBLIC_PROJECTION_INVALID: " + "; ".join(findings))
    return projected


def validate_public_reference(reference: Mapping[str, Any]) -> None:
    status = reference.get("source_status")
    if not isinstance(status, Mapping) or set(status) != PUBLIC_FACT_SOURCE_IDS:
        raise PublicDataPolicyError("PUBLIC_REFERENCE_SOURCE_STATUS_INVALID")
    observations = reference.get("observations")
    if not isinstance(observations, list):
        raise PublicDataPolicyError("PUBLIC_REFERENCE_OBSERVATIONS_INVALID")
    for observation in observations:
        source_id = observation.get("source") if isinstance(observation, Mapping) else None
        if source_id != AIDER_SOURCE_ID:
            raise _source_error(source_id, "reference observation")
    for model in reference.get("models", []):
        for alias in model.get("aliases", []):
            if alias.get("source") not in PUBLIC_ALIAS_SOURCE_IDS:
                raise _source_error(alias.get("source"), "reference alias")
