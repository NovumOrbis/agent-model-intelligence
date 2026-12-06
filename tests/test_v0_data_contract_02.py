from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any, TypedDict, get_args, get_type_hints

from src.contract_validation import LocalSchemaValidator, lint_execution_observation, validate_file
from src.foundation import FoundationQueryCore, FoundationSnapshot
from src.generated_types import (
    Acquisition,
    Aggregation,
    AggregationKind,
    BenchmarkV12,
    HarnessRef,
    InvocationProfile,
    MappingBasis,
    MetricKind,
    MetricV12,
    ObservationV11,
    ObservationV12,
    PendingBenchmarkV12,
    PendingEvidence,
    PendingEvidenceV12,
    SnapshotSourceV12,
    TaskRef,
    TaskIdentityState,
    Temporal,
    WindowUnit,
)
from src.ingest.openrouter import (
    IdentityBinding,
    IdentityIndex,
    AtomicPromoter,
    PromotionError,
    SourceEnvelope,
    SourceSchemaError,
    OpenRouterBenchmarksAdapter,
    normalize_openrouter_payloads,
    promote_pending_evidence,
    validate_artifact,
)


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCHEMA_FIXTURES = PROJECT_ROOT / "fixtures" / "schema"
P2_FIXTURES = PROJECT_ROOT / "fixtures" / "p2"
FOUNDATION_FIXTURES = PROJECT_ROOT / "fixtures" / "foundation" / "synthetic_artifact"


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


