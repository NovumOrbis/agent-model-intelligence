#!/usr/bin/env python3
"""Validate AMI's local V1 public-rights ratification package fail-closed."""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any, Mapping

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from scripts.check_public_rights_readiness import load_provenance_inventory  # noqa: E402
from src.canonical_registry import load_canonical_registry  # noqa: E402
from src.contract_validation import strict_json_loads  # noqa: E402
from src.public_data_policy import PUBLIC_PERMISSIVE  # noqa: E402
from src.public_rights_projection import (  # noqa: E402
    COVERAGE_POLICY,
    OMISSION_POLICY,
    load_and_validate_projection,
    required_projection_surface_classes,
    select_projection_model_records,
)

RATIFICATION_SCHEMA_VERSION = "1.0.0"
RATIFICATION_ID = "ami-public-rights-ratification-v1"
UNKNOWN_RIGHTS_POLICY = "BLOCK"
PARTIAL_STATE = "PARTIAL_RATIFICATION_COMPLETE"
FULL_STATE = "FULL_RATIFICATION_COMPLETE"
RATIFIED_DECISIONS = frozenset({
    "RATIFIED_AS_IS",
    "RATIFIED_AFTER_SOURCE_SUBSTITUTION",
})
BLOCKED_DECISION = "BLOCKED"
PERMITTED_LICENSE_IDS = frozenset({"MIT", "Apache-2.0", "CC-BY-4.0"})

_TOP_LEVEL_KEYS = frozenset({
    "schema_version",
    "ratification_id",
    "reviewed_at",
    "state",
    "scope",
    "policy",
    "counts",
    "blocked_provenance_refs",
    "canonical_provenance_mutated",
    "rights_preflight_network_ready",
    "rights_preflight_artifact_ready",
    "entries",
})
_POLICY_KEYS = frozenset({
    "publication_profile",
    "coverage_policy",
    "omission_policy",
    "canonical_provenance_relabeling",
    "unknown_or_unverified_rights",
})
_COUNT_KEYS = frozenset({
    "RATIFIED_AS_IS",
    "RATIFIED_AFTER_SOURCE_SUBSTITUTION",
    "BLOCKED",
    "total",
    "production_grants",
})
_ENTRY_KEYS = frozenset({
    "provenance_ref",
    "current_source_id",
    "current_rights_ref",
    "surface_classes",
    "decision",
    "public_source_id",
    "public_rights_ref",
    "license_id",
    "fact_url",
    "license_url",
    "reviewed_at",
    "blocking_reason",
})


class PublicRightsRatificationError(ValueError):
    pass


def _exact_keys(value: Mapping[str, Any], expected: frozenset[str], label: str) -> None:
    actual = set(value)
    missing = sorted(expected - actual)
    unknown = sorted(actual - expected)
    if missing or unknown:
        raise PublicRightsRatificationError(
            f"{label} keys invalid: missing={missing} unknown={unknown}"
        )


