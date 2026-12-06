from __future__ import annotations

import copy
import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from src.foundation import FoundationQueryCore, FoundationSnapshot
from src.foundation_cli import CLI_USAGE_ERROR_EXIT_CODE, main as cli_main
from src.foundation_skill import FoundationSkill


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCHEMA_FIXTURES = PROJECT_ROOT / "fixtures" / "schema" / "valid"
FOUNDATION_FIXTURES = PROJECT_ROOT / "fixtures" / "foundation" / "synthetic_artifact"


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def schema_12(value: dict) -> dict:
    result = copy.deepcopy(value)
    result["schema_version"] = "1.2.0"
    for surface in result.get("surfaces", []):
        surface["schema_version"] = "1.2.0"
    return result


def provenance(ref: str, *, resolved_to: str | None = None) -> dict:
    value = read_json(SCHEMA_FIXTURES / "provenance_1_2.json")
    value.update({
        "provenance_ref": ref,
        "source_id": "synthetic-query",
        "source_identity_seen": ref,
        "resolved_to": resolved_to,
        "as_of": "2026-08-11T00:05:00Z",
    })
    return value


def task_observation(model_key: str, obs_id: str, provenance_ref: str, value: float) -> dict:
    observation = read_json(SCHEMA_FIXTURES / "observation_task_level.json")
    observation.update({"obs_id": obs_id, "provenance_ref": provenance_ref})
    observation["subject"]["model_key"] = model_key
    observation["metric"]["value"] = value
    observation["invocation_profile"].update({
        "reasoning_config": "standard",
        "effort_label": "medium",
        "provider_ref": "synthetic-provider",
    })
    return observation


def query_objects() -> dict[str, list[dict]]:
    alpha = schema_12(read_json(FOUNDATION_FIXTURES / "model_records" / "alpha.json"))
    beta = schema_12(read_json(FOUNDATION_FIXTURES / "model_records" / "beta.json"))
    alpha["surfaces"][0]["provenance_ref"] = "prov-query-alpha-model"
    beta["surfaces"][0]["provenance_ref"] = "prov-query-beta-model"

    alpha_task = task_observation("synthetic-labs/reasoner-1", "obs-query-alpha-task", "prov-query-alpha-task", 0.8)
    beta_task = task_observation("synthetic-labs/compact-2", "obs-query-beta-task", "prov-query-beta-task", 0.7)

    rolling = read_json(SCHEMA_FIXTURES / "observation_rolling.json")
    rolling["subject"]["model_key"] = "synthetic-labs/reasoner-1"
    rolling["provenance_ref"] = "prov-query-rolling"

    cumulative = read_json(SCHEMA_FIXTURES / "observation_cumulative.json")
    cumulative["subject"]["model_key"] = "synthetic-labs/reasoner-1"
    cumulative["provenance_ref"] = "prov-query-cumulative"

    aggregate = read_json(SCHEMA_FIXTURES / "observation_aggregate_only.json")
    aggregate["provenance_ref"] = "prov-query-aggregate"
    aggregate["invocation_profile"]["harness"] = "synthetic-harness"

    pending = read_json(SCHEMA_FIXTURES / "pending_evidence.json")
    pending["provenance_ref"] = "prov-query-pending"

    return {
        "model_records": [alpha, beta],
        "observations": [alpha_task, beta_task, rolling, cumulative, aggregate],
        "provenance": [
            provenance("prov-query-alpha-model", resolved_to=alpha["model_key"]),
            provenance("prov-query-beta-model", resolved_to=beta["model_key"]),
            provenance("prov-query-alpha-task", resolved_to=alpha["model_key"]),
            provenance("prov-query-beta-task", resolved_to=beta["model_key"]),
            provenance("prov-query-rolling", resolved_to=alpha["model_key"]),
            provenance("prov-query-cumulative", resolved_to=alpha["model_key"]),
            provenance("prov-query-aggregate", resolved_to=alpha["model_key"]),
            provenance("prov-query-pending"),
        ],
        "conflicts": [],
        "unresolved_identities": [
            {
                "schema_version": "1.2.0",
                "seen_as": "Synthetic Query Legacy Label",
                "surface": "synthetic-query",
                "appeared_in": "synthetic-query",
                "note": "Synthetic unresolved identity for query tests.",
            }
        ],
        "pending_evidence": [pending],
    }


def comparison_objects(*observations: dict) -> dict[str, list[dict]]:
    objects = query_objects()
    objects["observations"] = list(observations)
    model_provenance = [
        item for item in objects["provenance"] if item["provenance_ref"] in {"prov-query-alpha-model", "prov-query-beta-model"}
    ]
    objects["provenance"] = model_provenance + [
        provenance(item["provenance_ref"], resolved_to=item["subject"]["model_key"])
        for item in observations
    ]
    objects["pending_evidence"] = []
    return objects


