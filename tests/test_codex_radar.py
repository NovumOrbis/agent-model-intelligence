from __future__ import annotations

import copy
import json
import os
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

from src.contract_validation import canonicalize_pending_evidence
from src.ingest.codex_radar import (
    API_HOST,
    BENCHMARKS_ENDPOINT,
    FetchError,
    IdentityBinding,
    IdentityIndex,
    CodexRadarPromoter,
    PromotionError,
    SourceEnvelope,
    SourceSchemaError,
    CodexRadarCatalogAdapter,
    CodexRadarSourceClient,
    CodexRadarTableAdapter,
    normalize_codex_radar_payloads,
    table_endpoint,
    validate_codex_radar_artifact,
)


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures" / "codex_radar"


def load_fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def identity_index() -> IdentityIndex:
    return IdentityIndex({
        ("codex-radar", "openai/gpt-5.6-luna"): IdentityBinding(
            model_key="openai/gpt-5.6-luna",
            vendor="openai",
            family="gpt",
            mapping_basis="exact_id",
            confidence="HIGH",
        )
    })


def live_identity_index() -> IdentityIndex:
    return IdentityIndex({
        ("codex-radar", "gpt-5.6-luna"): IdentityBinding(
            model_key="openai/gpt-5.6-luna",
            vendor="openai",
            family="gpt",
            mapping_basis="exact_id",
            confidence="HIGH",
        )
    })


def build_artifact() -> object:
    return normalize_codex_radar_payloads(
        catalog_payload=load_fixture("benchmarks.json"),
        table_payload=load_fixture("table_deepswe.json"),
        identity_index=identity_index(),
        benchmark_id="deepswe",
        fetched_at="2026-08-12T01:00:00Z",
    )


def build_live_artifact(*, catalog: dict | None = None, table: dict | None = None) -> object:
    return normalize_codex_radar_payloads(
        catalog_payload=catalog or load_fixture("benchmarks_live_shape.json"),
        table_payload=table or load_fixture("table_deepswe_live_shape.json"),
        identity_index=live_identity_index(),
        fetched_at="2026-08-16T08:00:00Z",
    )


