"""Fail-closed executable manifest for AMI public-rights projection grants.

The canonical registry may contain private, conditional, or unresolved evidence.
This module does not relabel that evidence. Instead, a publication grant must
name one exact canonical provenance record, guard its current source/rights
state, and name independently reviewed public evidence for the exact surface
classes being exported.

The V1 public-reference contract has no rights-omission coverage channel.
Accordingly, production uses the complete statically resolvable Aider canonical
dependency closure: every canonical provenance record backing a model with an
explicit ``aider-polyglot`` alias must be granted for exactly the surface classes
currently backed by that record. Partial projection and silent rights-based
omission are forbidden before any network acquisition.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date
from pathlib import Path
from typing import Any, Iterable, Mapping

from src.contract_validation import strict_json_loads
from src.public_data_policy import (
    AIDER_SOURCE_ID,
    KNOWN_CANONICAL_SOURCE_IDS,
    PUBLIC_PERMISSIVE,
    PUBLIC_SURFACE_CLASSES,
    RESTRICTED_SOURCE_IDS,
    UNRESOLVED_RIGHTS_REFS,
    _model_ref_contexts,
)

PROJECTION_SCHEMA_VERSION = "1.0.0"
PROJECTION_ID = "ami-public-rights-projection-v1"
PROJECTION_MODE = "FAIL_CLOSED"
UNLISTED_PROVENANCE_POLICY = "DENY"
COVERAGE_POLICY = "REQUIRE_FULL_CANONICAL_CLOSURE"
OMISSION_POLICY = "FORBID"

_TOP_LEVEL_KEYS = frozenset({
    "schema_version",
    "projection_id",
    "mode",
    "unlisted_provenance",
    "coverage_policy",
    "omission_policy",
    "grants",
})
_GRANT_KEYS = frozenset({
    "provenance_ref",
    "canonical_source_id",
    "canonical_rights_ref",
    "public_source_id",
    "public_rights_ref",
    "classification",
    "surface_classes",
    "evidence",
})
_EVIDENCE_KEYS = frozenset({"license_id", "url", "reviewed_at"})


class PublicRightsProjectionError(ValueError):
    pass


def _nonempty_string(value: object, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise PublicRightsProjectionError(f"{label} must be a non-empty string")
    return value


def _exact_keys(value: Mapping[str, Any], expected: frozenset[str], label: str) -> None:
    actual = set(value)
    missing = sorted(expected - actual)
    unknown = sorted(actual - expected)
    if missing or unknown:
        raise PublicRightsProjectionError(
            f"{label} keys invalid: missing={missing} unknown={unknown}"
        )


def _canonical_index(
    canonical_provenance: Iterable[Mapping[str, Any]],
) -> dict[str, Mapping[str, Any]]:
    canonical_by_ref: dict[str, Mapping[str, Any]] = {}
    for item in canonical_provenance:
        if not isinstance(item, Mapping):
            raise PublicRightsProjectionError("canonical provenance entry must be an object")
        ref = _nonempty_string(item.get("provenance_ref"), "canonical provenance_ref")
        if ref in canonical_by_ref:
            raise PublicRightsProjectionError(
                f"PUBLIC_RIGHTS_PROJECTION_CANONICAL_DUPLICATE: {ref}"
            )
        canonical_by_ref[ref] = item
    if not canonical_by_ref:
        raise PublicRightsProjectionError("canonical provenance inventory is empty")
    return canonical_by_ref


def load_projection_manifest(path: Path) -> dict[str, Any]:
    """Load one local manifest without following symlinks or accepting loose JSON."""

    if not path.is_absolute():
        raise PublicRightsProjectionError("projection manifest path must be absolute")
    if not path.exists() or not path.is_file() or path.is_symlink():
        raise PublicRightsProjectionError("projection manifest must be a real file")
    try:
        value = strict_json_loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise PublicRightsProjectionError("cannot load projection manifest") from exc
    if not isinstance(value, dict):
        raise PublicRightsProjectionError("projection manifest must be an object")
    return value


def validate_projection_manifest(
    manifest: Mapping[str, Any],
    canonical_provenance: Iterable[Mapping[str, Any]],
    *,
    require_nonempty: bool = True,
) -> dict[str, dict[str, Any]]:
    """Validate exact publication grants against the current canonical inventory."""

    _exact_keys(manifest, _TOP_LEVEL_KEYS, "projection manifest")
    if manifest.get("schema_version") != PROJECTION_SCHEMA_VERSION:
        raise PublicRightsProjectionError("PUBLIC_RIGHTS_PROJECTION_SCHEMA_MISMATCH")
    if manifest.get("projection_id") != PROJECTION_ID:
        raise PublicRightsProjectionError("PUBLIC_RIGHTS_PROJECTION_ID_MISMATCH")
    if manifest.get("mode") != PROJECTION_MODE:
        raise PublicRightsProjectionError("PUBLIC_RIGHTS_PROJECTION_MODE_MISMATCH")
    if manifest.get("unlisted_provenance") != UNLISTED_PROVENANCE_POLICY:
        raise PublicRightsProjectionError("PUBLIC_RIGHTS_PROJECTION_UNLISTED_MUST_DENY")
    if manifest.get("coverage_policy") != COVERAGE_POLICY:
        raise PublicRightsProjectionError("PUBLIC_RIGHTS_PROJECTION_COVERAGE_POLICY_MISMATCH")
    if manifest.get("omission_policy") != OMISSION_POLICY:
        raise PublicRightsProjectionError("PUBLIC_RIGHTS_PROJECTION_OMISSION_POLICY_MISMATCH")

    raw_grants = manifest.get("grants")
    if not isinstance(raw_grants, list):
        raise PublicRightsProjectionError("projection grants must be an array")
    if require_nonempty and not raw_grants:
        raise PublicRightsProjectionError("PUBLIC_RIGHTS_PROJECTION_EMPTY")

    canonical_by_ref = _canonical_index(canonical_provenance)

    grants: dict[str, dict[str, Any]] = {}
    for index, raw_grant in enumerate(raw_grants):
        if not isinstance(raw_grant, Mapping):
            raise PublicRightsProjectionError(f"grant[{index}] must be an object")
        _exact_keys(raw_grant, _GRANT_KEYS, f"grant[{index}]")

        ref = _nonempty_string(raw_grant.get("provenance_ref"), f"grant[{index}].provenance_ref")
        if ref in grants:
            raise PublicRightsProjectionError(f"PUBLIC_RIGHTS_PROJECTION_DUPLICATE_GRANT: {ref}")
        canonical = canonical_by_ref.get(ref)
        if canonical is None:
            raise PublicRightsProjectionError(f"PUBLIC_RIGHTS_PROJECTION_UNKNOWN_REF: {ref}")

        canonical_source = _nonempty_string(
            raw_grant.get("canonical_source_id"), f"grant[{index}].canonical_source_id"
        )
        canonical_rights = _nonempty_string(
            raw_grant.get("canonical_rights_ref"), f"grant[{index}].canonical_rights_ref"
        )
        if canonical_source in RESTRICTED_SOURCE_IDS or canonical_source not in KNOWN_CANONICAL_SOURCE_IDS:
            raise PublicRightsProjectionError(
                f"PUBLIC_RIGHTS_PROJECTION_CANONICAL_SOURCE_NOT_ALLOWED: {ref}:{canonical_source}"
            )
        if canonical.get("source_id") != canonical_source or canonical.get("rights_ref") != canonical_rights:
            raise PublicRightsProjectionError(
                "PUBLIC_RIGHTS_PROJECTION_CANONICAL_DRIFT: "
                f"{ref}: expected=({canonical_source},{canonical_rights}) "
                f"actual=({canonical.get('source_id')},{canonical.get('rights_ref')})"
            )

        public_source = _nonempty_string(
            raw_grant.get("public_source_id"), f"grant[{index}].public_source_id"
        )
        if public_source in RESTRICTED_SOURCE_IDS:
            raise PublicRightsProjectionError(
                f"PUBLIC_RIGHTS_PROJECTION_PUBLIC_SOURCE_RESTRICTED: {ref}:{public_source}"
            )
        public_rights = _nonempty_string(
            raw_grant.get("public_rights_ref"), f"grant[{index}].public_rights_ref"
        )
        if public_rights in UNRESOLVED_RIGHTS_REFS:
            raise PublicRightsProjectionError(
                f"PUBLIC_RIGHTS_PROJECTION_PUBLIC_RIGHTS_UNRESOLVED: {ref}:{public_rights}"
            )
        if raw_grant.get("classification") != PUBLIC_PERMISSIVE:
            raise PublicRightsProjectionError(
                f"PUBLIC_RIGHTS_PROJECTION_CLASSIFICATION_NOT_ALLOWED: {ref}"
            )

        surface_classes = raw_grant.get("surface_classes")
        if not isinstance(surface_classes, list) or not surface_classes:
            raise PublicRightsProjectionError(
                f"PUBLIC_RIGHTS_PROJECTION_SURFACES_EMPTY: {ref}"
            )
        normalized_surface_classes = [
            _nonempty_string(value, f"grant[{index}].surface_classes[{position}]")
            for position, value in enumerate(surface_classes)
        ]
        if len(normalized_surface_classes) != len(set(normalized_surface_classes)):
            raise PublicRightsProjectionError(
                f"PUBLIC_RIGHTS_PROJECTION_SURFACES_DUPLICATE: {ref}"
            )
        unknown_surfaces = sorted(set(normalized_surface_classes) - set(PUBLIC_SURFACE_CLASSES))
        if unknown_surfaces:
            raise PublicRightsProjectionError(
                f"PUBLIC_RIGHTS_PROJECTION_SURFACE_UNKNOWN: {ref}:{','.join(unknown_surfaces)}"
            )

        evidence = raw_grant.get("evidence")
        if not isinstance(evidence, Mapping):
            raise PublicRightsProjectionError(f"grant[{index}].evidence must be an object")
        _exact_keys(evidence, _EVIDENCE_KEYS, f"grant[{index}].evidence")
        _nonempty_string(evidence.get("license_id"), f"grant[{index}].evidence.license_id")
        evidence_url = _nonempty_string(evidence.get("url"), f"grant[{index}].evidence.url")
        if not evidence_url.startswith("https://"):
            raise PublicRightsProjectionError(
                f"PUBLIC_RIGHTS_PROJECTION_EVIDENCE_URL_INVALID: {ref}"
            )
        reviewed_at = _nonempty_string(
            evidence.get("reviewed_at"), f"grant[{index}].evidence.reviewed_at"
        )
        try:
            date.fromisoformat(reviewed_at)
        except ValueError as exc:
            raise PublicRightsProjectionError(
                f"PUBLIC_RIGHTS_PROJECTION_REVIEW_DATE_INVALID: {ref}"
            ) from exc

        grant = dict(raw_grant)
        grant["surface_classes"] = normalized_surface_classes
        grant["evidence"] = dict(evidence)
        grants[ref] = grant

    return grants


def select_projection_model_records(
    model_records: Iterable[Mapping[str, Any]],
) -> tuple[Mapping[str, Any], ...]:
    """Select the static model set reachable by the explicit Aider alias channel."""

    selected: list[Mapping[str, Any]] = []
    seen_model_keys: set[str] = set()
    for model in model_records:
        if not isinstance(model, Mapping):
            raise PublicRightsProjectionError("canonical ModelRecord must be an object")
        aliases = model.get("aliases")
        if not isinstance(aliases, list):
            raise PublicRightsProjectionError("canonical ModelRecord aliases must be an array")
        has_aider_alias = any(
            isinstance(alias, Mapping) and alias.get("source") == AIDER_SOURCE_ID
            for alias in aliases
        )
        if not has_aider_alias:
            continue
        model_key = _nonempty_string(model.get("model_key"), "canonical model_key")
        if model_key in seen_model_keys:
            raise PublicRightsProjectionError(
                f"PUBLIC_PROJECTION_COVERAGE_DUPLICATE_MODEL: {model_key}"
            )
        seen_model_keys.add(model_key)
        selected.append(model)
    if not selected:
        raise PublicRightsProjectionError("PUBLIC_PROJECTION_COVERAGE_NO_AIDER_MODELS")
    return tuple(selected)


def required_projection_surface_classes(
    model_records: Iterable[Mapping[str, Any]],
    canonical_provenance: Iterable[Mapping[str, Any]],
) -> dict[str, tuple[str, ...]]:
    """Return exact V1 surface classes for the statically resolvable Aider closure."""

    canonical_by_ref = _canonical_index(canonical_provenance)
    contexts: dict[str, set[str]] = defaultdict(set)
    for model in select_projection_model_records(model_records):
        _model_ref_contexts(model, contexts)

    canonical_refs = set(canonical_by_ref)
    context_refs = set(contexts)
    unknown_refs = sorted(context_refs - canonical_refs)
    if unknown_refs:
        preview = ", ".join(unknown_refs[:8])
        suffix = "" if len(unknown_refs) <= 8 else f", ... (+{len(unknown_refs) - 8} more)"
        raise PublicRightsProjectionError(
            f"PUBLIC_PROJECTION_COVERAGE_UNKNOWN_MODEL_REF: count={len(unknown_refs)}: {preview}{suffix}"
        )
    unused_refs = sorted(canonical_refs - context_refs)
    if unused_refs:
        preview = ", ".join(unused_refs[:8])
        suffix = "" if len(unused_refs) <= 8 else f", ... (+{len(unused_refs) - 8} more)"
        raise PublicRightsProjectionError(
            f"PUBLIC_PROJECTION_COVERAGE_CANONICAL_UNUSED: count={len(unused_refs)}: {preview}{suffix}"
        )

    return {
        ref: tuple(sorted(contexts[ref]))
        for ref in sorted(canonical_refs)
    }


def validate_projection_coverage(
    grants: Mapping[str, Mapping[str, Any]],
    model_records: Iterable[Mapping[str, Any]],
    canonical_provenance: Iterable[Mapping[str, Any]],
) -> dict[str, object]:
    """Require full Aider canonical closure and exact current surface-class coverage."""

    model_records_tuple = tuple(model_records)
    canonical_provenance_tuple = tuple(canonical_provenance)
    selected_models = select_projection_model_records(model_records_tuple)
    required = required_projection_surface_classes(
        model_records_tuple,
        canonical_provenance_tuple,
    )
    required_refs = set(required)
    grant_refs = set(grants)
    missing = sorted(required_refs - grant_refs)
    excess = sorted(grant_refs - required_refs)
    if missing or excess:
        missing_preview = ", ".join(missing[:6])
        excess_preview = ", ".join(excess[:6])
        raise PublicRightsProjectionError(
            "PUBLIC_PROJECTION_COVERAGE_INCOMPLETE: "
            f"missing={len(missing)} excess={len(excess)} "
            f"missing_preview=[{missing_preview}] excess_preview=[{excess_preview}]"
        )

    for ref in sorted(required):
        grant = grants[ref]
        actual_raw = grant.get("surface_classes")
        if not isinstance(actual_raw, list):
            raise PublicRightsProjectionError(
                f"PUBLIC_PROJECTION_COVERAGE_SURFACE_INVALID: {ref}"
            )
        expected = set(required[ref])
        actual = set(actual_raw)
        if actual != expected:
            missing_surfaces = sorted(expected - actual)
            excess_surfaces = sorted(actual - expected)
            raise PublicRightsProjectionError(
                "PUBLIC_PROJECTION_COVERAGE_SURFACE_MISMATCH: "
                f"{ref}: missing={missing_surfaces} excess={excess_surfaces}"
            )

    return {
        "status": "PASS",
        "coverage_policy": COVERAGE_POLICY,
        "omission_policy": OMISSION_POLICY,
        "projection_model_count": len(selected_models),
        "canonical_provenance_count": len(required),
        "covered_provenance_count": len(grants),
        "required_surface_binding_count": sum(len(values) for values in required.values()),
    }


def load_and_validate_projection(
    path: Path,
    canonical_provenance: Iterable[Mapping[str, Any]],
    *,
    require_nonempty: bool = True,
) -> dict[str, dict[str, Any]]:
    return validate_projection_manifest(
        load_projection_manifest(path),
        canonical_provenance,
        require_nonempty=require_nonempty,
    )
