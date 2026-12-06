#!/usr/bin/env python3
"""Validate every S2 schema, fixture, and prohibited-field rule offline."""

from __future__ import annotations

import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from src.contract_validation import (  # noqa: E402
    FIXTURE_ROOT,
    LocalSchemaValidator,
    lint_mapping_against_semantics,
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


def run() -> int:
    validator = LocalSchemaValidator()
    validator.assert_local_references()
    passed = 0
    failed = 0

    for path in sorted((FIXTURE_ROOT / "valid").glob("*.json")):
        stem = path.stem
        schema = VALID_SCHEMA_BY_STEM[stem]
        findings = sorted_findings(validate_file(path, schema, validator))
        if findings:
            failed += 1
            print(f"FAIL valid/{path.name}")
            for finding in findings:
                print(f"  {finding.format()}")
        else:
            passed += 1
            print(f"PASS valid/{path.name}")

    for path in sorted((FIXTURE_ROOT / "invalid").glob("*.json")):
        stem = path.stem
        schema = INVALID_SCHEMA_BY_STEM[stem]
        findings = sorted_findings(validate_file(path, schema, validator))
        if stem == "mapping_does_not_measure":
            with path.open(encoding="utf-8") as handle:
                mapping = json.load(handle)
            with (FIXTURE_ROOT / "valid" / "benchmark_semantics.json").open(encoding="utf-8") as handle:
                semantics = json.load(handle)
            findings = sorted_findings([*findings, *lint_mapping_against_semantics(mapping, semantics)])
        if not findings:
            failed += 1
            print(f"FAIL invalid/{path.name} (unexpectedly accepted)")
        else:
            passed += 1
            print(f"PASS invalid/{path.name} (rejected)")

    print(f"\nFixture checks: {passed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(run())