class TestCodexRadarAdapter(unittest.TestCase):
    def test_qualified_endpoints_are_api_only(self) -> None:
        self.assertEqual("https://api.codexradar.com/api/v1/benchmarks", BENCHMARKS_ENDPOINT)
        self.assertEqual(
            "https://api.codexradar.com/api/v1/table?benchmark=deep%2Fswe",
            table_endpoint("deep/swe"),
        )
        self.assertEqual("https://api.codexradar.com", API_HOST)

    def test_valid_catalog_and_table_normalize_with_schema_validation(self) -> None:
        artifact = build_artifact()
        self.assertEqual([], validate_codex_radar_artifact(artifact))
        self.assertEqual(2, len(artifact.observations))
        self.assertEqual(2, len(artifact.pending_evidence))
        self.assertEqual(4, len(artifact.provenance))
        self.assertEqual({"task-alpha"}, {item["task_ref"]["task_id"] for item in artifact.observations})

    def test_task_model_effort_cell_identity_is_preserved(self) -> None:
        artifact = build_artifact()
        rolling = [item for item in artifact.observations if item["aggregation"]["kind"] == "rolling_count"][0]
        cumulative = [item for item in artifact.observations if item["aggregation"]["kind"] == "cumulative"][0]
        self.assertEqual("task-alpha", rolling["task_ref"]["task_id"])
        self.assertEqual("source_local", rolling["task_ref"]["identity_state"])
        self.assertEqual("high", rolling["invocation_profile"]["effort_label"])
        self.assertEqual(3, rolling["aggregation"]["window_size"])
        self.assertEqual("runs", rolling["aggregation"]["window_unit"])
        self.assertEqual(3, rolling["metric"]["n"])
        self.assertEqual(4, cumulative["metric"]["n"])
        self.assertNotEqual(rolling["obs_id"], cumulative["obs_id"])

    def test_unknown_model_is_pending_even_when_display_label_matches_known_model(self) -> None:
        artifact = build_artifact()
        pending = [item for item in artifact.pending_evidence if item["source_id"] == "unknown/model-x"]
        self.assertEqual(2, len(pending))
        self.assertTrue(all(item["subject"]["model_key"] == "openai/gpt-5.6-luna" for item in artifact.observations))
        self.assertTrue(all(item["source_identity_label"] in {"GPT-5.6 Luna", "Unknown Source Label"} for item in pending))
        self.assertEqual("unknown/model-x", pending[0]["source_id"])

    def test_harness_remains_unknown_and_effort_is_not_reasoning_config(self) -> None:
        artifact = build_artifact()
        observation = artifact.observations[0]
        self.assertIsNone(observation["harness_ref"]["harness_id"])
        self.assertEqual("unknown", observation["invocation_profile"]["harness"])
        self.assertEqual("unknown", observation["invocation_profile"]["reasoning_config"])
        self.assertEqual("high", observation["invocation_profile"]["effort_label"])

    def test_temporal_source_time_is_not_fetched_at(self) -> None:
        artifact = build_artifact()
        observation = artifact.observations[0]
        self.assertEqual("2026-08-11T23:50:00Z", observation["temporal"]["observed_at"])
        self.assertEqual("2026-08-12T00:00:00Z", observation["temporal"]["aggregate_as_of"])
        self.assertEqual("2026-08-12T01:00:00Z", observation["fetched_at"])
        self.assertNotEqual(observation["temporal"]["aggregate_as_of"], observation["fetched_at"])

    def test_provenance_records_payload_digest_and_schema_fingerprint(self) -> None:
        artifact = build_artifact()
        self.assertTrue(all(item["payload_sha256"].startswith("sha256:") for item in artifact.provenance))
        self.assertTrue(all(item["source_schema_fingerprint"].startswith("sha256:") for item in artifact.provenance))
        metadata = next(iter(artifact.source_metadata.values()))
        self.assertTrue(metadata["catalog_payload_digest"].startswith("sha256:"))
        self.assertTrue(metadata["catalog_schema_fingerprint"].startswith("sha256:"))

    def test_source_derived_fields_are_not_capability_output_or_latency(self) -> None:
        artifact = build_artifact()
        metadata = next(iter(artifact.source_metadata.values()))
        self.assertEqual(["iq", "min"], metadata["source_derived_fields"])
        self.assertFalse(any("capability" in item for item in artifact.observations))
        self.assertFalse(any(item["metric"]["kind"] == "latency_s" for item in artifact.observations))

    def test_non_json_shape_drift_and_rolling_window_drift_fail_closed(self) -> None:
        payload = load_fixture("table_deepswe.json")
        payload["unexpected"] = True
        with self.assertRaises(SourceSchemaError):
            CodexRadarTableAdapter(identity_index()).normalize(SourceEnvelope("codex-radar", table_endpoint("deepswe"), payload, "2026-08-12T01:00:00Z"), benchmark_id="deepswe")
        payload = load_fixture("table_deepswe.json")
        payload["rolling_window"] = 4
        with self.assertRaises(SourceSchemaError):
            CodexRadarTableAdapter(identity_index()).normalize(SourceEnvelope("codex-radar", table_endpoint("deepswe"), payload, "2026-08-12T01:00:00Z"), benchmark_id="deepswe")

    def test_status_and_metric_semantics_fail_closed(self) -> None:
        payload = load_fixture("table_deepswe.json")
        payload["rows"][0]["status"] = "maybe"
        with self.assertRaises(SourceSchemaError):
            CodexRadarTableAdapter(identity_index()).normalize(SourceEnvelope("codex-radar", table_endpoint("deepswe"), payload, "2026-08-12T01:00:00Z"), benchmark_id="deepswe")
        payload = load_fixture("table_deepswe.json")
        payload["rows"][0]["cumulative"] = {"passed": 1}
        with self.assertRaises(SourceSchemaError):
            CodexRadarTableAdapter(identity_index()).normalize(SourceEnvelope("codex-radar", table_endpoint("deepswe"), payload, "2026-08-12T01:00:00Z"), benchmark_id="deepswe")

    def test_catalog_version_policy_and_benchmark_identity_mismatch_fail_closed(self) -> None:
        payload = load_fixture("table_deepswe.json")
        payload["benchmark"]["version"] = "2.0"
        with self.assertRaises(SourceSchemaError):
            normalize_codex_radar_payloads(
                catalog_payload=load_fixture("benchmarks.json"),
                table_payload=payload,
                identity_index=identity_index(),
                benchmark_id="deepswe",
                fetched_at="2026-08-12T01:00:00Z",
            )
        payload = load_fixture("table_deepswe.json")
        payload["benchmark_id"] = "other"
        with self.assertRaises(SourceSchemaError):
            normalize_codex_radar_payloads(
                catalog_payload=load_fixture("benchmarks.json"),
                table_payload=payload,
                identity_index=identity_index(),
                benchmark_id="deepswe",
                fetched_at="2026-08-12T01:00:00Z",
            )

    def test_shared_pending_duplicate_is_idempotent_and_conflict_fails_closed(self) -> None:
        artifact = build_artifact()
        duplicate = copy.deepcopy(artifact.pending_evidence[0])
        canonical = canonicalize_pending_evidence([artifact.pending_evidence[0], duplicate])
        self.assertEqual(1, len(canonical.records))
        conflict = copy.deepcopy(duplicate)
        conflict["metric"]["value"] = 0.25
        conflict_result = canonicalize_pending_evidence([duplicate, conflict])
        self.assertEqual((duplicate["pending_id"],), conflict_result.collisions)

    def test_replay_is_deterministic(self) -> None:
        first = build_artifact()
        second = build_artifact()
        self.assertEqual(first.semantic_value(), second.semantic_value())
        self.assertEqual(first.content_digest(), second.content_digest())

    def test_live_catalog_default_benchmark_is_source_metadata(self) -> None:
        catalog = CodexRadarCatalogAdapter().normalize(SourceEnvelope(
            "codex-radar", BENCHMARKS_ENDPOINT, load_fixture("benchmarks_live_shape.json"), "2026-08-16T08:00:00Z"
        ))
        self.assertEqual("synthetic-bench", catalog.default_benchmark)
        self.assertEqual("synthetic-bench", catalog.by_id("synthetic-bench").benchmark_id)

    def test_old_catalog_shape_remains_compatible_without_default_benchmark(self) -> None:
        catalog = CodexRadarCatalogAdapter().normalize(SourceEnvelope(
            "codex-radar", BENCHMARKS_ENDPOINT, load_fixture("benchmarks.json"), "2026-08-12T01:00:00Z"
        ))
        self.assertIsNone(catalog.default_benchmark)

    def test_unknown_catalog_root_field_fails_closed(self) -> None:
        payload = load_fixture("benchmarks_live_shape.json")
        payload["future_root_field"] = "reject"
        with self.assertRaises(SourceSchemaError):
            CodexRadarCatalogAdapter().normalize(SourceEnvelope("codex-radar", BENCHMARKS_ENDPOINT, payload, "2026-08-16T08:00:00Z"))

    def test_live_object_keyed_cells_normalize(self) -> None:
        artifact = build_live_artifact()
        self.assertEqual(4, artifact.source_metadata["codex-radar/synthetic-bench"]["cells_seen"])
        self.assertEqual(2, len(artifact.observations))
        self.assertEqual(4, len(artifact.pending_evidence))
        self.assertEqual([], validate_codex_radar_artifact(artifact))

    def test_live_cell_key_order_does_not_change_artifact(self) -> None:
        table = load_fixture("table_deepswe_live_shape.json")
        table["cells"] = dict(reversed(list(table["cells"].items())))
        first = build_live_artifact()
        second = build_live_artifact(table=table)
        self.assertEqual(first.semantic_value(), second.semantic_value())
        self.assertEqual(first.content_digest(), second.content_digest())

    def test_malformed_live_composite_key_fails_closed(self) -> None:
        table = load_fixture("table_deepswe_live_shape.json")
        cell = table["cells"].pop("task-alpha|gpt-5.6-luna|high")
        table["cells"]["task-alpha|gpt-5.6-luna"] = cell
        with self.assertRaises(SourceSchemaError):
            build_live_artifact(table=table)

    def test_composite_key_and_duplicated_payload_identity_mismatch_fails_closed(self) -> None:
        table = load_fixture("table_deepswe_live_shape.json")
        table["cells"]["task-alpha|gpt-5.6-luna|high"]["model_id"] = "other/model"
        with self.assertRaises(SourceSchemaError):
            build_live_artifact(table=table)

    def test_nested_task_identity_alias_contradiction_fails_closed(self) -> None:
        table = load_fixture("table_deepswe_live_shape.json")
        table["cells"]["task-alpha|gpt-5.6-luna|high"]["task"] = {
            "id": "task-alpha",
            "slug": "task-beta",
        }
        with self.assertRaises(SourceSchemaError):
            build_live_artifact(table=table)

    def test_nested_model_identity_alias_contradiction_fails_closed(self) -> None:
        table = load_fixture("table_deepswe_live_shape.json")
        table["cells"]["task-alpha|gpt-5.6-luna|high"]["model"] = {
            "id": "gpt-5.6-luna",
            "task_id": "other/model",
        }
        with self.assertRaises(SourceSchemaError):
            build_live_artifact(table=table)

    def test_nested_effort_identity_object_fails_closed(self) -> None:
        table = load_fixture("table_deepswe_live_shape.json")
        table["cells"]["task-alpha|gpt-5.6-luna|high"]["effort"] = {"id": "low"}
        with self.assertRaises(SourceSchemaError):
            build_live_artifact(table=table)

    def test_mixed_top_level_and_nested_identity_contradiction_fails_closed(self) -> None:
        table = load_fixture("table_deepswe_live_shape.json")
        cell = table["cells"]["task-alpha|gpt-5.6-luna|high"]
        cell["model_id"] = "gpt-5.6-luna"
        cell["model"] = {"id": "gpt-5.6-luna", "slug": "other/model"}
        with self.assertRaises(SourceSchemaError):
            build_live_artifact(table=table)

    def test_all_supported_identity_copies_agree(self) -> None:
        table = load_fixture("table_deepswe_live_shape.json")
        cell = table["cells"]["task-alpha|gpt-5.6-luna|high"]
        cell.update({
            "task_id": "task-alpha",
            "task": {"id": "task-alpha", "task_id": "task-alpha", "slug": "task-alpha"},
            "model_id": "gpt-5.6-luna",
            "model": {"id": "gpt-5.6-luna", "task_id": "gpt-5.6-luna", "slug": "gpt-5.6-luna"},
            "effort": "high",
            "effort_label": "high",
            "reasoning_effort": "high",
        })
        artifact = build_live_artifact(table=table)
        self.assertEqual(2, len(artifact.observations))
        self.assertEqual([], validate_codex_radar_artifact(artifact))

    def test_optional_identity_copies_may_be_absent(self) -> None:
        table = load_fixture("table_deepswe_live_shape.json")
        table["cells"]["task-alpha|gpt-5.6-luna|high"]["model"] = {"id": "gpt-5.6-luna"}
        artifact = build_live_artifact(table=table)
        self.assertEqual(2, len(artifact.observations))

    def test_top_level_task_and_effort_contradictions_fail_closed(self) -> None:
        for field_name, value in (("task_id", "task-beta"), ("effort_label", "low")):
            table = load_fixture("table_deepswe_live_shape.json")
            table["cells"]["task-alpha|gpt-5.6-luna|high"][field_name] = value
            with self.subTest(field_name=field_name):
                with self.assertRaises(SourceSchemaError):
                    build_live_artifact(table=table)

    def test_nested_identity_mapping_order_does_not_change_result(self) -> None:
        first_table = load_fixture("table_deepswe_live_shape.json")
        first_table["cells"]["task-alpha|gpt-5.6-luna|high"]["model"] = {
            "id": "gpt-5.6-luna",
            "task_id": "gpt-5.6-luna",
            "slug": "gpt-5.6-luna",
        }
        second_table = copy.deepcopy(first_table)
        second_table["cells"] = dict(reversed(list(second_table["cells"].items())))
        second_table["cells"]["task-alpha|gpt-5.6-luna|high"]["model"] = {
            "slug": "gpt-5.6-luna",
            "task_id": "gpt-5.6-luna",
            "id": "gpt-5.6-luna",
        }
        first = build_live_artifact(table=first_table)
        second = build_live_artifact(table=second_table)
        self.assertEqual(first.semantic_value(), second.semantic_value())
        self.assertEqual(first.content_digest(), second.content_digest())

    def test_live_source_statuses_are_preserved_as_source_facts(self) -> None:
        artifact = build_live_artifact()
        metadata = artifact.source_metadata["codex-radar/synthetic-bench"]
        self.assertEqual({"cooldown": 1, "leased": 1, "open": 1, "running": 1}, metadata["status_counts"])
        self.assertFalse(any(item.get("status") in {"open", "running"} for item in artifact.observations))

    def test_live_rate_and_n_are_rolling_metric_fields(self) -> None:
        artifact = build_live_artifact()
        rolling = next(item for item in artifact.observations if item["aggregation"]["kind"] == "rolling_count")
        self.assertEqual(0.333, rolling["metric"]["value"])
        self.assertEqual(3, rolling["metric"]["n"])
        self.assertEqual(3, rolling["aggregation"]["window_size"])

    def test_live_total_p_and_total_n_are_cumulative_metric_fields(self) -> None:
        artifact = build_live_artifact()
        cumulative = next(item for item in artifact.observations if item["aggregation"]["kind"] == "cumulative")
        self.assertEqual(0.5, cumulative["metric"]["value"])
        self.assertEqual(6, cumulative["metric"]["n"])

    def test_live_rolling_and_cumulative_ids_are_distinct(self) -> None:
        artifact = build_live_artifact()
        observations = [item for item in artifact.observations if item["task_ref"]["task_id"] == "task-alpha"]
        self.assertEqual(2, len(observations))
        self.assertNotEqual(observations[0]["obs_id"], observations[1]["obs_id"])
        self.assertEqual({"rolling_count", "cumulative"}, {item["aggregation"]["kind"] for item in observations})

    def test_known_live_alias_becomes_observation(self) -> None:
        artifact = build_live_artifact()
        self.assertTrue(all(item["subject"]["model_key"] == "openai/gpt-5.6-luna" for item in artifact.observations))

    def test_unknown_live_model_becomes_pending_evidence(self) -> None:
        artifact = build_live_artifact()
        self.assertTrue(artifact.pending_evidence)
        self.assertTrue(all(item["source_id"] == "unknown/model-x" for item in artifact.pending_evidence))

    def test_live_adapter_does_not_auto_create_aliases(self) -> None:
        artifact = build_live_artifact()
        self.assertEqual({"unknown/model-x"}, {item["seen_as"] for item in artifact.unresolved_identities})
        self.assertNotIn(("codex-radar", "unknown/model-x"), live_identity_index()._bindings)

    def test_live_policy_version_value_can_evolve_without_hardcoding(self) -> None:
        table = load_fixture("table_deepswe_live_shape.json")
        table["benchmark_policy_version"] = "synthetic-policy-v2"
        artifact = build_live_artifact(table=table)
        self.assertEqual("synthetic-policy-v2", artifact.observations[0]["benchmark"]["policy_version"])
        self.assertEqual("synthetic-policy-v2", artifact.source_metadata["codex-radar/synthetic-bench"]["policy_version"])

    def test_live_harness_provider_and_route_remain_unknown(self) -> None:
        artifact = build_live_artifact()
        for item in artifact.observations + artifact.pending_evidence:
            self.assertEqual("unknown", item["invocation_profile"]["harness"])
            self.assertIsNone(item["invocation_profile"]["provider_ref"])
            self.assertIsNone(item["harness_ref"]["harness_id"])

    def test_live_temporal_fields_use_source_times_not_fetch_time(self) -> None:
        artifact = build_live_artifact()
        observation = artifact.observations[0]
        self.assertEqual("2026-01-02T03:04:05.678901+00:00", observation["temporal"]["aggregate_as_of"])
        self.assertEqual("2026-08-16T08:00:00Z", observation["fetched_at"])
        self.assertNotEqual(observation["temporal"]["aggregate_as_of"], observation["fetched_at"])

    def test_live_provenance_has_digest_fingerprint_and_source_times(self) -> None:
        artifact = build_live_artifact()
        metadata = artifact.source_metadata["codex-radar/synthetic-bench"]
        self.assertTrue(metadata["payload_digest"].startswith("sha256:"))
        self.assertTrue(metadata["source_schema_fingerprint"].startswith("sha256:"))
        self.assertEqual("synthetic-policy-v1", metadata["policy_version"])
        self.assertIn("baseline_generated_at", metadata["source_times"])
        self.assertTrue(all(item["payload_sha256"].startswith("sha256:") for item in artifact.provenance))
        self.assertTrue(all(item["source_schema_fingerprint"].startswith("sha256:") for item in artifact.provenance))

    def test_live_artifact_does_not_embed_raw_payload(self) -> None:
        artifact = build_live_artifact()
        encoded = json.dumps(artifact.semantic_value(), ensure_ascii=False)
        self.assertNotIn("synthetic-pricing-v1", encoded)
        self.assertNotIn("task-alpha|gpt-5.6-luna|high", encoded)

    def test_live_intelligence_boundary_remains_inactive(self) -> None:
        artifact = build_live_artifact()
        self.assertEqual(0, len(artifact.model_records))
        metadata = artifact.source_metadata["codex-radar/synthetic-bench"]
        self.assertFalse(metadata["capability_authority"])
        self.assertFalse(metadata["mapping_authority"])
        self.assertFalse(metadata["routing_authority"])
        self.assertEqual([], validate_codex_radar_artifact(artifact))

    def test_unknown_live_cell_field_fails_closed(self) -> None:
        table = load_fixture("table_deepswe_live_shape.json")
        table["cells"]["task-alpha|gpt-5.6-luna|high"]["future_metric"] = 1
        with self.assertRaises(SourceSchemaError):
            build_live_artifact(table=table)

    def test_wrong_live_cell_type_fails_closed(self) -> None:
        table = load_fixture("table_deepswe_live_shape.json")
        table["cells"]["task-alpha|gpt-5.6-luna|high"]["n"] = "3"
        with self.assertRaises(SourceSchemaError):
            build_live_artifact(table=table)

    def test_live_cells_array_is_not_coerced_as_object_keyed_shape(self) -> None:
        table = load_fixture("table_deepswe_live_shape.json")
        table["cells"] = list(table["cells"].values())
        with self.assertRaises(SourceSchemaError):
            build_live_artifact(table=table)


