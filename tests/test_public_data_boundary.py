from __future__ import annotations

import json
import tempfile
import unittest
from collections import Counter
from pathlib import Path

from scripts.check_public_rights_readiness import load_provenance_inventory
from scripts.daily_source_refresh import (
    EXPECTED_SOURCE_IDS,
    _load_registry_for_pair,
    _run_source,
    _write_source_output,
    hydrate_canonical_dependencies,
    merge_successful_artifacts,
)
from scripts.generate_restricted_artifact_purge_manifest import build_purge_manifest
from src.ingest.aider_polyglot import RIGHTS_REF as AIDER_RIGHTS_REF
from src.ingest.aider_polyglot import SOURCE_ID as AIDER_SOURCE_ID
from src.public_data_policy import (
    PRIVATE_ALIAS_SOURCE_IDS,
    PUBLIC_ALIAS_SOURCE_IDS,
    PUBLIC_PERMISSIVE,
    SURFACE_BENCHMARK_OBSERVATION,
    SURFACE_BENCHMARK_PENDING,
    SURFACE_MODEL_SURFACE,
    SURFACE_SOURCE_METADATA,
    PublicDataPolicyError,
    authorize_public_rights,
    project_public_aliases,
    project_public_candidate,
    validate_public_rights_inventory,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
REGISTRY_ROOT = PROJECT_ROOT / "data/public-registry"
PROVENANCE_ROOT = PROJECT_ROOT / "data/public-registry/provenance"
FETCHED_AT = "2026-08-28T00:00:00Z"


class PublicDataBoundaryTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.source_output = self.root / "aider-source"
        result = _run_source(AIDER_SOURCE_ID, mode="fixture", fetched_at=FETCHED_AT)
        _write_source_output(self.source_output / AIDER_SOURCE_ID, result)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _hydrated(self):
        result = _run_source(AIDER_SOURCE_ID, mode="fixture", fetched_at=FETCHED_AT)
        candidate = merge_successful_artifacts([result])
        registry = _load_registry_for_pair(REGISTRY_ROOT, PROVENANCE_ROOT)
        return hydrate_canonical_dependencies(candidate, registry)

    def test_exact_rights_rule_requires_source_surface_and_rights_ref(self) -> None:
        for surface_class in (
            SURFACE_SOURCE_METADATA,
            SURFACE_BENCHMARK_OBSERVATION,
            SURFACE_BENCHMARK_PENDING,
        ):
            self.assertEqual(
                PUBLIC_PERMISSIVE,
                authorize_public_rights(AIDER_SOURCE_ID, surface_class, AIDER_RIGHTS_REF),
            )

        with self.assertRaisesRegex(PublicDataPolicyError, "PUBLIC_RIGHTS_STATE_NOT_ALLOWED"):
            authorize_public_rights(AIDER_SOURCE_ID, SURFACE_BENCHMARK_OBSERVATION, "L0")
        with self.assertRaisesRegex(PublicDataPolicyError, "PUBLIC_RIGHTS_STATE_NOT_ALLOWED"):
            authorize_public_rights("openai-model-catalog", SURFACE_MODEL_SURFACE, "L0")
        with self.assertRaisesRegex(PublicDataPolicyError, "PUBLIC_RIGHTS_RULE_NOT_FOUND"):
            authorize_public_rights(
                "openai-model-catalog",
                SURFACE_MODEL_SURFACE,
                "hypothetical-reviewed-rights-ref",
            )
        with self.assertRaisesRegex(PublicDataPolicyError, "PUBLIC_UNKNOWN_SURFACE_CLASS"):
            authorize_public_rights(AIDER_SOURCE_ID, "future-surface", AIDER_RIGHTS_REF)
        with self.assertRaisesRegex(PublicDataPolicyError, "PUBLIC_UNKNOWN_SOURCE"):
            authorize_public_rights("future-source", SURFACE_MODEL_SURFACE, AIDER_RIGHTS_REF)

    def test_full_private_candidate_is_rejected(self) -> None:
        results = [_run_source(source_id, mode="fixture", fetched_at=FETCHED_AT) for source_id in EXPECTED_SOURCE_IDS]
        candidate = merge_successful_artifacts(results)
        with self.assertRaisesRegex(PublicDataPolicyError, "PUBLIC_RESTRICTED_SOURCE"):
            project_public_candidate(candidate)

    def test_unknown_source_is_denied_by_default(self) -> None:
        candidate = self._hydrated()
        candidate.source_status["future-benchmark"] = "ok"
        with self.assertRaisesRegex(PublicDataPolicyError, "PUBLIC_UNKNOWN_SOURCE"):
            project_public_candidate(candidate)

    def test_restricted_and_unknown_provenance_fail_closed_before_rights_fallback(self) -> None:
        for source_id, code in (
            ("openrouter-models", "PUBLIC_RESTRICTED_SOURCE"),
            ("future-canonical-source", "PUBLIC_UNKNOWN_SOURCE"),
        ):
            with self.subTest(source_id=source_id):
                candidate = self._hydrated()
                candidate.provenance[0]["source_id"] = source_id
                with self.assertRaisesRegex(PublicDataPolicyError, code):
                    project_public_candidate(candidate)

    def test_public_alias_projection_is_aider_only(self) -> None:
        self.assertEqual({AIDER_SOURCE_ID}, set(PUBLIC_ALIAS_SOURCE_IDS))
        self.assertIn("openai-deprecations", PRIVATE_ALIAS_SOURCE_IDS)
        self.assertIn("legacy-2026-08-08-cn-expansion-v1.2", PRIVATE_ALIAS_SOURCE_IDS)

        aliases = [
            {
                "source": AIDER_SOURCE_ID,
                "id": "public-aider-id",
                "mapping_basis": "exact_id",
                "confidence": "HIGH",
            },
            {
                "source": "openai-deprecations",
                "id": "private-rights-unreviewed",
                "mapping_basis": "vendor_declared",
                "confidence": "HIGH",
            },
            {
                "source": "legacy-2026-08-08-cn-expansion-v1.2",
                "id": "private-legacy",
                "mapping_basis": "exact_id",
                "confidence": "HIGH",
            },
        ]
        projected = project_public_aliases(aliases, model_key="fixture/model")
        self.assertEqual([aliases[0]], projected)

        with self.assertRaisesRegex(PublicDataPolicyError, "PUBLIC_UNKNOWN_SOURCE"):
            project_public_aliases(
                [{
                    "source": "future-alias-registry",
                    "id": "future",
                    "mapping_basis": "exact_id",
                    "confidence": "HIGH",
                }],
                model_key="fixture/model",
            )


class PurgeManifestTests(unittest.TestCase):
    def test_manifest_targets_all_legacy_daily_surfaces_and_is_inventory_only(self) -> None:
        payload = {
            "runs": [
                {"id": 100, "run_number": 1, "event": "schedule", "conclusion": "failure", "head_sha": "a" * 40},
                {"id": 101, "run_number": 2, "event": "schedule", "conclusion": "success", "head_sha": "b" * 40},
            ],
            "artifacts": [
                {"id": 11, "name": "ami-v0-aider", "workflow_run": {"id": 100}},
                {"id": 12, "name": "ami-v0-artificial-analysis", "workflow_run": {"id": 100}},
                {"id": 13, "name": "ami-v0-daily-source-refresh", "workflow_run": {"id": 100}},
                {"id": 14, "name": "ami-v0-swe-bench", "workflow_run": {"id": 101}},
                {"id": 15, "name": "unrelated-artifact", "workflow_run": {"id": 101}},
            ],
        }
        manifest = build_purge_manifest(payload, input_sha256="sha256:test")
        self.assertEqual("INVENTORY_ONLY", manifest["mode"])
        self.assertFalse(manifest["destructive_actions_performed"])
        self.assertFalse(manifest["visibility_change_performed"])
        self.assertFalse(manifest["git_history"]["history_rewrite_performed"])
        self.assertEqual(4, manifest["target_count"])
        self.assertEqual([11, 12, 13, 14], [item["artifact_id"] for item in manifest["actions_artifacts"]])
        self.assertEqual(
            {
                11: "PUBLIC_PERMISSIVE_NONMINIMAL_LEGACY_ARTIFACT",
                12: "PRIVATE_RESTRICTED_SOURCE_ARTIFACT",
                13: "MIXED_LEGACY_AGGREGATE_ARTIFACT",
                14: "PUBLIC_NONCOMMERCIAL_LEADERBOARD_ARTIFACT",
            },
            {item["artifact_id"]: item["classification"] for item in manifest["actions_artifacts"]},
        )
        failure_targets = [item for item in manifest["actions_artifacts"] if item["run_conclusion"] == "failure"]
        self.assertEqual([11, 12, 13], [item["artifact_id"] for item in failure_targets])
        self.assertTrue(all(item["action"] == "REVIEW_FOR_LATER_DELETION" for item in manifest["actions_artifacts"]))


if __name__ == "__main__":
    unittest.main()
