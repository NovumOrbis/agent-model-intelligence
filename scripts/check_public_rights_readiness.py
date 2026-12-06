#!/usr/bin/env python3
"""Fail-closed preflight for AMI's executable public-rights projection."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from src.canonical_registry import load_canonical_registry  # noqa: E402
from src.contract_validation import strict_json_loads  # noqa: E402
from src.public_rights_projection import (  # noqa: E402
    PublicRightsProjectionError,
    load_and_validate_projection,
    validate_projection_coverage,
)


class PublicRightsPreflightError(ValueError):
    pass


def load_provenance_inventory(root: Path) -> list[dict[str, object]]:
    if not root.is_absolute():
        raise PublicRightsPreflightError("canonical provenance root must be absolute")
    if not root.exists() or not root.is_dir() or root.is_symlink():
        raise PublicRightsPreflightError("canonical provenance root must be a real directory")

    values: list[dict[str, object]] = []
    for path in sorted(root.glob("*.json")):
        if path.is_symlink() or not path.is_file():
            raise PublicRightsPreflightError(f"invalid provenance entry: {path.name}")
        try:
            value = strict_json_loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
            raise PublicRightsPreflightError(
                f"cannot load provenance entry: {path.name}"
            ) from exc
        if not isinstance(value, dict):
            raise PublicRightsPreflightError(
                f"provenance entry must be an object: {path.name}"
            )
        if value.get("provenance_ref") != path.stem:
            raise PublicRightsPreflightError(
                f"provenance ref/file mismatch: {path.name}"
            )
        values.append(value)
    if not values:
        raise PublicRightsPreflightError("canonical provenance inventory is empty")
    return values


def run_preflight(
    root: Path,
    projection_manifest: Path,
    model_registry_root: Path,
) -> dict[str, object]:
    registry = load_canonical_registry(model_registry_root, root)
    grants = load_and_validate_projection(
        projection_manifest,
        registry.provenance,
        require_nonempty=False,
    )
    coverage = validate_projection_coverage(
        grants,
        registry.model_records,
        registry.provenance,
    )
    return {
        "status": "PASS",
        "mode": "PUBLIC_RIGHTS_PROJECTION_PREFLIGHT",
        "canonical_model_count": len(registry.model_records),
        "projection_model_count": coverage["projection_model_count"],
        "canonical_provenance_count": len(registry.provenance),
        "ratified_grant_count": len(grants),
        "required_surface_binding_count": coverage["required_surface_binding_count"],
        "coverage_policy": coverage["coverage_policy"],
        "omission_policy": coverage["omission_policy"],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check AMI executable public-rights projection readiness")
    parser.add_argument("--model-registry-root", required=True, type=Path)
    parser.add_argument("--canonical-provenance-root", required=True, type=Path)
    parser.add_argument("--projection-manifest", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        result = run_preflight(
            args.canonical_provenance_root,
            args.projection_manifest,
            args.model_registry_root,
        )
    except (
        PublicRightsProjectionError,
        PublicRightsPreflightError,
        OSError,
        ValueError,
    ) as exc:
        print(
            f"PUBLIC_RIGHTS_PREFLIGHT_BLOCKED: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        return 3
    print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