class TestCodexRadarPromoter(unittest.TestCase):
    @staticmethod
    def _current_paths(root: Path) -> tuple[Path, Path]:
        pointer = root / "CURRENT.json"
        value = json.loads(pointer.read_text(encoding="utf-8"))
        return pointer, root / "snapshots" / value["directory"]

    def test_valid_current_identical_candidate_is_no_change(self) -> None:
        artifact = build_artifact()
        with tempfile.TemporaryDirectory() as temporary:
            promoter = CodexRadarPromoter(Path(temporary))
            self.assertEqual("PROMOTED", promoter.promote(artifact).status)
            self.assertEqual("NO_CHANGE", promoter.promote(copy.deepcopy(artifact)).status)

    def test_dangling_current_symlink_fails_closed_and_is_preserved(self) -> None:
        artifact = build_artifact()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            pointer = root / "CURRENT.json"
            target_name = "missing-current-target.json"
            pointer.symlink_to(target_name)
            with self.assertRaises(PromotionError):
                CodexRadarPromoter(root).promote(artifact)
            self.assertTrue(pointer.is_symlink())
            self.assertEqual(target_name, os.readlink(pointer))
            self.assertFalse((root / target_name).exists())
            self.assertFalse((root / "snapshots").exists())

    def test_tampered_stored_current_identical_candidate_fails_closed(self) -> None:
        artifact = build_artifact()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            promoter = CodexRadarPromoter(root)
            promoter.promote(artifact)
            pointer, target = self._current_paths(root)
            stored = next((target / "pending_evidence").glob("*.json"))
            value = json.loads(stored.read_text(encoding="utf-8"))
            value["source_identity_label"] += " tampered"
            stored.write_text(json.dumps(value), encoding="utf-8")
            pointer_before = pointer.read_bytes()
            stored_before = stored.read_bytes()
            with self.assertRaises(PromotionError):
                promoter.promote(artifact)
            self.assertEqual(pointer_before, pointer.read_bytes())
            self.assertEqual(stored_before, stored.read_bytes())

    def test_invalid_current_different_candidate_requires_operator_resolution(self) -> None:
        artifact = build_artifact()
        candidate = copy.deepcopy(artifact)
        candidate.observations[0]["attribution"] += " different"
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            promoter = CodexRadarPromoter(root)
            promoter.promote(artifact)
            pointer, target = self._current_paths(root)
            manifest = target / "manifest.json"
            value = json.loads(manifest.read_text(encoding="utf-8"))
            value["counts"]["observations"] = 0
            manifest.write_text(json.dumps(value), encoding="utf-8")
            pointer_before = pointer.read_bytes()
            with self.assertRaises(PromotionError):
                promoter.promote(candidate)
            self.assertEqual(pointer_before, pointer.read_bytes())

    def test_codex_source_specific_validator_runs_during_stored_revalidation(self) -> None:
        artifact = build_artifact()
        with tempfile.TemporaryDirectory() as temporary:
            promoter = CodexRadarPromoter(Path(temporary))
            promoter.promote(artifact)
            with patch("src.ingest.codex_radar.validate_codex_radar_artifact", wraps=validate_codex_radar_artifact) as validate:
                self.assertEqual("NO_CHANGE", promoter.promote(artifact).status)
            self.assertGreaterEqual(validate.call_count, 2)

    def test_pending_collision_policy_remains_unchanged(self) -> None:
        artifact = build_artifact()
        conflict = copy.deepcopy(artifact.pending_evidence[0])
        conflict["metric"]["value"] += 0.01
        artifact.pending_evidence.append(conflict)
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaises(PromotionError):
                CodexRadarPromoter(Path(temporary)).promote(artifact)

    def test_fixture_promotion_requires_no_live_network(self) -> None:
        artifact = build_artifact()
        with tempfile.TemporaryDirectory() as temporary:
            result = CodexRadarPromoter(Path(temporary)).promote(artifact)
            self.assertEqual("PROMOTED", result.status)