def scoped_pair(
    kind: str,
    temporal: dict[str, str | None],
    *,
    benchmark_id: str = "synthetic-temporal-benchmark",
    source: str = "synthetic-temporal",
    window_size: int | None = None,
    window_unit: str | None = None,
    population_n: int | None = 1,
) -> dict[str, list[dict]]:
    left = task_observation(
        "synthetic-labs/reasoner-1", "obs-temp3-left", "prov-temp3-left", 0.8,
    )
    right = task_observation(
        "synthetic-labs/compact-2", "obs-temp3-right", "prov-temp3-right", 0.7,
    )
    benchmark = {
        "id": benchmark_id,
        "version": "1.0",
        "policy_version": "policy-temp3",
        "source_label": source,
        "harness": "synthetic-harness",
    }
    aggregation = {
        "kind": kind,
        "window_size": window_size,
        "window_unit": window_unit,
        "population_n": population_n,
    }
    for observation in (left, right):
        observation["benchmark"] = copy.deepcopy(benchmark)
        observation["source"] = source
        observation["aggregation"] = copy.deepcopy(aggregation)
        observation["temporal"] = copy.deepcopy(temporal)
        observation["as_of"] = temporal.get("aggregate_as_of")
        if kind != "task_aggregate":
            observation["task_ref"] = None
    return comparison_objects(left, right)


def legacy_pair(left_as_of: str | None, right_as_of: str | None) -> dict[str, list[dict]]:
    observations = []
    for model_key, obs_id, provenance_ref, as_of in (
        ("synthetic-labs/reasoner-1", "obs-temp3-legacy-left", "prov-temp3-legacy-left", left_as_of),
        ("synthetic-labs/compact-2", "obs-temp3-legacy-right", "prov-temp3-legacy-right", right_as_of),
    ):
        observation = task_observation(model_key, obs_id, provenance_ref, 0.8)
        observation["schema_version"] = "1.1.0"
        observation["as_of"] = as_of
        for field in ("harness_ref", "task_ref", "aggregation", "temporal"):
            observation.pop(field, None)
        observations.append(observation)
    return comparison_objects(*observations)