def _nonempty_string(value: object, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise PublicRightsRatificationError(f"{label} must be a non-empty string")
    return value


def _https(value: object, label: str) -> str:
    text = _nonempty_string(value, label)
    if not text.startswith("https://"):
        raise PublicRightsRatificationError(f"{label} must use https")
    return text


def _iso_date(value: object, label: str) -> str:
    text = _nonempty_string(value, label)
    try:
        date.fromisoformat(text)
    except ValueError as exc:
        raise PublicRightsRatificationError(f"{label} must be YYYY-MM-DD") from exc
    return text


def load_ratification_dossier(path: Path) -> dict[str, Any]:
    if not path.is_absolute():
        raise PublicRightsRatificationError("ratification dossier path must be absolute")
    if not path.exists() or not path.is_file() or path.is_symlink():
        raise PublicRightsRatificationError("ratification dossier must be a real file")
    try:
        value = strict_json_loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        raise PublicRightsRatificationError("cannot load ratification dossier") from exc
    if not isinstance(value, dict):
        raise PublicRightsRatificationError("ratification dossier must be an object")
    return value


def validate_ratification_package(
    *,
    model_registry_root: Path,
    canonical_provenance_root: Path,
    projection_manifest: Path,
    ratification_dossier: Path,
) -> dict[str, object]:
    dossier = load_ratification_dossier(ratification_dossier)
    _exact_keys(dossier, _TOP_LEVEL_KEYS, "ratification dossier")

    if dossier.get("schema_version") != RATIFICATION_SCHEMA_VERSION:
        raise PublicRightsRatificationError("PUBLIC_RATIFICATION_SCHEMA_MISMATCH")
    if dossier.get("ratification_id") != RATIFICATION_ID:
        raise PublicRightsRatificationError("PUBLIC_RATIFICATION_ID_MISMATCH")
    reviewed_at = _iso_date(dossier.get("reviewed_at"), "ratification dossier reviewed_at")
    _nonempty_string(dossier.get("scope"), "ratification dossier scope")

    policy = dossier.get("policy")
    if not isinstance(policy, Mapping):
        raise PublicRightsRatificationError("ratification policy must be an object")
    _exact_keys(policy, _POLICY_KEYS, "ratification policy")
    expected_policy = {
        "publication_profile": PUBLIC_PERMISSIVE,
        "coverage_policy": COVERAGE_POLICY,
        "omission_policy": OMISSION_POLICY,
        "canonical_provenance_relabeling": False,
        "unknown_or_unverified_rights": UNKNOWN_RIGHTS_POLICY,
    }
    if dict(policy) != expected_policy:
        raise PublicRightsRatificationError("PUBLIC_RATIFICATION_POLICY_MISMATCH")
    if dossier.get("canonical_provenance_mutated") is not False:
        raise PublicRightsRatificationError("PUBLIC_RATIFICATION_CANONICAL_MUTATION_FORBIDDEN")

    provenance_inventory = load_provenance_inventory(canonical_provenance_root)
    registry = load_canonical_registry(model_registry_root, canonical_provenance_root)
    required = required_projection_surface_classes(
        registry.model_records,
        registry.provenance,
    )
    canonical_by_ref = {
        item["provenance_ref"]: item
        for item in provenance_inventory
    }
    if set(canonical_by_ref) != set(required):
        raise PublicRightsRatificationError("PUBLIC_RATIFICATION_CANONICAL_SCOPE_MISMATCH")

    raw_entries = dossier.get("entries")
    if not isinstance(raw_entries, list) or not raw_entries:
        raise PublicRightsRatificationError("ratification entries must be a non-empty array")
    entries_by_ref: dict[str, dict[str, Any]] = {}
    decisions: Counter[str] = Counter()
    blocked_refs: list[str] = []

    for index, raw_entry in enumerate(raw_entries):
        if not isinstance(raw_entry, Mapping):
            raise PublicRightsRatificationError(f"entry[{index}] must be an object")
        _exact_keys(raw_entry, _ENTRY_KEYS, f"entry[{index}]")
        entry = dict(raw_entry)
        ref = _nonempty_string(entry.get("provenance_ref"), f"entry[{index}].provenance_ref")
        if ref in entries_by_ref:
            raise PublicRightsRatificationError(f"PUBLIC_RATIFICATION_DUPLICATE_REF: {ref}")
        canonical = canonical_by_ref.get(ref)
        if canonical is None:
            raise PublicRightsRatificationError(f"PUBLIC_RATIFICATION_UNKNOWN_REF: {ref}")

        if (
            entry.get("current_source_id") != canonical.get("source_id")
            or entry.get("current_rights_ref") != canonical.get("rights_ref")
        ):
            raise PublicRightsRatificationError(
                f"PUBLIC_RATIFICATION_CANONICAL_DRIFT: {ref}"
            )

        surface_classes = entry.get("surface_classes")
        if not isinstance(surface_classes, list) or not surface_classes:
            raise PublicRightsRatificationError(
                f"PUBLIC_RATIFICATION_SURFACES_INVALID: {ref}"
            )
        if len(surface_classes) != len(set(surface_classes)):
            raise PublicRightsRatificationError(
                f"PUBLIC_RATIFICATION_SURFACES_DUPLICATE: {ref}"
            )
        if set(surface_classes) != set(required[ref]):
            raise PublicRightsRatificationError(
                f"PUBLIC_RATIFICATION_SURFACE_MISMATCH: {ref}"
            )

        decision = _nonempty_string(entry.get("decision"), f"entry[{index}].decision")
        decisions[decision] += 1
        if decision not in RATIFIED_DECISIONS | {BLOCKED_DECISION}:
            raise PublicRightsRatificationError(
                f"PUBLIC_RATIFICATION_DECISION_INVALID: {ref}:{decision}"
            )
        _https(entry.get("fact_url"), f"entry[{index}].fact_url")
        if _iso_date(entry.get("reviewed_at"), f"entry[{index}].reviewed_at") != reviewed_at:
            raise PublicRightsRatificationError(
                f"PUBLIC_RATIFICATION_REVIEW_DATE_MISMATCH: {ref}"
            )

        if decision == BLOCKED_DECISION:
            for field in ("public_source_id", "public_rights_ref", "license_id"):
                if entry.get(field) is not None:
                    raise PublicRightsRatificationError(
                        f"PUBLIC_RATIFICATION_BLOCKED_FIELD_MUST_BE_NULL: {ref}:{field}"
                    )
            license_url = entry.get("license_url")
            if license_url is not None:
                _https(license_url, f"entry[{index}].license_url")
            _nonempty_string(
                entry.get("blocking_reason"),
                f"entry[{index}].blocking_reason",
            )
            blocked_refs.append(ref)
        else:
            public_source_id = _nonempty_string(
                entry.get("public_source_id"),
                f"entry[{index}].public_source_id",
            )
            _nonempty_string(
                entry.get("public_rights_ref"),
                f"entry[{index}].public_rights_ref",
            )
            license_id = _nonempty_string(
                entry.get("license_id"),
                f"entry[{index}].license_id",
            )
            if license_id not in PERMITTED_LICENSE_IDS:
                raise PublicRightsRatificationError(
                    f"PUBLIC_RATIFICATION_LICENSE_NOT_PERMISSIVE: {ref}:{license_id}"
                )
            _https(entry.get("license_url"), f"entry[{index}].license_url")
            if entry.get("blocking_reason") is not None:
                raise PublicRightsRatificationError(
                    f"PUBLIC_RATIFICATION_RATIFIED_BLOCK_REASON_FORBIDDEN: {ref}"
                )
            expected_decision = (
                "RATIFIED_AS_IS"
                if public_source_id == entry.get("current_source_id")
                else "RATIFIED_AFTER_SOURCE_SUBSTITUTION"
            )
            if decision != expected_decision:
                raise PublicRightsRatificationError(
                    f"PUBLIC_RATIFICATION_DECISION_SOURCE_MISMATCH: {ref}"
                )

        entries_by_ref[ref] = entry

    required_refs = set(required)
    entry_refs = set(entries_by_ref)
    if entry_refs != required_refs:
        missing = sorted(required_refs - entry_refs)
        excess = sorted(entry_refs - required_refs)
        raise PublicRightsRatificationError(
            "PUBLIC_RATIFICATION_SCOPE_INCOMPLETE: "
            f"missing={len(missing)} excess={len(excess)}"
        )

    blocked_refs = sorted(blocked_refs)
    raw_blocked = dossier.get("blocked_provenance_refs")
    if not isinstance(raw_blocked, list) or raw_blocked != blocked_refs:
        raise PublicRightsRatificationError(
            "PUBLIC_RATIFICATION_BLOCKED_SET_MISMATCH"
        )

    counts = dossier.get("counts")
    if not isinstance(counts, Mapping):
        raise PublicRightsRatificationError("ratification counts must be an object")
    _exact_keys(counts, _COUNT_KEYS, "ratification counts")
    mechanical_counts = {
        "RATIFIED_AS_IS": decisions["RATIFIED_AS_IS"],
        "RATIFIED_AFTER_SOURCE_SUBSTITUTION": decisions[
            "RATIFIED_AFTER_SOURCE_SUBSTITUTION"
        ],
        "BLOCKED": decisions[BLOCKED_DECISION],
        "total": len(entries_by_ref),
        "production_grants": len(entries_by_ref) - len(blocked_refs),
    }
    if dict(counts) != mechanical_counts:
        raise PublicRightsRatificationError("PUBLIC_RATIFICATION_COUNTS_MISMATCH")

    expected_state = PARTIAL_STATE if blocked_refs else FULL_STATE
    if dossier.get("state") != expected_state:
        raise PublicRightsRatificationError("PUBLIC_RATIFICATION_STATE_MISMATCH")
    expected_ready = not blocked_refs
    if dossier.get("rights_preflight_network_ready") is not expected_ready:
        raise PublicRightsRatificationError("PUBLIC_RATIFICATION_NETWORK_READY_MISMATCH")
    if dossier.get("rights_preflight_artifact_ready") is not expected_ready:
        raise PublicRightsRatificationError("PUBLIC_RATIFICATION_ARTIFACT_READY_MISMATCH")

    grants = load_and_validate_projection(
        projection_manifest,
        registry.provenance,
        require_nonempty=False,
    )
    ratified_refs = required_refs - set(blocked_refs)
    if set(grants) != ratified_refs:
        missing = sorted(ratified_refs - set(grants))
        excess = sorted(set(grants) - ratified_refs)
        raise PublicRightsRatificationError(
            "PUBLIC_RATIFICATION_MANIFEST_SET_MISMATCH: "
            f"missing={len(missing)} excess={len(excess)}"
        )

    for ref in sorted(ratified_refs):
        entry = entries_by_ref[ref]
        grant = grants[ref]
        expected_grant = {
            "provenance_ref": ref,
            "canonical_source_id": entry["current_source_id"],
            "canonical_rights_ref": entry["current_rights_ref"],
            "public_source_id": entry["public_source_id"],
            "public_rights_ref": entry["public_rights_ref"],
            "classification": PUBLIC_PERMISSIVE,
            "surface_classes": entry["surface_classes"],
            "evidence": {
                "license_id": entry["license_id"],
                "url": entry["fact_url"],
                "reviewed_at": entry["reviewed_at"],
            },
        }
        if grant != expected_grant:
            raise PublicRightsRatificationError(
                f"PUBLIC_RATIFICATION_MANIFEST_ENTRY_MISMATCH: {ref}"
            )

    manifest_gap = sorted(required_refs - set(grants))
    if manifest_gap != blocked_refs:
        raise PublicRightsRatificationError("PUBLIC_RATIFICATION_GAP_MISMATCH")

    return {
        "status": "PASS",
        "mode": "PUBLIC_RIGHTS_RATIFICATION_PACKAGE",
        "state": expected_state,
        "projection_model_count": len(select_projection_model_records(registry.model_records)),
        "canonical_provenance_count": len(required_refs),
        "ratified_grant_count": len(grants),
        "blocked_provenance_count": len(blocked_refs),
        "coverage_policy": COVERAGE_POLICY,
        "omission_policy": OMISSION_POLICY,
        "network_ready": expected_ready,
        "artifact_ready": expected_ready,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate AMI V1 local public-rights ratification evidence"
    )
    parser.add_argument("--model-registry-root", required=True, type=Path)
    parser.add_argument("--canonical-provenance-root", required=True, type=Path)
    parser.add_argument("--projection-manifest", required=True, type=Path)
    parser.add_argument("--ratification-dossier", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        result = validate_ratification_package(
            model_registry_root=args.model_registry_root,
            canonical_provenance_root=args.canonical_provenance_root,
            projection_manifest=args.projection_manifest,
            ratification_dossier=args.ratification_dossier,
        )
    except (PublicRightsRatificationError, OSError, ValueError) as exc:
        print(
            f"PUBLIC_RIGHTS_RATIFICATION_BLOCKED: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        return 3
    print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