class TestCodexRadarHTTPClient(unittest.TestCase):
    class Response:
        status = 200
        headers = {"Content-Type": "application/json; charset=utf-8"}

        def __init__(self, body: bytes):
            self.body = body

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self) -> bytes:
            return self.body

    def test_html_and_missing_json_content_type_are_rejected(self) -> None:
        response = self.Response(b"<html>login</html>")
        response.headers = {"Content-Type": "text/html"}
        client = CodexRadarSourceClient(identity_index(), max_retries=0, opener=lambda *_args, **_kwargs: response)
        with self.assertRaises(FetchError):
            client.fetch(BENCHMARKS_ENDPOINT)
        response = self.Response(b"{}")
        response.headers = {}
        client = CodexRadarSourceClient(identity_index(), max_retries=0, opener=lambda *_args, **_kwargs: response)
        with self.assertRaises(FetchError):
            client.fetch(BENCHMARKS_ENDPOINT)

    def test_auth_is_fail_closed_and_retry_after_is_bounded(self) -> None:
        attempts: list[int] = []

        def opener(_request, timeout):
            attempts.append(timeout)
            if len(attempts) == 1:
                raise urllib.error.HTTPError(BENCHMARKS_ENDPOINT, 429, "rate limited", {"Retry-After": "10"}, None)
            return self.Response(b'{"data": []}')

        sleeps: list[float] = []
        client = CodexRadarSourceClient(identity_index(), max_retries=1, max_retry_delay_seconds=2.0, sleep_fn=sleeps.append, opener=opener)
        envelope = client.fetch(BENCHMARKS_ENDPOINT)
        self.assertEqual({"data": []}, envelope.payload)
        self.assertEqual([15.0, 15.0], attempts)
        self.assertEqual([2.0], sleeps)

        def auth_opener(_request, timeout):
            raise urllib.error.HTTPError(BENCHMARKS_ENDPOINT, 401, "auth", {}, None)

        client = CodexRadarSourceClient(identity_index(), max_retries=2, opener=auth_opener)
        with self.assertRaisesRegex(FetchError, "SOURCE_AUTH_REQUIRED"):
            client.fetch(BENCHMARKS_ENDPOINT)


if __name__ == "__main__":
    unittest.main()