class SnapshotQueryCoreTests(unittest.TestCase):
    def make_snapshot(
        self,
        root: Path,
        objects: dict[str, list[dict]] | None = None,
        *,
        generated_at: str = "2026-08-12T00:00:00Z",
    ) -> FoundationSnapshot:
        return FoundationSnapshot.create(
            output_root=root,
            objects=objects or query_objects(),
            generated_at=generated_at,
            source_status={"synthetic-query": "ok"},
        )

    def test_model_benchmark_task_and_canonical_harness_filters(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            core = FoundationQueryCore(self.make_snapshot(Path(temporary)))
            self.assertEqual(4, len(core.observations_list(model_key="synthetic-labs/reasoner-1")["data"]["observations"]))
            self.assertEqual(2, len(core.observations_list(benchmark="synthetic-task-benchmark")["data"]["observations"]))
            self.assertEqual(2, len(core.observations_list(task_id="task-001")["data"]["observations"]))
            self.assertEqual(2, len(core.observations_list(harness_id="synthetic-harness")["data"]["observations"]))
            self.assertEqual(1, len(core.observations_list(benchmark="synthetic-aggregate-benchmark")["data"]["observations"]))
            self.assertEqual(0, len(core.observations_list(task_id="does-not-exist")["data"]["observations"]))

    def test_unknown_canonical_harness_does_not_fall_back_to_legacy_harness(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            objects = query_objects()
            aggregate = next(item for item in objects["observations"] if item["obs_id"] == "obs-aggregate-only")
            self.assertIsNone(aggregate["harness_ref"]["harness_id"])
            self.assertEqual("synthetic-harness", aggregate["invocation_profile"]["harness"])
            core = FoundationQueryCore(self.make_snapshot(Path(temporary), objects))
            matched = core.observations_list(harness_id="synthetic-harness")["data"]["observations"]
            self.assertEqual({"obs-query-alpha-task", "obs-query-beta-task"}, {item["obs_id"] for item in matched})

    def test_aggregate_only_task_ref_remains_null_and_rolling_cumulative_are_raw_distinct(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            core = FoundationQueryCore(self.make_snapshot(Path(temporary)))
            aggregate = core.observations_list(benchmark="synthetic-aggregate-benchmark")["data"]["observations"][0]
            self.assertIsNone(aggregate["task_ref"])
            observations = core.observations_list(benchmark="synthetic-windowed")["data"]["observations"]
            self.assertEqual({"rolling_count", "cumulative"}, {item["aggregation"]["kind"] for item in observations})

    def test_since_uses_structured_temporal_fields(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            core = FoundationQueryCore(self.make_snapshot(Path(temporary)))
            result = core.observations_list(since="2026-08-11T00:00:01Z")
            ids = {item["obs_id"] for item in result["data"]["observations"]}
            self.assertEqual({"obs-query-alpha-task", "obs-query-beta-task"}, ids)
            invalid = core.observations_list(since="not-a-time")
            self.assertEqual("UNSUPPORTED_FOUNDATION_OPERATION", invalid["status"])

    def test_every_query_is_traceable_and_freshness_is_factual_only(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            core = FoundationQueryCore(self.make_snapshot(Path(temporary)))
            for result in (core.models_list(), core.observations_list(), core.provenance(), core.unresolved(), core.snapshot_info(), core.freshness()):
                self.assertEqual("snapshot-", result["snapshot_id"][:9])
                self.assertTrue(result["content_digest"].startswith("sha256:"))
                self.assertEqual("1.2.0", result["schema_version"])
            freshness = core.freshness()["data"]
            self.assertEqual("NOT_EVALUATED", freshness["freshness_policy"])
            self.assertEqual("SOURCE_REPORTED", freshness["sources"][0]["state"])

    def test_snapshot_query_replay_is_deterministic(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            objects = query_objects()
            first = FoundationQueryCore(self.make_snapshot(Path(temporary) / "first", copy.deepcopy(objects)))
            second = FoundationQueryCore(self.make_snapshot(Path(temporary) / "second", copy.deepcopy(objects)))
            self.assertEqual(first.snapshot.snapshot_id, second.snapshot.snapshot_id)
            self.assertEqual(first.snapshot.content_digest, second.snapshot.content_digest)
            for left, right in (
                (first.models_list(), second.models_list()),
                (first.observations_list(since="2026-08-11T00:00:01Z"), second.observations_list(since="2026-08-11T00:00:01Z")),
                (first.pending_evidence_list(), second.pending_evidence_list()),
                (first.freshness(), second.freshness()),
            ):
                self.assertEqual(left, right)

    def test_pending_evidence_is_explicitly_unresolved_and_never_observation(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            core = FoundationQueryCore(self.make_snapshot(Path(temporary)))
            observations = core.observations_list()["data"]
            pending = core.pending_evidence_list()["data"]
            pending_one = core.pending_evidence_show("pending-synthetic-001")["data"]
            self.assertEqual("Observation", observations["evidence_type"])
            self.assertFalse(observations["pending_evidence_included"])
            self.assertEqual("PendingEvidence", pending["evidence_type"])
            self.assertFalse(pending["canonical_observation"])
            self.assertEqual("pending-synthetic-001", pending_one["pending_evidence"]["pending_id"])
            self.assertNotIn("subject", pending_one["pending_evidence"])

    def test_factual_comparison_is_comparable_without_winner_or_score(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            objects = query_objects()
            objects["observations"] = [item for item in objects["observations"] if item["obs_id"] in {"obs-query-alpha-task", "obs-query-beta-task"}]
            objects["provenance"] = [item for item in objects["provenance"] if item["provenance_ref"] in {
                "prov-query-alpha-model", "prov-query-beta-model", "prov-query-alpha-task", "prov-query-beta-task"
            }]
            objects["pending_evidence"] = []
            core = FoundationQueryCore(self.make_snapshot(Path(temporary), objects))
            result = core.models_compare(["synthetic-labs/reasoner-1", "synthetic-labs/compact-2"])
            comparison = result["data"]["observation_comparison"]
            self.assertEqual("COMPARABLE", comparison["status"])
            self.assertEqual("COMPARABLE", comparison["aligned"][0]["status"])
            self.assertNotIn("winner", result["data"])
            self.assertNotIn("rank", result["data"])
            self.assertNotIn("score", result["data"])

    def test_factual_comparison_discloses_harness_and_invocation_incomparability(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            objects = query_objects()
            objects["observations"] = [item for item in objects["observations"] if item["obs_id"] in {"obs-query-alpha-task", "obs-query-beta-task"}]
            beta = next(item for item in objects["observations"] if item["obs_id"] == "obs-query-beta-task")
            beta["harness_ref"]["harness_id"] = "other-harness"
            beta["invocation_profile"]["harness"] = "other-harness"
            beta["benchmark"]["harness"] = "other-harness"
            objects["pending_evidence"] = []
            core = FoundationQueryCore(self.make_snapshot(Path(temporary), objects))
            comparison = core.models_compare(["synthetic-labs/reasoner-1", "synthetic-labs/compact-2"])["data"]["observation_comparison"]
            self.assertEqual("NOT_COMPARABLE", comparison["status"])
            row = comparison["aligned"][0]
            self.assertIn("HARNESS_MISMATCH", row["reason_codes"])
            self.assertIn("INVOCATION_CONTEXT_MISMATCH", row["reason_codes"])
            self.assertIn("differing_invocation_context", row)

    def test_temp3_same_scope_contract_matrix_is_comparable_when_facts_match(self) -> None:
        cases = {
            "single": {
                "aggregate_as_of": "2026-08-11T00:00:00Z",
                "observed_at": "2026-08-11T00:00:01Z",
                "window_start": None,
                "window_end": None,
            },
            "rolling_count": {
                "aggregate_as_of": "2026-08-11T00:00:00Z",
                "observed_at": None,
                "window_start": "2026-08-10T00:00:00Z",
                "window_end": "2026-08-11T00:00:00Z",
            },
            "rolling_time": {
                "aggregate_as_of": "2026-08-11T00:00:00Z",
                "observed_at": None,
                "window_start": "2026-08-10T00:00:00Z",
                "window_end": "2026-08-11T00:00:00Z",
            },
            "cumulative": {
                "aggregate_as_of": "2026-08-11T00:00:00Z",
                "observed_at": None,
                "window_start": None,
                "window_end": "2026-08-11T00:00:00Z",
            },
            "task_aggregate": {
                "aggregate_as_of": "2026-08-11T00:00:00Z",
                "observed_at": "2026-08-11T00:00:01Z",
                "window_start": "2026-08-11T00:00:00Z",
                "window_end": "2026-08-11T00:00:01Z",
            },
            "benchmark_aggregate": {
                "aggregate_as_of": "2026-08-11T00:00:00Z",
                "observed_at": None,
                "window_start": None,
                "window_end": None,
            },
            "source_defined": {
                "aggregate_as_of": "2026-08-11T00:00:00Z",
                "observed_at": None,
                "window_start": None,
                "window_end": None,
            },
        }
        for kind, temporal in cases.items():
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as temporary:
                core = FoundationQueryCore(self.make_snapshot(Path(temporary), scoped_pair(kind, temporal)))
                result = core.models_compare(["synthetic-labs/reasoner-1", "synthetic-labs/compact-2"])
                comparison = result["data"]["observation_comparison"]
                self.assertEqual("COMPARABLE", comparison["status"])
                self.assertEqual([], comparison["reason_codes"])
                self.assertEqual("COMPARABLE", comparison["aligned"][0]["status"])
                self.assertEqual([], comparison["aligned"][0]["reason_codes"])

    def test_temp3_temporal_mismatches_are_fail_closed_and_retained(self) -> None:
        cases = (
            ("task_aggregate", "aggregate_as_of", "2026-08-12T00:00:00Z", "TEMPORAL_MEASUREMENT_TIME_MISMATCH"),
            ("task_aggregate", "observed_at", "2026-08-12T00:00:01Z", "TEMPORAL_MEASUREMENT_TIME_MISMATCH"),
            ("rolling_count", "window_start", "2026-08-09T00:00:00Z", "TEMPORAL_WINDOW_MISMATCH"),
            ("rolling_time", "window_end", "2026-08-12T00:00:00Z", "TEMPORAL_WINDOW_MISMATCH"),
            ("cumulative", "aggregate_as_of", "2026-08-12T00:00:00Z", "TEMPORAL_MEASUREMENT_TIME_MISMATCH"),
        )
        for kind, field, changed_value, expected_reason in cases:
            with self.subTest(kind=kind, field=field), tempfile.TemporaryDirectory() as temporary:
                temporal = {
                    "aggregate_as_of": "2026-08-11T00:00:00Z",
                    "observed_at": "2026-08-11T00:00:01Z" if kind == "task_aggregate" else None,
                    "window_start": "2026-08-10T00:00:00Z" if kind in {"rolling_count", "rolling_time"} else None,
                    "window_end": "2026-08-11T00:00:00Z" if kind in {"rolling_count", "rolling_time", "cumulative"} else None,
                }
                objects = scoped_pair(kind, temporal)
                right = objects["observations"][1]
                right["temporal"][field] = changed_value
                core = FoundationQueryCore(self.make_snapshot(Path(temporary), objects))
                comparison = core.models_compare(["synthetic-labs/reasoner-1", "synthetic-labs/compact-2"])["data"]["observation_comparison"]
                row = comparison["aligned"][0]
                self.assertEqual("NOT_COMPARABLE", comparison["status"])
                self.assertEqual("NOT_COMPARABLE", row["status"])
                self.assertEqual([expected_reason], row["reason_codes"])
                self.assertEqual(changed_value, row["evidence"]["synthetic-labs/compact-2"][0]["temporal"][field])

    def test_temp3_point_field_roles_do_not_collapse_equal_clock_text(self) -> None:
        temporal = {
            "aggregate_as_of": "2026-08-11T00:00:00Z",
            "observed_at": None,
            "window_start": None,
            "window_end": None,
        }
        objects = scoped_pair("single", temporal)
        objects["observations"][1]["temporal"] = {
            "aggregate_as_of": None,
            "observed_at": "2026-08-11T00:00:00Z",
            "window_start": None,
            "window_end": None,
        }
        with tempfile.TemporaryDirectory() as temporary:
            core = FoundationQueryCore(self.make_snapshot(Path(temporary), objects))
            comparison = core.models_compare(["synthetic-labs/reasoner-1", "synthetic-labs/compact-2"])["data"]["observation_comparison"]
            self.assertEqual("NOT_COMPARABLE", comparison["status"])
            self.assertEqual(["TEMPORAL_BASIS_UNKNOWN"], comparison["aligned"][0]["reason_codes"])

    def test_temp3_source_defined_scope_requires_same_source_identity(self) -> None:
        temporal = {
            "aggregate_as_of": "2026-08-11T00:00:00Z",
            "observed_at": None,
            "window_start": None,
            "window_end": None,
        }
        objects = scoped_pair("source_defined", temporal, source="source-a")
        objects["observations"][1]["source"] = "source-b"
        with tempfile.TemporaryDirectory() as temporary:
            core = FoundationQueryCore(self.make_snapshot(Path(temporary), objects))
            comparison = core.models_compare(["synthetic-labs/reasoner-1", "synthetic-labs/compact-2"])["data"]["observation_comparison"]
            self.assertEqual("NOT_COMPARABLE", comparison["status"])
            self.assertEqual(["TEMPORAL_SCOPE_MISMATCH"], comparison["aligned"][0]["reason_codes"])

    def test_temp3_unknown_required_basis_never_uses_fetched_at(self) -> None:
        cases = (
            ("single", "aggregate_as_of"),
            ("rolling_count", "window_start"),
            ("rolling_time", "window_end"),
            ("cumulative", "aggregate_as_of"),
            ("task_aggregate", "aggregate_as_of"),
            ("benchmark_aggregate", "aggregate_as_of"),
            ("source_defined", "aggregate_as_of"),
        )
        for kind, field in cases:
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as temporary:
                temporal = {
                    "aggregate_as_of": "2026-08-11T00:00:00Z",
                    "observed_at": "2026-08-11T00:00:01Z" if kind in {"single", "task_aggregate"} else None,
                    "window_start": "2026-08-10T00:00:00Z" if kind in {"rolling_count", "rolling_time"} else None,
                    "window_end": "2026-08-11T00:00:00Z" if kind in {"rolling_count", "rolling_time", "cumulative"} else None,
                }
                objects = scoped_pair(kind, temporal)
                right = objects["observations"][1]
                right["temporal"][field] = None
                right["as_of"] = "2026-08-11T00:00:00Z"
                before = FoundationQueryCore(self.make_snapshot(Path(temporary) / "before", copy.deepcopy(objects)))
                before_result = before.models_compare(["synthetic-labs/reasoner-1", "synthetic-labs/compact-2"])["data"]["observation_comparison"]
                right["fetched_at"] = "2026-08-11T00:00:00Z"
                after = FoundationQueryCore(self.make_snapshot(Path(temporary) / "after", objects))
                after_result = after.models_compare(["synthetic-labs/reasoner-1", "synthetic-labs/compact-2"])["data"]["observation_comparison"]
                self.assertEqual("NOT_COMPARABLE", before_result["status"])
                self.assertEqual(["TEMPORAL_BASIS_UNKNOWN"], before_result["reason_codes"])
                self.assertEqual(before_result["status"], after_result["status"])
                self.assertEqual(before_result["reason_codes"], after_result["reason_codes"])

    def test_temp3_generated_at_never_rescues_unknown_basis(self) -> None:
        temporal = {
            "aggregate_as_of": None,
            "observed_at": None,
            "window_start": None,
            "window_end": None,
        }
        objects = scoped_pair("single", temporal)
        with tempfile.TemporaryDirectory() as temporary:
            first = FoundationQueryCore(self.make_snapshot(Path(temporary) / "first", copy.deepcopy(objects), generated_at="2026-08-12T00:00:00Z"))
            second = FoundationQueryCore(self.make_snapshot(Path(temporary) / "second", copy.deepcopy(objects), generated_at="2026-08-13T00:00:00Z"))
            first_comparison = first.models_compare(["synthetic-labs/reasoner-1", "synthetic-labs/compact-2"])["data"]["observation_comparison"]
            second_comparison = second.models_compare(["synthetic-labs/reasoner-1", "synthetic-labs/compact-2"])["data"]["observation_comparison"]
            self.assertEqual("NOT_COMPARABLE", first_comparison["status"])
            self.assertEqual(["TEMPORAL_BASIS_UNKNOWN"], first_comparison["reason_codes"])
            self.assertEqual(first_comparison, second_comparison)
            self.assertNotEqual(first.snapshot.snapshot_id, second.snapshot.snapshot_id)

    def test_temp3_rolling_and_cumulative_remain_distinct(self) -> None:
        rolling = scoped_pair(
            "rolling_count",
            {
                "aggregate_as_of": "2026-08-11T00:00:00Z",
                "observed_at": None,
                "window_start": "2026-08-10T00:00:00Z",
                "window_end": "2026-08-11T00:00:00Z",
            },
        )["observations"][0]
        cumulative = scoped_pair(
            "cumulative",
            {
                "aggregate_as_of": "2026-08-11T00:00:00Z",
                "observed_at": None,
                "window_start": None,
                "window_end": "2026-08-11T00:00:00Z",
            },
        )["observations"][1]
        with tempfile.TemporaryDirectory() as temporary:
            core = FoundationQueryCore(self.make_snapshot(Path(temporary), comparison_objects(rolling, cumulative)))
            comparison = core.models_compare(["synthetic-labs/reasoner-1", "synthetic-labs/compact-2"])["data"]["observation_comparison"]
            self.assertEqual("NOT_COMPARABLE", comparison["status"])
            self.assertTrue(comparison["aligned"])
            self.assertTrue(all(row["status"] == "NOT_COMPARABLE" for row in comparison["aligned"]))
            self.assertTrue(all("MISSING_ALIGNED_OBSERVATION" in row["reason_codes"] for row in comparison["aligned"]))

    def test_temp3_legacy_as_of_is_exact_and_not_enriched(self) -> None:
        matching = legacy_pair("2026-08-11T00:00:00Z", "2026-08-11T00:00:00Z")
        with tempfile.TemporaryDirectory() as temporary:
            core = FoundationQueryCore(self.make_snapshot(Path(temporary), matching))
            result = core.models_compare(["synthetic-labs/reasoner-1", "synthetic-labs/compact-2"])
            comparison = result["data"]["observation_comparison"]
            self.assertEqual("COMPARABLE", comparison["status"])
            self.assertEqual("1.1.0", comparison["aligned"][0]["evidence"]["synthetic-labs/reasoner-1"][0]["schema_version"])
            self.assertNotIn("temporal", comparison["aligned"][0]["evidence"]["synthetic-labs/reasoner-1"][0])

        mismatch = legacy_pair("2026-08-11T00:00:00Z", "2026-08-12T00:00:00Z")
        with tempfile.TemporaryDirectory() as temporary:
            core = FoundationQueryCore(self.make_snapshot(Path(temporary), mismatch))
            comparison = core.models_compare(["synthetic-labs/reasoner-1", "synthetic-labs/compact-2"])["data"]["observation_comparison"]
            self.assertEqual("NOT_COMPARABLE", comparison["status"])
            self.assertEqual(["TEMPORAL_MEASUREMENT_TIME_MISMATCH"], comparison["aligned"][0]["reason_codes"])

    def test_temp3_legacy_and_modern_evidence_are_not_silently_enriched(self) -> None:
        legacy = legacy_pair("2026-08-11T00:00:00Z", "2026-08-11T00:00:00Z")["observations"][0]
        modern = scoped_pair(
            "single",
            {
                "aggregate_as_of": "2026-08-11T00:00:00Z",
                "observed_at": None,
                "window_start": None,
                "window_end": None,
            },
        )["observations"][1]
        with tempfile.TemporaryDirectory() as temporary:
            core = FoundationQueryCore(self.make_snapshot(Path(temporary), comparison_objects(legacy, modern)))
            comparison = core.models_compare(["synthetic-labs/reasoner-1", "synthetic-labs/compact-2"])["data"]["observation_comparison"]
            self.assertEqual("NOT_COMPARABLE", comparison["status"])
            self.assertTrue(all("MISSING_ALIGNED_OBSERVATION" in row["reason_codes"] for row in comparison["aligned"]))

    def test_temp3_shared_core_cli_and_skill_forward_temporal_result(self) -> None:
        temporal = {
            "aggregate_as_of": "2026-08-11T00:00:00Z",
            "observed_at": "2026-08-11T00:00:01Z",
            "window_start": "2026-08-11T00:00:00Z",
            "window_end": "2026-08-11T00:00:01Z",
        }
        objects = scoped_pair("task_aggregate", temporal)
        objects["observations"][1]["temporal"]["aggregate_as_of"] = "2026-08-12T00:00:00Z"
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            snapshot = self.make_snapshot(root, objects)
            core = FoundationQueryCore(snapshot)
            expected = core.models_compare(["synthetic-labs/reasoner-1", "synthetic-labs/compact-2"])
            skill_result = FoundationSkill(core).handle({
                "operation": "models.compare",
                "arguments": {"model_keys": ["synthetic-labs/reasoner-1", "synthetic-labs/compact-2"]},
            })
            self.assertEqual(expected, skill_result)
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(
                    0,
                    cli_main([
                        "--snapshot-root", str(root), "--snapshot-id", snapshot.snapshot_id, "--json",
                        "models", "compare", "synthetic-labs/reasoner-1", "synthetic-labs/compact-2",
                    ]),
                )
            cli_result = json.loads(output.getvalue())
            self.assertEqual("OK", cli_result["status"])
            self.assertEqual(expected["data"]["observation_comparison"], cli_result["data"]["observation_comparison"])
            self.assertIn("TEMPORAL_MEASUREMENT_TIME_MISMATCH", cli_result["data"]["observation_comparison"]["reason_codes"])

    def test_temp3_comparable_replay_preserves_identity_evidence_and_no_intelligence(self) -> None:
        temporal = {
            "aggregate_as_of": "2026-08-11T00:00:00Z",
            "observed_at": "2026-08-11T00:00:01Z",
            "window_start": "2026-08-11T00:00:00Z",
            "window_end": "2026-08-11T00:00:01Z",
        }
        objects = scoped_pair("task_aggregate", temporal)
        with tempfile.TemporaryDirectory() as temporary:
            first = FoundationQueryCore(self.make_snapshot(Path(temporary) / "first", copy.deepcopy(objects)))
            second = FoundationQueryCore(self.make_snapshot(Path(temporary) / "second", copy.deepcopy(objects)))
            first_result = first.models_compare(["synthetic-labs/reasoner-1", "synthetic-labs/compact-2"])
            second_result = second.models_compare(["synthetic-labs/reasoner-1", "synthetic-labs/compact-2"])
            self.assertEqual(first.snapshot.snapshot_id, second.snapshot.snapshot_id)
            self.assertEqual(first.snapshot.content_digest, second.snapshot.content_digest)
            self.assertEqual(first_result, second_result)
            self.assertEqual("OK", first_result["status"])
            self.assertEqual("1.2.0", first_result["schema_version"])
            self.assertEqual("none", first_result["mapping_version"])
            self.assertEqual("FACTUAL_FIELDS_ONLY", first_result["data"]["comparison"])
            evidence = first_result["data"]["observation_comparison"]["aligned"][0]["evidence"]
            self.assertEqual(temporal, evidence["synthetic-labs/reasoner-1"][0]["temporal"])
            self.assertEqual("2026-08-11T00:01:00Z", evidence["synthetic-labs/reasoner-1"][0]["fetched_at"])
            for prohibited in ("winner", "rank", "score", "recommendation", "capability_evidence", "router", "task_fit"):
                self.assertNotIn(prohibited, first_result["data"])

    def test_cli_shorthands_explicit_snapshot_and_guards(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            snapshot = self.make_snapshot(root)
            for argv in (
                ["models"],
                ["model", "synthetic-labs/reasoner-1"],
                ["observations", "synthetic-labs/reasoner-1"],
                ["observations", "list", "--benchmark", "synthetic-task-benchmark"],
                ["observations", "--task", "task-001", "--harness", "synthetic-harness", "--since", "2026-08-11T00:00:00Z"],
                ["freshness"],
                ["snapshot", "freshness"],
                ["snapshot"],
            ):
                output = io.StringIO()
                with redirect_stdout(output):
                    self.assertEqual(0, cli_main(["--snapshot-root", str(root), "--snapshot-id", snapshot.snapshot_id, "--json", *argv]))
                self.assertEqual("OK", json.loads(output.getvalue())["status"])
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(0, cli_main(["--snapshot-root", str(root), "--json", "route", "repo-level-coding"]))
            self.assertEqual("UNSUPPORTED_FOUNDATION_OPERATION", json.loads(output.getvalue())["status"])

    def test_cli_process_status_separates_usage_errors_from_query_results(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.make_snapshot(root)

            def run(*arguments: str) -> tuple[int, str, str]:
                completed = subprocess.run(
                    [sys.executable, "-m", "src.foundation_cli", "--snapshot-root", str(root), *arguments],
                    cwd=PROJECT_ROOT, capture_output=True, text=True, check=False,
                )
                return completed.returncode, completed.stdout, completed.stderr

            for arguments in (("--json", "--unknown-flag"), ("--json", "models", "show"), ("--no-such-option",)):
                with self.subTest(usage_error=arguments):
                    code, stdout, _ = run(*arguments)
                    self.assertEqual(2, code)
                    self.assertIn("UNSUPPORTED_FOUNDATION_OPERATION", stdout)
            # Answers to a well-formed query keep status 0, including "no such
            # model" and the refusal of an operation Foundation does not offer.
            for arguments, status in (
                (("--json", "models", "list"), "OK"),
                (("--json", "models", "show", "no-such-vendor/no-such-model"), "MODEL_NOT_FOUND"),
                (("--json", "route", "repo-level-coding"), "UNSUPPORTED_FOUNDATION_OPERATION"),
            ):
                with self.subTest(query=arguments):
                    code, stdout, _ = run(*arguments)
                    self.assertEqual(0, code)
                    self.assertEqual(status, json.loads(stdout)["status"])

    def test_cli_selector_and_argument_failures_are_structured_and_strict(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            snapshot = self.make_snapshot(root)

            def run(*arguments: str) -> tuple[int, dict]:
                output = io.StringIO()
                with redirect_stdout(output):
                    code = cli_main(["--snapshot-root", str(root), "--snapshot-id", snapshot.snapshot_id, "--json", *arguments])
                return code, json.loads(output.getvalue())

            for arguments in (
                ("--unknown-flag",),
                ("models", "show"),
                ("models", "show", "synthetic-labs/reasoner-1", "extra"),
                ("models", "compare", "synthetic-labs/reasoner-1", "synthetic-labs/compact-2", "extra"),
            ):
                with self.subTest(arguments=arguments):
                    code, result = run(*arguments)
                    # The parser rejected the arguments: a structured body and
                    # a non-zero status, so a caller that only checks the
                    # status cannot take it for a query result.
                    self.assertEqual(CLI_USAGE_ERROR_EXIT_CODE, code)
                    self.assertEqual(2, code)
                    self.assertEqual("UNSUPPORTED_FOUNDATION_OPERATION", result["status"])
                    self.assertEqual("UNSUPPORTED_FOUNDATION_OPERATION", result["reason_code"])
                    self.assertIn("invalid CLI arguments", result["message"])

            code, result = run(
                "observations", "list", "--benchmark", "synthetic-task-benchmark", "--benchmark", "other",
            )
            self.assertEqual(0, code)
            self.assertEqual("UNSUPPORTED_FOUNDATION_OPERATION", result["status"])

            output = io.StringIO()
            with redirect_stdout(output):
                code = cli_main([
                    "--snapshot-root", str(root), "--snapshot-root", str(root), "--json", "models", "list",
                ])
            self.assertEqual(1, code)
            self.assertEqual("SNAPSHOT_INVALID", json.loads(output.getvalue())["status"])

            output = io.StringIO()
            with redirect_stdout(output):
                code = cli_main([
                    "--snapshot-root", str(root), "--snapshot-id", snapshot.snapshot_id,
                    "--snapshot-id", snapshot.snapshot_id, "--json", "models", "list",
                ])
            self.assertEqual(1, code)
            self.assertEqual("SNAPSHOT_INVALID", json.loads(output.getvalue())["status"])

            output = io.StringIO()
            with redirect_stdout(output):
                code = cli_main([
                    "--snapshot-root", str(root), "--snapshot-path", str(snapshot.root),
                    "--json", "models", "list",
                ])
            self.assertEqual(1, code)
            self.assertEqual("SNAPSHOT_INVALID", json.loads(output.getvalue())["status"])

    def test_cli_observation_shorthands_reject_unconsumed_arguments(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            snapshot = self.make_snapshot(root)

            for argv in (
                ["observations", "list", "unexpected-extra"],
                ["observations", "show", "obs-query-alpha-task", "--benchmark", "does-not-exist"],
                ["observations", "synthetic-labs/reasoner-1", "--model-key", "synthetic-labs/reasoner-1"],
                ["observations", "list", "--benchmark", "synthetic-task-benchmark", "--benchmark", "other"],
            ):
                output = io.StringIO()
                with redirect_stdout(output):
                    self.assertEqual(0, cli_main(["--snapshot-root", str(root), "--snapshot-id", snapshot.snapshot_id, "--json", *argv]))
                result = json.loads(output.getvalue())
                self.assertEqual("UNSUPPORTED_FOUNDATION_OPERATION", result["status"])
                self.assertNotIn("data", result)

            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(
                    0,
                    cli_main([
                        "--snapshot-root", str(root), "--snapshot-id", snapshot.snapshot_id, "--json",
                        "observations", "list", "--benchmark", "synthetic-task-benchmark",
                    ]),
                )
            result = json.loads(output.getvalue())
            self.assertEqual("OK", result["status"])
            self.assertEqual(
                {"obs-query-alpha-task", "obs-query-beta-task"},
                {item["obs_id"] for item in result["data"]["observations"]},
            )

            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(
                    0,
                    cli_main([
                        "--snapshot-root", str(root), "--snapshot-id", snapshot.snapshot_id, "--json",
                        "observations", "show", "obs-query-alpha-task",
                    ]),
                )
            result = json.loads(output.getvalue())
            self.assertEqual("OK", result["status"])
            self.assertEqual("obs-query-alpha-task", result["data"]["observation"]["obs_id"])

    def test_cli_prohibited_aliases_share_standard_guard(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            snapshot = self.make_snapshot(root)
            aliases = (
                "best", "rank", "recommend", "recommend-model", "task-fit", "assign-role",
                "route", "winner", "top-model", "strongest", "capability-score", "stack",
            )
            for alias in aliases:
                with self.subTest(alias=alias):
                    output = io.StringIO()
                    with redirect_stdout(output):
                        self.assertEqual(
                            0,
                            cli_main([
                                "--snapshot-root", str(root), "--snapshot-id", snapshot.snapshot_id, "--json",
                                alias, "repo-level-coding",
                            ]),
                        )
                    result = json.loads(output.getvalue())
                    self.assertEqual("UNSUPPORTED_FOUNDATION_OPERATION", result["status"])
                    self.assertEqual("UNSUPPORTED_FOUNDATION_OPERATION", result["reason_code"])
                    self.assertNotIn("data", result)

    def test_skill_forwards_new_query_operations_without_local_logic(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            skill = FoundationSkill(FoundationQueryCore(self.make_snapshot(Path(temporary))))
            self.assertEqual("OK", skill.handle({"operation": "freshness", "arguments": {}})["status"])
            pending = skill.handle({"operation": "pending_evidence.show", "arguments": {"pending_id": "pending-synthetic-001"}})
            self.assertEqual("PendingEvidence", pending["data"]["evidence_type"])
            self.assertEqual("OK", skill.handle({"operation": "snapshot.info", "arguments": {}})["status"])


if __name__ == "__main__":
    unittest.main()
