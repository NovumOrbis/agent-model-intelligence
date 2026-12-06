from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from src.contract_validation import (  # noqa: E402
    ALL_SCHEMAS,
    CANONICAL_SCHEMAS,
    FIXTURE_ROOT,
    LocalSchemaValidator,
    lint_mapping_against_semantics,
    lint_prohibited_fields,
    sorted_findings,
    validate_file,
)


VALID_SCHEMA_BY_STEM = {
    "model_record": "model_record.schema.json",
    "surface_entry": "surface_entry.schema.json",
    "aggregator_unknown_route": "surface_entry.schema.json",
    "observation": "observation.schema.json",
    "observation_task_level": "observation.schema.json",
    "observation_aggregate_only": "observation.schema.json",
    "observation_rolling": "observation.schema.json",
    "observation_cumulative": "observation.schema.json",
    "observation_source_defined": "observation.schema.json",
    "pending_evidence": "pending_evidence.schema.json",
    "benchmark_semantics": "benchmark_semantics.schema.json",
    "mapping_rule": "mapping_rule.schema.json",
    "capability_evidence": "capability_evidence.schema.json",
    "conflict": "conflict.schema.json",
    "unresolved_identity": "unresolved_identity.schema.json",
    "weight_record": "weight_record.schema.json",
    "snapshot_manifest": "snapshot_manifest.schema.json",
    "agent_stack": "agent_stack.schema.json",
    "channel_pointer": "channel_pointer.schema.json",
    "provenance": "provenance.schema.json",
    "provenance_1_2": "provenance.schema.json",
    "snapshot_manifest_1_2": "snapshot_manifest.schema.json",
}

INVALID_SCHEMA_BY_STEM = {
    "universal_score": "model_record.schema.json",
    "display_name_join": "model_record.schema.json",
    "bad_aggregator_route": "surface_entry.schema.json",
    "missing_invocation_profile": "observation.schema.json",
    "measured_without_evidence": "capability_evidence.schema.json",
    "mapping_does_not_measure": "mapping_rule.schema.json",
    "invalid_task_identity_state": "observation.schema.json",
    "invalid_aggregation_kind": "observation.schema.json",
    "invalid_metric_kind": "observation.schema.json",
    "contradictory_harness": "observation.schema.json",
    "pending_model_key": "pending_evidence.schema.json",
    "pending_schema_1_1": "pending_evidence.schema.json",
    "malformed_digest": "provenance.schema.json",
    "invalid_temporal_value": "observation.schema.json",
}


class ContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.validator = LocalSchemaValidator()

    def test_all_schema_references_resolve_without_network(self) -> None:
        self.validator.assert_local_references()
        self.assertEqual(set(ALL_SCHEMAS), set(ALL_SCHEMAS))

    def test_pending_evidence_is_registered_as_a_canonical_object(self) -> None:
        self.assertEqual(len(CANONICAL_SCHEMAS), 10)
        self.assertIn("PendingEvidence", CANONICAL_SCHEMAS)

    def test_every_valid_fixture_validates(self) -> None:
        for path in sorted((FIXTURE_ROOT / "valid").glob("*.json")):
            with self.subTest(fixture=path.name):
                findings = validate_file(path, VALID_SCHEMA_BY_STEM[path.stem], self.validator)
                self.assertEqual([], sorted_findings(findings))

    def test_every_invalid_fixture_fails(self) -> None:
        for path in sorted((FIXTURE_ROOT / "invalid").glob("*.json")):
            with self.subTest(fixture=path.name):
                findings = validate_file(path, INVALID_SCHEMA_BY_STEM[path.stem], self.validator)
                if path.stem == "mapping_does_not_measure":
                    mapping = json.loads(path.read_text(encoding="utf-8"))
                    semantics = json.loads((FIXTURE_ROOT / "valid" / "benchmark_semantics.json").read_text(encoding="utf-8"))
                    findings.extend(lint_mapping_against_semantics(mapping, semantics))
                self.assertTrue(sorted_findings(findings), f"fixture unexpectedly accepted: {path}")

    def test_prohibited_field_lint_is_deterministic_and_clear(self) -> None:
        value = {"overall": 0.5, "join_key": "display_name"}
        first = [finding.format() for finding in sorted_findings(lint_prohibited_fields(value))]
        second = [finding.format() for finding in sorted_findings(lint_prohibited_fields(value))]
        self.assertEqual(first, second)
        self.assertIn("PROHIBITED_FIELD", "\n".join(first))
        self.assertIn("DISPLAY_JOIN", "\n".join(first))

    def test_unknown_properties_are_rejected(self) -> None:
        path = FIXTURE_ROOT / "invalid" / "display_name_join.json"
        findings = validate_file(path, "model_record.schema.json", self.validator)
        self.assertTrue(any(finding.code == "SCHEMA" for finding in findings))

    def test_mapping_does_not_measure_guard(self) -> None:
        mapping = json.loads((FIXTURE_ROOT / "invalid" / "mapping_does_not_measure.json").read_text(encoding="utf-8"))
        semantics = json.loads((FIXTURE_ROOT / "valid" / "benchmark_semantics.json").read_text(encoding="utf-8"))
        findings = lint_mapping_against_semantics(mapping, semantics)
        self.assertEqual(["DOES_NOT_MEASURE"], [finding.code for finding in findings])

    def test_repeat_validation_is_byte_stable(self) -> None:
        path = FIXTURE_ROOT / "valid" / "observation.json"
        first = [finding.format() for finding in validate_file(path, "observation.schema.json", self.validator)]
        second = [finding.format() for finding in validate_file(path, "observation.schema.json", self.validator)]
        self.assertEqual(first, second)


if __name__ == "__main__":
    unittest.main()
