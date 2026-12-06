from __future__ import annotations

import copy
import json
import tempfile
import unittest
from collections import Counter
from pathlib import Path

from scripts.check_public_rights_readiness import load_provenance_inventory, run_preflight
from src.canonical_registry import load_canonical_registry
from src.public_data_policy import (
    PUBLIC_PERMISSIVE,
    SURFACE_MODEL_LIFECYCLE,
    SURFACE_MODEL_METADATA,
    SURFACE_MODEL_SURFACE,
    PublicDataPolicyError,
    authorize_public_provenance,
)
from src.public_rights_projection import (
    COVERAGE_POLICY,
    OMISSION_POLICY,
    PublicRightsProjectionError,
    load_projection_manifest,
    required_projection_surface_classes,
    validate_projection_coverage,
    validate_projection_manifest,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
MODEL_REGISTRY_ROOT = PROJECT_ROOT / "data/public-registry"
PROVENANCE_ROOT = PROJECT_ROOT / "data/public-registry/provenance"
PROJECTION_MANIFEST = PROJECT_ROOT / "data/public-registry/public-rights-projection.json"


def _manifest(grants: list[dict[str, object]]) -> dict[str, object]:
    return {
        "schema_version": "1.0.0",
        "projection_id": "ami-public-rights-projection-v1",
        "mode": "FAIL_CLOSED",
        "unlisted_provenance": "DENY",
        "coverage_policy": COVERAGE_POLICY,
        "omission_policy": OMISSION_POLICY,
        "grants": grants,
    }


def _fixture_grant(canonical: dict[str, object], surface_classes: tuple[str, ...] | list[str]) -> dict[str, object]:
    return {
        "provenance_ref": canonical["provenance_ref"],
        "canonical_source_id": canonical["source_id"],
        "canonical_rights_ref": canonical["rights_ref"],
        "public_source_id": "fixture-reviewed-public-source",
        "public_rights_ref": "fixture-reviewed-public-rights",
        "classification": PUBLIC_PERMISSIVE,
        "surface_classes": list(surface_classes),
        "evidence": {
            "license_id": "MIT",
            "url": "https://example.com/fixture-license",
            "reviewed_at": "2026-09-08",
        },
    }


class PublicRightsProjectionTests(unittest.TestCase):
    def test_projection_loader_rejects_symlink_and_loose_shape(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            target = root_path / "target.json"
            target.write_text(json.dumps({"grants": []}), encoding="utf-8")
            symlink = root_path / "manifest.json"
            symlink.symlink_to(target)
            with self.assertRaisesRegex(PublicRightsProjectionError, "real file"):
                load_projection_manifest(symlink)

            malformed = {
                "schema_version": "1.0.0",
                "projection_id": "ami-public-rights-projection-v1",
                "mode": "FAIL_CLOSED",
                "unlisted_provenance": "DENY",
                "coverage_policy": COVERAGE_POLICY,
                "omission_policy": OMISSION_POLICY,
                "grants": [],
                "unexpected": True,
            }
            with self.assertRaisesRegex(PublicRightsProjectionError, "keys invalid"):
                validate_projection_manifest(
                    malformed,
                    load_provenance_inventory(PROVENANCE_ROOT),
                    require_nonempty=False,
                )

if __name__ == "__main__":
    unittest.main()