class V0DataContract02Tests(unittest.TestCase):
    def test_additive_legacy_observation_remains_readable(self) -> None:
        legacy = read_json(SCHEMA_FIXTURES / "valid" / "observation.json")
        self.assertEqual("1.1.0", legacy["schema_version"])
        self.assertEqual([], validate_file(SCHEMA_FIXTURES / "valid" / "observation.json", "observation.schema.json"))

    def test_task_and_aggregate_only_observations_are_distinctly_represented(self) -> None:
        task = read_json(SCHEMA_FIXTURES / "valid" / "observation_task_level.json")
        aggregate = read_json(SCHEMA_FIXTURES / "valid" / "observation_aggregate_only.json")
        self.assertEqual("source_local", task["task_ref"]["identity_state"])
        self.assertIsNone(aggregate["task_ref"])

    def test_rolling_and_cumulative_observations_have_distinct_ids_and_scopes(self) -> None:
        rolling = read_json(SCHEMA_FIXTURES / "valid" / "observation_rolling.json")
        cumulative = read_json(SCHEMA_FIXTURES / "valid" / "observation_cumulative.json")
        self.assertNotEqual(rolling["obs_id"], cumulative["obs_id"])
        self.assertEqual("rolling_count", rolling["aggregation"]["kind"])
        self.assertEqual("cumulative", cumulative["aggregation"]["kind"])

    def test_metric_vocabulary_is_bounded_with_source_defined_escape_hatch(self) -> None:
        validator = LocalSchemaValidator()
        source_defined = read_json(SCHEMA_FIXTURES / "valid" / "observation_source_defined.json")
        self.assertEqual([], validator.validate(source_defined, "observation.schema.json"))
        self.assertEqual([], lint_execution_observation(source_defined))
        invalid = SCHEMA_FIXTURES / "invalid" / "invalid_metric_kind.json"
        self.assertTrue(validator.validate(read_json(invalid), "observation.schema.json"))

    def test_harness_ref_is_canonical_and_legacy_contradictions_fail(self) -> None:
        known = read_json(SCHEMA_FIXTURES / "valid" / "observation_task_level.json")
        self.assertEqual(known["harness_ref"]["harness_id"], known["invocation_profile"]["harness"])
        self.assertTrue(validate_file(SCHEMA_FIXTURES / "invalid" / "contradictory_harness.json", "observation.schema.json"))
        unknown = read_json(SCHEMA_FIXTURES / "valid" / "observation_aggregate_only.json")
        self.assertIsNone(unknown["harness_ref"]["harness_id"])

    def test_temporal_does_not_copy_acquisition_time(self) -> None:
        payload = {
            "data": [{
                "source": "design-arena",
                "model_permaslug": "synthetic-labs/reasoner-1",
                "display_name": "Synthetic Reasoner One",
                "elo": 1001,
            }],
            "meta": {"version": "v1"},
        }
        artifact = OpenRouterBenchmarksAdapter(IdentityIndex({
            ("openrouter", "synthetic-labs/reasoner-1"): IdentityBinding(
                model_key="synthetic-labs/reasoner-1", vendor="Synthetic Labs", family="reasoner"
            )
        })).normalize(SourceEnvelope("openrouter-benchmarks", "https://example.invalid", payload, "2026-08-12T00:00:00Z"))
        observation = artifact.observations[0]
        self.assertIsNone(observation["temporal"]["aggregate_as_of"])
        self.assertEqual("2026-08-12T00:00:00Z", observation["fetched_at"])
        self.assertIsNone(observation["as_of"])
        self.assertEqual([], validate_artifact(artifact))

    def test_pending_evidence_preserves_unresolved_performance_and_accepts_only_existing_aliases(self) -> None:
        payload = read_json(P2_FIXTURES / "openrouter_benchmarks_live_shape.json")
        index = IdentityIndex({})
        artifact = normalize_openrouter_payloads(
            models_payload={"data": []},
            benchmarks_payload={"data": [payload["data"][-1]], "meta": payload["meta"]},
            identity_index=index,
            fetched_at="2026-08-11T00:00:00Z",
        )
        self.assertEqual([], artifact.observations)
        self.assertEqual(1, len(artifact.pending_evidence))
        self.assertNotIn("subject", artifact.pending_evidence[0])
        self.assertEqual([], validate_artifact(artifact))

        first = promote_pending_evidence(artifact.pending_evidence, index)
        self.assertEqual(0, len(first.observations))
        self.assertEqual(1, len(first.remaining))
        self.assertIsNone(index.resolve("openrouter", "synthetic-labs/not-known"))

        index.add("openrouter", "synthetic-labs/not-known", IdentityBinding(
            model_key="synthetic-labs/reasoner-1", vendor="Synthetic Labs", family="reasoner"
        ))
        second = promote_pending_evidence(artifact.pending_evidence, index)
        self.assertEqual(1, len(second.observations))
        self.assertEqual(0, len(second.remaining))

    def test_ambiguous_alias_fails_closed_without_mapping_creation(self) -> None:
        index = IdentityIndex()
        index.add("openrouter", "synthetic-labs/ambiguous", IdentityBinding(
            model_key="synthetic-labs/reasoner-1", vendor="Synthetic Labs", family="reasoner"
        ))
        with self.assertRaises(SourceSchemaError):
            index.add("openrouter", "synthetic-labs/ambiguous", IdentityBinding(
                model_key="synthetic-labs/reasoner-2", vendor="Synthetic Labs", family="reasoner"
            ))

    def test_pending_evidence_is_strictly_1_2_0(self) -> None:
        self.assertEqual([], validate_file(SCHEMA_FIXTURES / "valid" / "pending_evidence.json", "pending_evidence.schema.json"))
        self.assertTrue(validate_file(SCHEMA_FIXTURES / "invalid" / "pending_schema_1_1.json", "pending_evidence.schema.json"))

    def test_pending_ids_include_execution_context_and_distinct_records_coexist(self) -> None:
        payload = read_json(P2_FIXTURES / "openrouter_benchmarks_live_shape.json")
        first = copy.deepcopy(payload["data"][-1])
        first["harness"] = "synthetic-harness-a"
        first["harness_version"] = "1"
        first["reasoning_config"] = "default"
        second = copy.deepcopy(first)
        second["harness"] = "synthetic-harness-b"
        benchmark_payload = {"data": [first, second], "meta": payload["meta"]}

        artifact = normalize_openrouter_payloads(
            models_payload={"data": []},
            benchmarks_payload=benchmark_payload,
            identity_index=IdentityIndex({}),
            fetched_at="2026-08-11T00:00:00Z",
        )
        self.assertEqual(2, len(artifact.pending_evidence))
        self.assertNotEqual(
            artifact.pending_evidence[0]["pending_id"],
            artifact.pending_evidence[1]["pending_id"],
        )
        self.assertEqual([], validate_artifact(artifact))

        with tempfile.TemporaryDirectory() as temporary:
            result = AtomicPromoter(Path(temporary)).promote(artifact)
            pending_files = sorted((result.directory / "pending_evidence").glob("*.json"))
            self.assertEqual(2, len(pending_files))

    def test_pending_id_collision_fails_closed_before_promotion(self) -> None:
        payload = read_json(P2_FIXTURES / "openrouter_benchmarks_live_shape.json")
        artifact = normalize_openrouter_payloads(
            models_payload={"data": []},
            benchmarks_payload={"data": [payload["data"][-1]], "meta": payload["meta"]},
            identity_index=IdentityIndex({}),
            fetched_at="2026-08-11T00:00:00Z",
        )
        collision = copy.deepcopy(artifact.pending_evidence[0])
        collision["metric"]["value"] = collision["metric"]["value"] + 0.01
        artifact.pending_evidence.append(collision)

        findings = validate_artifact(artifact)
        self.assertTrue(any("PENDING_EVIDENCE_ID_COLLISION" in finding for finding in findings))
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaises(PromotionError):
                AtomicPromoter(Path(temporary)).promote(artifact)

    def test_c2_accepted_alias_conflict_fails_before_observation_conversion(self) -> None:
        payload = read_json(P2_FIXTURES / "openrouter_benchmarks_live_shape.json")
        row = copy.deepcopy(payload["data"][-1])
        row["harness"] = "synthetic-harness-a"
        row["harness_version"] = "1"
        row["reasoning_config"] = "default"
        artifact = normalize_openrouter_payloads(
            models_payload={"data": []},
            benchmarks_payload={"data": [row], "meta": payload["meta"]},
            identity_index=IdentityIndex({}),
            fetched_at="2026-08-11T00:00:00Z",
        )
        conflict = copy.deepcopy(artifact.pending_evidence[0])
        conflict["metric"]["value"] += 0.01
        with self.assertRaises(PromotionError):
            promote_pending_evidence(
                [artifact.pending_evidence[0], conflict],
                IdentityIndex({("openrouter", row["model_permaslug"]): IdentityBinding(
                    model_key="synthetic-labs/reasoner-1", vendor="Synthetic Labs", family="reasoner"
                )}),
            )

    def test_c2_accepted_alias_exact_duplicate_dedupes_to_one_observation(self) -> None:
        payload = read_json(P2_FIXTURES / "openrouter_benchmarks_live_shape.json")
        row = copy.deepcopy(payload["data"][-1])
        row["harness"] = "synthetic-harness-a"
        row["harness_version"] = "1"
        row["reasoning_config"] = "default"
        artifact = normalize_openrouter_payloads(
            models_payload={"data": []},
            benchmarks_payload={"data": [row], "meta": payload["meta"]},
            identity_index=IdentityIndex({}),
            fetched_at="2026-08-11T00:00:00Z",
        )
        duplicate = copy.deepcopy(artifact.pending_evidence[0])
        duplicate["fetched_at"] = "2026-08-12T00:00:00Z"
        result = promote_pending_evidence(
            [artifact.pending_evidence[0], duplicate],
            IdentityIndex({("openrouter", row["model_permaslug"]): IdentityBinding(
                model_key="synthetic-labs/reasoner-1", vendor="Synthetic Labs", family="reasoner"
            )}),
        )
        self.assertEqual(1, len(result.observations))

    def test_c2_distinct_pending_ids_both_promote(self) -> None:
        payload = read_json(P2_FIXTURES / "openrouter_benchmarks_live_shape.json")
        first = copy.deepcopy(payload["data"][-1])
        first["harness"] = "synthetic-harness-a"
        first["harness_version"] = "1"
        first["reasoning_config"] = "default"
        second = copy.deepcopy(first)
        second["harness"] = "synthetic-harness-b"
        artifact = normalize_openrouter_payloads(
            models_payload={"data": []},
            benchmarks_payload={"data": [first, second], "meta": payload["meta"]},
            identity_index=IdentityIndex({}),
            fetched_at="2026-08-11T00:00:00Z",
        )
        result = promote_pending_evidence(
            artifact.pending_evidence,
            IdentityIndex({("openrouter", first["model_permaslug"]): IdentityBinding(
                model_key="synthetic-labs/reasoner-1", vendor="Synthetic Labs", family="reasoner"
            )}),
        )
        self.assertEqual(2, len(result.observations))

    def test_c2_batch_collision_aborts_before_partial_promotion(self) -> None:
        payload = read_json(P2_FIXTURES / "openrouter_benchmarks_live_shape.json")
        first = copy.deepcopy(payload["data"][-1])
        first["harness"] = "synthetic-harness-a"
        first["harness_version"] = "1"
        first["reasoning_config"] = "default"
        second = copy.deepcopy(first)
        second["harness"] = "synthetic-harness-b"
        artifact = normalize_openrouter_payloads(
            models_payload={"data": []},
            benchmarks_payload={"data": [first, second], "meta": payload["meta"]},
            identity_index=IdentityIndex({}),
            fetched_at="2026-08-11T00:00:00Z",
        )
        conflict = copy.deepcopy(artifact.pending_evidence[0])
        conflict["metric"]["value"] += 0.01
        with self.assertRaises(PromotionError):
            promote_pending_evidence(
                [artifact.pending_evidence[0], artifact.pending_evidence[1], conflict],
                IdentityIndex({("openrouter", first["model_permaslug"]): IdentityBinding(
                    model_key="synthetic-labs/reasoner-1", vendor="Synthetic Labs", family="reasoner"
                )}),
            )

    def test_observation_ids_include_invocation_and_provenance_context(self) -> None:
        payload = read_json(P2_FIXTURES / "openrouter_benchmarks_live_shape.json")
        base = copy.deepcopy(payload["data"][2])
        base["harness"] = "synthetic-harness"
        base["harness_version"] = "1"
        base["reasoning_config"] = "default"
        identity_index = IdentityIndex({
            ("openrouter", "synthetic-labs/reasoner-1"): IdentityBinding(
                model_key="synthetic-labs/reasoner-1", vendor="Synthetic Labs", family="reasoner"
            )
        })

        def normalize(row: dict, fetched_at: str = "2026-08-11T00:00:00Z") -> dict:
            artifact = normalize_openrouter_payloads(
                models_payload={"data": []},
                benchmarks_payload={"data": [row], "meta": payload["meta"]},
                identity_index=identity_index,
                fetched_at=fetched_at,
            )
            self.assertEqual([], validate_artifact(artifact))
            return artifact.observations[0]

        replay = normalize(copy.deepcopy(base))
        harness_variant = copy.deepcopy(base)
        harness_variant["harness"] = "synthetic-harness-other"
        reasoning_variant = copy.deepcopy(base)
        reasoning_variant["reasoning_config"] = "high"
        provenance_variant = copy.deepcopy(base)
        provenance_variant["citation"] = "https://example.invalid/source-record"

        self.assertEqual(replay["obs_id"], normalize(copy.deepcopy(base))["obs_id"])
        self.assertEqual(replay["obs_id"], normalize(copy.deepcopy(base), "2026-08-12T00:00:00Z")["obs_id"])
        self.assertNotEqual(replay["obs_id"], normalize(harness_variant)["obs_id"])
        self.assertNotEqual(replay["obs_id"], normalize(reasoning_variant)["obs_id"])
        self.assertNotEqual(replay["obs_id"], normalize(provenance_variant)["obs_id"])
        self.assertNotEqual(replay["provenance_ref"], normalize(provenance_variant)["provenance_ref"])

    def test_generated_types_match_1_2_schema_requiredness_and_enums(self) -> None:
        common = read_json(PROJECT_ROOT / "schemas" / "common.schema.json")["$defs"]
        provenance_schema = read_json(PROJECT_ROOT / "schemas" / "provenance.schema.json")
        self.assertEqual(set(get_args(TaskIdentityState)), set(common["taskIdentityState"]["enum"]))
        self.assertEqual(set(get_args(AggregationKind)), set(common["aggregationKind"]["enum"]))
        self.assertEqual(set(get_args(WindowUnit)), {item for item in common["windowUnit"]["enum"] if item is not None})
        self.assertEqual(set(get_args(MetricKind)), set(common["metricKind"]["enum"]))
        self.assertEqual(set(get_args(Acquisition)), set(common["acquisition"]["enum"]))
        self.assertEqual(
            set(get_args(MappingBasis)),
            set(provenance_schema["properties"]["mapping_basis"]["enum"]),
        )
        self.assertEqual(
            {"schema_version", "obs_id", "subject", "invocation_profile", "source", "benchmark", "metric", "as_of", "fetched_at", "attribution", "provenance_ref"},
            set(ObservationV11.__required_keys__),
        )
        self.assertEqual(
            {
                "schema_version", "obs_id", "subject", "invocation_profile", "harness_ref", "task_ref", "source",
                "benchmark", "metric", "aggregation", "temporal", "as_of", "fetched_at", "attribution", "provenance_ref",
            },
            set(ObservationV12.__required_keys__),
        )
        self.assertEqual({"id", "version", "policy_version", "source_label", "harness"}, set(BenchmarkV12.__required_keys__))
        self.assertEqual({"kind", "value", "unit", "n", "stddev", "source_label"}, set(MetricV12.__required_keys__))
        self.assertEqual(
            {
                "schema_version", "pending_id", "source_identity_label", "source_id", "task_ref", "harness_ref",
                "invocation_profile", "benchmark", "metric", "aggregation", "temporal", "as_of", "fetched_at",
                "attribution", "provenance_ref",
            },
            set(PendingEvidence.__required_keys__),
        )
        self.assertEqual(
            {
                "source_id", "as_of", "status", "attribution", "rights_ref", "adapter_version", "payload_digest",
                "record_count", "pending_count",
            },
            set(SnapshotSourceV12.__required_keys__),
        )

    def test_generated_nested_types_match_observation_and_pending_schemas(self) -> None:
        """Catch required-vs-optional drift in the two 1.2 execution evidence trees."""

        observation_schema = read_json(PROJECT_ROOT / "schemas" / "observation.schema.json")
        pending_schema = read_json(PROJECT_ROOT / "schemas" / "pending_evidence.schema.json")
        common_defs = read_json(PROJECT_ROOT / "schemas" / "common.schema.json")["$defs"]

        def required(schema: dict[str, Any], *extra: str) -> set[str]:
            return set(schema.get("required", [])) | set(extra)

        def nullable(schema: dict[str, Any]) -> bool:
            if "null" in schema.get("type", []):
                return True
            return any("null" in option.get("type", []) for option in schema.get("anyOf", []) if isinstance(option, dict))

        def resolved_nullable(schema: dict[str, Any]) -> bool:
            if "$ref" in schema:
                return nullable(common_defs[schema["$ref"].rsplit("/", 1)[-1]])
            return nullable(schema)

        def assert_parity(
            typed_dict: type[TypedDict],
            schema: dict[str, Any],
            *,
            extra_required: tuple[str, ...] = (),
            label: str,
        ) -> None:
            schema_properties = schema["properties"]
            schema_required = required(schema, *extra_required)
            self.assertEqual(set(schema_properties), set(typed_dict.__annotations__), label)
            self.assertEqual(schema_required, set(typed_dict.__required_keys__), label)
            self.assertEqual(set(schema_properties) - schema_required, set(typed_dict.__optional_keys__), label)
            hints = get_type_hints(typed_dict)
            for field, field_schema in schema_properties.items():
                with self.subTest(field=f"{label}.{field}"):
                    self.assertEqual(resolved_nullable(field_schema), type(None) in get_args(hints[field]))

        observation_v12_extra = observation_schema["allOf"][1]["then"]
        observation_benchmark = observation_schema["properties"]["benchmark"]
        observation_metric = observation_schema["properties"]["metric"]
        pending_benchmark = pending_schema["properties"]["benchmark"]
        pending_metric = pending_schema["properties"]["metric"]

        assert_parity(
            ObservationV12, observation_schema,
            extra_required=tuple(observation_v12_extra["required"]), label="ObservationV12",
        )
        assert_parity(
            BenchmarkV12, observation_benchmark,
            extra_required=tuple(observation_v12_extra["properties"]["benchmark"]["required"]), label="BenchmarkV12",
        )
        assert_parity(
            MetricV12, observation_metric,
            extra_required=tuple(observation_v12_extra["properties"]["metric"]["required"]), label="MetricV12",
        )
        assert_parity(PendingEvidenceV12, pending_schema, label="PendingEvidenceV12")
        assert_parity(PendingBenchmarkV12, pending_benchmark, label="PendingBenchmarkV12")
        assert_parity(MetricV12, pending_metric, label="PendingMetricV12")

        nested_types = {
            "harnessRef": HarnessRef,
            "taskRef": TaskRef,
            "invocationProfile": InvocationProfile,
            "aggregation": Aggregation,
            "temporal": Temporal,
        }
        for definition_name, typed_dict in nested_types.items():
            assert_parity(typed_dict, common_defs[definition_name], label=definition_name)

        self.assertEqual(set(get_args(TaskIdentityState)), set(common_defs["taskIdentityState"]["enum"]))
        self.assertEqual(set(get_args(AggregationKind)), set(common_defs["aggregationKind"]["enum"]))
        self.assertEqual(set(get_args(MetricKind)), set(common_defs["metricKind"]["enum"]))

    def test_provenance_trace_fields_use_canonical_digest_shape(self) -> None:
        provenance = read_json(SCHEMA_FIXTURES / "valid" / "provenance_1_2.json")
        self.assertTrue(provenance["payload_sha256"].startswith("sha256:"))
        self.assertTrue(provenance["source_schema_fingerprint"].startswith("sha256:"))
        self.assertEqual([], validate_file(SCHEMA_FIXTURES / "valid" / "provenance_1_2.json", "provenance.schema.json"))
        self.assertTrue(validate_file(SCHEMA_FIXTURES / "invalid" / "malformed_digest.json", "provenance.schema.json"))

    def test_foundation_task_harness_and_temporal_filters_are_factual(self) -> None:
        objects = {name: [] for name in ("model_records", "observations", "provenance", "conflicts", "unresolved_identities", "pending_evidence")}
        for name in ("model_records", "provenance", "conflicts", "unresolved_identities"):
            directory = FOUNDATION_FIXTURES / name
            objects[name] = [read_json(path) for path in sorted(directory.glob("*.json"))]
        task_obs = read_json(SCHEMA_FIXTURES / "valid" / "observation_task_level.json")
        task_obs["provenance_ref"] = "prov-task-level"
        objects["observations"].append(task_obs)
        task_provenance = read_json(SCHEMA_FIXTURES / "valid" / "provenance_1_2.json")
        task_provenance["provenance_ref"] = "prov-task-level"
        task_provenance["resolved_to"] = "synthetic-labs/reasoner-1"
        objects["provenance"].append(task_provenance)
        with tempfile.TemporaryDirectory() as temporary:
            snapshot = FoundationSnapshot.create(output_root=Path(temporary), objects=objects, generated_at="2026-08-12T00:00:00Z")
            core = FoundationQueryCore(snapshot)
            self.assertEqual(1, len(core.observations_list(task_id="task-001")["data"]["observations"]))
            self.assertEqual(1, len(core.observations_list(harness_id="synthetic-harness")["data"]["observations"]))
            self.assertEqual(1, len(core.observations_list(aggregate_as_of="2026-08-11T00:00:00Z")["data"]["observations"]))


if __name__ == "__main__":
    unittest.main()
