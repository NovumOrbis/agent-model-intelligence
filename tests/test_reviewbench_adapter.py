"""Synthetic RB-1 contract matrix; no real scores, contacts or network access."""

from __future__ import annotations

import copy
import hashlib
import json
import socket
import unittest
from pathlib import Path
from unittest.mock import patch

from src.contract_validation import LocalSchemaValidator, lint_execution_observation
from tools.reviewbench import (
    ADAPTER_VERSION, BENCHMARK_ID, CLASSIFIER_VERSION, EVAL_FIELDS, SOURCE_BLOBS,
    SOURCE_ID, UPSTREAM_COMMIT, UPSTREAM_REPOSITORY, UPSTREAM_TREE,
    EvalProvenanceError, ExactIdentityIndex, ReviewBenchError, SourceIdentity,
    normalize_reviewbench, serialize_artifact,
)


ROOT = Path(__file__).resolve().parents[1]
FETCHED_AT = "2026-10-07T04:00:00Z"
EXPECTED_LABELS = {
    "macro.grounded_precision", "macro.grounded_recall",
    "macro.augmented_precision", "macro.augmented_recall",
    "micro.grounded_precision", "micro.grounded_recall",
    "micro.augmented_precision", "micro.augmented_recall",
}


def json_bytes(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")


def canonical_record(key="openai/gpt-6.1-sol", surface_id="gpt-6.1-sol"):
    return {
        "schema_version": "1.2.0", "model_key": key,
        "display_name": "Synthetic canonical model", "vendor": "Synthetic vendor",
        "family": "synthetic", "record_state": "DISCOVERED", "aliases": [],
        "surfaces": [{
            "schema_version": "1.2.0", "surface_kind": "vendor_api", "surface": "api",
            "surface_id": surface_id, "label": "Synthetic API label", "availability": "unknown",
            "serving_route": None, "pricing": None, "context_tokens": None,
            "lifecycle": [], "provenance_ref": "prov-synthetic-canonical",
        }],
        "open_weights": False, "weight_view": None,
    }


def agent_manifest():
    # Contact data is synthetic, per the frozen schema, and must never survive
    # into canonical output or its private source metadata.
    return {
        "name": "synthetic-codex", "display_name": "Synthetic Codex reviewer",
        "provider": "Synthetic harness operator",
        "image": "ghcr.io/synthetic/reviewer@sha256:" + "a" * 64,
        "configuration": [
            {"key": "model", "value": "gpt-6.1-sol"},
            {"key": "effort", "value": "high"},
        ],
        "model_api_url": "https://api.example.invalid/v1", "pr_timeout_seconds": 900,
        "contact": "synthetic-reviewer@example.invalid", "contacts": ["synthetic-contact"],
        "secrets": {"env": ["SYNTHETIC_CREDENTIAL_ENV"], "files": ["/synthetic/credentials.json"]},
        "egress": ["egress.example.invalid"],
    }


def aggregate_result():
    # Complete MetricSet field inventory from the frozen scorer. Counters and
    # strata are deferred; only the four overall primitive ratios are emitted.
    metric_set = {
        "grounded_precision": 1.0, "grounded_recall": 0.5,
        "augmented_precision": 1.0, "augmented_recall": 2 / 3,
        "novel_tp_count": 1, "novel_tp_yield": 0.5,
        "candidate_count": 2, "golden_tp_count": 2, "matched_count": 1,
        "matched_tp_count": 1, "unmatched_count": 1, "unmatched_tp_count": 1,
        "unmatched_fp_count": 0, "golden_covered_count": 1,
    }
    stratified = {"overall": metric_set, "by_severity": {}, "by_category": {}}
    return {
        "macro": copy.deepcopy(stratified), "micro": copy.deepcopy(stratified), "pr_count": 1,
        "per_pr": [{"pr_key": "synthetic--repository--1", "metrics": copy.deepcopy(stratified)}],
        "eval_config": {
            "golden_hash": "1" * 64, "classifier_model": "synthetic/judge-choice",
            "classifier_prompt_hash": "2" * 64, "matcher_model": "synthetic/judge-choice",
            "matcher_prompt_hash": "3" * 64, "evaluated_prs_hash": "4" * 64,
        },
    }


class TestReviewBenchAdapter(unittest.TestCase):
    def setUp(self):
        # Every RB-1 test runs behind a network tripwire, including DNS and the
        # common urllib transport. No website or source acquisition is needed.
        for target in ("socket.socket.connect", "socket.create_connection", "socket.getaddrinfo", "urllib.request.urlopen"):
            patcher = patch(target, side_effect=AssertionError("RB-1 tests forbid network"))
            patcher.start()
            self.addCleanup(patcher.stop)
        self.manifest = agent_manifest()
        self.result = aggregate_result()
        self.records = [canonical_record()]

    def normalize(self, *, records=None, fetched_at=FETCHED_AT, source_identity=None):
        return normalize_reviewbench(
            json_bytes(self.result), json_bytes(self.manifest),
            ExactIdentityIndex(self.records if records is None else records),
            fetched_at=fetched_at, source_identity=source_identity or SourceIdentity(),
        )

    def assert_pending(self, artifact, resolution):
        self.assertEqual([], artifact.model_records)
        self.assertEqual([], artifact.observations)
        self.assertEqual(8, len(artifact.pending_evidence))
        self.assertEqual(resolution, artifact.source_metadata[SOURCE_ID]["resolution"])
        self.assertFalse(artifact.source_metadata[SOURCE_ID]["model_attribution_allowed"])
        self.assertIsNone(artifact.provenance[0]["resolved_to"])
        self.assertEqual(1, len(artifact.unresolved_identities))
        validator = LocalSchemaValidator()
        for pending in artifact.pending_evidence:
            self.assertEqual([], validator.validate(pending, "pending_evidence.schema.json"))
            self.assertNotIn("subject", pending)
            self.assertNotIn("model_key", pending)
            self.assertEqual(SOURCE_ID, pending["source_id"])

    def test_rb1_t01_frozen_source_identity(self):
        self.assertEqual("review-bench/ReviewBench", UPSTREAM_REPOSITORY)
        self.assertEqual("ceb0794a3768da6ef4a56e5311dfb4afd29e5dee", UPSTREAM_COMMIT)
        self.assertEqual("d7f1349aaccf9c170d9c5fcfb3e8da7acfb73fe1", UPSTREAM_TREE)
        self.assertEqual("rb1-reviewbench-private-adapter-1.0.0", ADAPTER_VERSION)
        self.assertEqual("reviewbench", SOURCE_ID)
        self.assertEqual("reviewbench", BENCHMARK_ID)
        self.assertEqual("3.0.0", CLASSIFIER_VERSION)
        self.assertEqual("17c2226d10a094e3e4bfafa3226950f29a540505", SOURCE_BLOBS["scripts/classifier/prompts.ts"])
        for identity in (
            SourceIdentity(commit="e1cb1a0dad8105ebea45caa00c194eaf2d2e7b5d"),
            SourceIdentity(commit="main"), SourceIdentity(tree="0" * 40),
            SourceIdentity(repository="other/ReviewBench"),
        ):
            with self.subTest(identity=identity), self.assertRaises(ReviewBenchError):
                self.normalize(source_identity=identity)

    def test_rb1_t02_valid_aggregate_schema_1_2(self):
        artifact = self.normalize()
        self.assertEqual(8, len(artifact.observations))
        self.assertEqual([], artifact.model_records)
        self.assertEqual([], artifact.pending_evidence)
        validator = LocalSchemaValidator()
        for obs in artifact.observations:
            self.assertEqual("1.2.0", obs["schema_version"])
            self.assertEqual([], validator.validate(obs, "observation.schema.json"))
            self.assertEqual([], lint_execution_observation(obs))
            self.assertEqual("benchmark_aggregate", obs["aggregation"]["kind"])
            self.assertEqual(1, obs["aggregation"]["population_n"])
            self.assertIsNone(obs["subject"]["release"])
            self.assertIsNone(obs["subject"]["surface_ref"])
            self.assertIsNone(obs["task_ref"])
            self.assertIsNone(obs["invocation_profile"]["provider_ref"])
        self.assertEqual([], validator.validate(artifact.provenance[0], "provenance.schema.json"))

    def test_rb1_t03_exact_unique_existing_surface_no_manual_alias(self):
        before = copy.deepcopy(self.records)
        artifact = self.normalize()
        self.assertEqual("EXACT_UNIQUE", artifact.source_metadata[SOURCE_ID]["resolution"])
        self.assertEqual({"openai/gpt-6.1-sol"}, {o["subject"]["model_key"] for o in artifact.observations})
        self.assertTrue(all(o["subject"]["identity_confidence"] == "HIGH" for o in artifact.observations))
        self.assertEqual(before, self.records)
        self.assertEqual([], self.records[0]["aliases"])

    def test_rb1_t04_unknown_is_pending(self):
        self.manifest["configuration"][0]["value"] = "unknown-model-x"
        self.assert_pending(self.normalize(), "NO_MATCH")

    def test_rb1_t05_ambiguous_exact_identity(self):
        self.records.append(canonical_record("another/model"))
        artifact = self.normalize()
        self.assert_pending(artifact, "AMBIGUOUS_IDENTITY")
        self.assertEqual("partial", artifact.source_status[SOURCE_ID])
        self.assertEqual(serialize_artifact(artifact), serialize_artifact(self.normalize(records=list(reversed(self.records)))))

    def test_rb1_t06_case_mismatch(self):
        self.records[0]["surfaces"][0]["surface_id"] = "GPT-6.1-Sol"
        self.assert_pending(self.normalize(), "NO_MATCH")

    def test_rb1_t07_no_provider_prefix_construction(self):
        self.records[0]["surfaces"][0]["surface_id"] = None
        self.records[0]["display_name"] = "gpt-6.1-sol"
        self.manifest["provider"] = "OpenAI"
        self.assert_pending(self.normalize(), "NO_MATCH")

    def test_rb1_t08_missing_exact_model_configuration(self):
        for key in (None, "Model", "MODEL", "model_name"):
            with self.subTest(key=key):
                self.manifest = agent_manifest()
                if key is None:
                    self.manifest["configuration"].pop(0)
                else:
                    self.manifest["configuration"][0]["key"] = key
                self.assert_pending(self.normalize(), "MODEL_CONFIG_NOT_SINGLE")

    def test_rb1_t09_multiple_exact_model_configurations(self):
        for second in ("gpt-6.1-sol", "other-model"):
            with self.subTest(second=second):
                self.manifest["configuration"] = [{"key": "model", "value": v} for v in ("gpt-6.1-sol", second)]
                self.assert_pending(self.normalize(), "MODEL_CONFIG_NOT_SINGLE")

    def test_rb1_t10_mutable_or_missing_image(self):
        for image in (None, "ghcr.io/synthetic/reviewer:latest", "ghcr.io/synthetic/reviewer@sha256:abc", "other.io/reviewer@sha256:" + "a" * 64):
            with self.subTest(image=image):
                self.manifest["image"] = image
                self.assert_pending(self.normalize(), "IMAGE_NOT_DIGEST_PINNED")

    def test_rb1_t11_harness_image_effort_each_change_identity(self):
        baseline = {o["obs_id"] for o in self.normalize().observations}
        for field in ("name", "image", "effort"):
            with self.subTest(field=field):
                self.manifest = agent_manifest()
                if field == "name":
                    self.manifest["name"] = "other-reviewer"
                elif field == "image":
                    self.manifest["image"] = "ghcr.io/synthetic/reviewer@sha256:" + "b" * 64
                else:
                    self.manifest["configuration"][1]["value"] = "ultra"
                artifact = self.normalize()
                self.assertTrue(baseline.isdisjoint({o["obs_id"] for o in artifact.observations}))
                for obs in artifact.observations:
                    self.assertEqual("reviewbench-agent:" + self.manifest["name"], obs["harness_ref"]["harness_id"])
                    self.assertEqual(self.manifest["image"].split("@")[1], obs["harness_ref"]["harness_version"])
                self.assertEqual(self.manifest["image"], artifact.source_metadata[SOURCE_ID]["image"])

    def test_rb1_t12_only_eight_primitives_no_f1_or_deferred(self):
        self.result["micro"]["overall"]["grounded_precision"] = 0.25
        self.result["macro"]["overall"]["f1"] = 0.9
        self.result["candidate_usage"] = {"cost": 123, "latency": 45}
        self.result["macro"]["by_severity"] = {"high": {"grounded_precision": 0.7}}
        artifact = self.normalize()
        observations = {o["metric"]["source_label"]: o for o in artifact.observations}
        self.assertEqual(EXPECTED_LABELS, set(observations))
        self.assertEqual(0.25, observations["micro.grounded_precision"]["metric"]["value"])
        self.assertEqual(1.0, observations["macro.grounded_precision"]["metric"]["value"])
        for obs in observations.values():
            self.assertEqual("source_defined", obs["metric"]["kind"])
            self.assertEqual("ratio", obs["metric"]["unit"])
        encoded = serialize_artifact(artifact)
        for field in (b'"f1"', b'"by_severity"', b'"by_category"', b'"candidate_usage"', b'"novel_tp_count"', b'"per_pr"'):
            self.assertNotIn(field, encoded)

    def test_rb1_t13_null_is_omitted_zero_is_preserved(self):
        self.result["macro"]["overall"]["grounded_precision"] = None
        self.result["micro"]["overall"]["grounded_precision"] = 0
        artifact = self.normalize()
        self.assertEqual(7, len(artifact.observations))
        metrics = {o["metric"]["source_label"]: o["metric"]["value"] for o in artifact.observations}
        self.assertNotIn("macro.grounded_precision", metrics)
        self.assertEqual(0, metrics["micro.grounded_precision"])
        self.assertEqual(1, artifact.source_metadata[SOURCE_ID]["omitted_null_metric_count"])
        self.assertEqual(7, len(self.normalize(records=[]).pending_evidence))

    def test_rb1_t14_invalid_metric_ranges_and_types_fail(self):
        for value in (-0.01, 1.01, True, "0.5", float("nan"), float("inf"), [], {}):
            with self.subTest(value=value), self.assertRaises(ReviewBenchError):
                self.result["micro"]["overall"]["grounded_recall"] = value
                self.normalize()

    def test_rb1_t15_all_evaluator_provenance_required(self):
        for key in EVAL_FIELDS:
            for value in (None, "", 123):
                with self.subTest(key=key, value=value), self.assertRaises(EvalProvenanceError):
                    self.result = aggregate_result()
                    self.result["eval_config"][key] = value
                    self.normalize()
            with self.subTest(missing=key), self.assertRaises(EvalProvenanceError):
                self.result = aggregate_result()
                del self.result["eval_config"][key]
                self.normalize()
        del self.result["eval_config"]
        with self.assertRaises(EvalProvenanceError) as caught:
            self.normalize()
        self.assertEqual("REVIEWBENCH_EVAL_PROVENANCE_INCOMPLETE", caught.exception.code)

    def test_rb1_t16_source_time_remains_null(self):
        artifact = self.normalize()
        for obs in artifact.observations:
            self.assertIsNone(obs["as_of"])
            self.assertTrue(all(v is None for v in obs["temporal"].values()))
            self.assertEqual(FETCHED_AT, obs["fetched_at"])
        self.assertIsNone(artifact.provenance[0]["as_of"])
        self.assertEqual(FETCHED_AT, artifact.provenance[0]["fetched_at"])

    def test_rb1_t17_private_and_canonical_output_exclude_personal_credentials(self):
        self.manifest["configuration"].append({"key": "credential_path", "value": "/synthetic/extra-secret.json"})
        self.manifest["configuration"][0]["display_value"] = "display-person@example.invalid"
        self.manifest["notes"] = "notes-person@example.invalid"
        for records in (self.records, []):
            encoded = serialize_artifact(self.normalize(records=records)).decode("utf-8")
            for excluded in (
                self.manifest["contact"], *self.manifest["contacts"], *self.manifest["secrets"]["env"],
                *self.manifest["secrets"]["files"], *self.manifest["egress"], self.manifest["model_api_url"],
                self.manifest["provider"], "/synthetic/extra-secret.json", "display-person@example.invalid",
                self.manifest["notes"], '"contact"', '"contacts"', '"secrets"', '"egress"',
            ):
                self.assertNotIn(excluded, encoded)

    def test_rb1_t18_network_blocked(self):
        with self.assertRaises(AssertionError):
            socket.create_connection(("review-bench.ai", 443))
        self.assertEqual(8, len(self.normalize().observations))

    def test_rb1_t19_byte_deterministic_replay(self):
        first, second = self.normalize(), self.normalize()
        self.assertEqual(serialize_artifact(first), serialize_artifact(second))
        self.assertEqual(first.content_digest(), second.content_digest())
        self.assertEqual(8, len({o["obs_id"] for o in first.observations}))

    def test_rb1_t20_public_isolation_during_normalization(self):
        protected = ["public", "policy", "reference", ".github/workflows"]
        def snapshot():
            return {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
                    for directory in protected for p in (ROOT / directory).rglob("*") if p.is_file()}
        before = snapshot()
        artifact = self.normalize()
        self.assertEqual(before, snapshot())
        self.assertFalse(artifact.source_metadata[SOURCE_ID]["publication"])
        self.assertEqual("unknown", artifact.provenance[0]["rights_ref"])

    def test_evaluator_values_and_all_raw_digests_preserved(self):
        artifact = self.normalize()
        metadata = artifact.source_metadata[SOURCE_ID]
        self.assertEqual(self.result["eval_config"], metadata["eval_config"])
        self.assertEqual("sha256:" + hashlib.sha256(json_bytes(self.result)).hexdigest(), metadata["result_sha256"])
        self.assertEqual("sha256:" + hashlib.sha256(json_bytes(self.manifest)).hexdigest(), metadata["agent_manifest_sha256"])
        self.assertEqual(metadata["result_sha256"], artifact.provenance[0]["payload_sha256"])
        baseline = {o["obs_id"] for o in artifact.observations}
        self.result["eval_config"]["classifier_model"] = "another/judge"
        self.assertTrue(baseline.isdisjoint({o["obs_id"] for o in self.normalize().observations}))

    def test_import_is_explicitly_caller_bound(self):
        artifact = self.normalize()
        metadata = artifact.source_metadata[SOURCE_ID]
        self.assertEqual("PRIVATE_CALLER_BOUND", metadata["result_binding_strength"])
        self.assertFalse(metadata["official_leaderboard_result"])
        self.assertIn("no official leaderboard attestation", artifact.observations[0]["attribution"])
        self.assertIsNone(artifact.provenance[0]["endpoint"])

    def test_effort_exact_keys_and_conflicting_labels(self):
        for key in ("reasoning", "effort", "Reasoning", "reasoning_effort"):
            with self.subTest(key=key):
                self.manifest["configuration"][1] = {"key": key, "value": "Exact-Source-Label"}
                effort = self.normalize().observations[0]["invocation_profile"]["effort_label"]
                self.assertEqual("Exact-Source-Label" if key in {"reasoning", "effort"} else None, effort)
        self.manifest["configuration"] = [{"key": "model", "value": "gpt-6.1-sol"}]
        self.assertIsNone(self.normalize().observations[0]["invocation_profile"]["effort_label"])
        self.manifest["configuration"] += [{"key": "reasoning", "value": "high"}, {"key": "effort", "value": "low"}]
        self.assertIsNone(self.normalize().observations[0]["invocation_profile"]["effort_label"])

    def test_heuristic_alias_and_labels_never_resolve(self):
        self.records[0]["surfaces"][0]["surface_id"] = None
        self.records[0]["surfaces"][0]["label"] = "gpt-6.1-sol"
        self.records[0]["aliases"] = [{"id": "gpt-6.1-sol", "source": "synthetic", "mapping_basis": "heuristic", "confidence": "HIGH"}]
        self.assert_pending(self.normalize(), "NO_MATCH")
        self.records[0]["aliases"][0].update(mapping_basis="exact_id", confidence="LOW")
        self.assert_pending(self.normalize(), "NO_MATCH")

    def test_existing_exact_alias_and_literal_model_key(self):
        self.records[0]["surfaces"][0]["surface_id"] = None
        self.records[0]["aliases"] = [{"id": "gpt-6.1-sol", "source": "vendor-catalog", "mapping_basis": "exact_id", "confidence": "HIGH"}]
        self.assertEqual(8, len(self.normalize().observations))
        self.records[0]["aliases"] = []
        self.manifest["configuration"][0]["value"] = "openai/gpt-6.1-sol"
        self.assertEqual(8, len(self.normalize().observations))

    def test_no_semantic_character_transformation(self):
        for label in (" gpt-6.1-sol", "gpt-6.1-sol ", "gpt-6.1", "gpt-6.1-sol-extra", "gpt-6.1-s\u043el", "gpt-6.1-sol\u200b"):
            with self.subTest(label=label):
                self.manifest["configuration"][0]["value"] = label
                self.assert_pending(self.normalize(), "NO_MATCH")

    def test_canonical_release_preserved_without_route_invention(self):
        self.records[0]["release"] = {"tag": "synthetic-r1", "basis": "vendor_disclosed"}
        obs = self.normalize().observations[0]
        self.assertEqual("synthetic-r1", obs["subject"]["release"])
        self.assertIsNone(obs["subject"]["surface_ref"])
        self.assertIsNone(obs["invocation_profile"]["provider_ref"])

    def test_existing_auto_onboarded_model_schema_1_3(self):
        self.records[0].update(schema_version="1.3.0", family=None, open_weights=None)
        before = copy.deepcopy(self.records)
        artifact = self.normalize()
        self.assertEqual(8, len(artifact.observations))
        self.assertEqual("openai/gpt-6.1-sol", artifact.observations[0]["subject"]["model_key"])
        self.assertEqual("1.2.0", artifact.observations[0]["schema_version"])
        self.assertEqual(before, self.records)

    def test_invalid_canonical_registry_rejected(self):
        for field in ("model_key", "surfaces", "aliases"):
            with self.subTest(field=field), self.assertRaises(ReviewBenchError):
                record = canonical_record()
                del record[field]
                self.normalize(records=[record])

    def test_no_name_based_ensemble_heuristics(self):
        self.manifest["name"] = "opaque-ensemble"
        self.manifest["display_name"] = "Opaque multi-model branding"
        self.assertEqual(8, len(self.normalize().observations))
        # This permits only the source-declared single-model attribution; it
        # makes no claim to prove what the container actually ran.

    def test_duplicate_json_keys_rejected(self):
        index = ExactIdentityIndex(self.records)
        for result, manifest in (
            (b'{"pr_count":1,"pr_count":2}', json_bytes(self.manifest)),
            (json_bytes(self.result), b'{"name":"a1","name":"b2"}'),
        ):
            with self.subTest(result=result[:20]), self.assertRaises(ReviewBenchError):
                normalize_reviewbench(result, manifest, index, fetched_at=FETCHED_AT, source_identity=SourceIdentity())

    def test_invalid_fetched_at_rejected(self):
        for value in (None, "", "2026-10-07", "2026-10-07T01:00:00", "not-a-time"):
            with self.subTest(value=value), self.assertRaises(ReviewBenchError):
                self.normalize(fetched_at=value)

    def test_invalid_eval_hash_rejected(self):
        for value in ("not-a-hash", "A" * 64, "sha256:" + "a" * 64):
            with self.subTest(value=value), self.assertRaises(EvalProvenanceError):
                self.result["eval_config"]["golden_hash"] = value
                self.normalize()

    def test_invalid_source_shapes_fail_closed(self):
        for field, value in (("pr_count", True), ("pr_count", -1), ("pr_count", 1.5), ("macro", []), ("micro", {})):
            with self.subTest(field=field, value=value), self.assertRaises(ReviewBenchError):
                self.result = aggregate_result()
                self.result[field] = value
                self.normalize()
        self.result = aggregate_result()
        del self.result["macro"]["overall"]["grounded_precision"]
        with self.assertRaises(ReviewBenchError):
            self.normalize()

    def test_all_null_empty_run_retained_only_as_metadata(self):
        self.result["pr_count"] = 0
        self.result["per_pr"] = []
        for average in ("macro", "micro"):
            for key in ("grounded_precision", "grounded_recall", "augmented_precision", "augmented_recall"):
                self.result[average]["overall"][key] = None
        artifact = self.normalize()
        self.assertEqual([], artifact.observations)
        self.assertEqual(8, artifact.source_metadata[SOURCE_ID]["omitted_null_metric_count"])
        self.result["macro"]["overall"]["grounded_precision"] = 0
        with self.assertRaises(ReviewBenchError):
            self.normalize()

    def test_invalid_manifest_fields(self):
        for field, value in (("name", "Bad Name"), ("configuration", {}), ("configuration", [{"key": "model"}]), ("configuration", [{"key": "model", "value": 3}]), ("image", 123)):
            with self.subTest(field=field, value=value), self.assertRaises(ReviewBenchError):
                self.manifest = agent_manifest()
                self.manifest[field] = value
                self.normalize()

    def test_exact_registry_deduplicates_same_identity_and_rejects_conflict(self):
        self.records.append(copy.deepcopy(self.records[0]))
        self.assertEqual(8, len(self.normalize().observations))
        self.records[1]["release"] = {"tag": "different", "basis": "first_seen"}
        with self.assertRaises(ReviewBenchError):
            self.normalize()

    def test_raw_byte_digest_is_not_parsed_object_digest(self):
        index = ExactIdentityIndex(self.records)
        raw = json_bytes(self.result)
        altered_raw = raw + b"\n"
        first = normalize_reviewbench(raw, json_bytes(self.manifest), index, fetched_at=FETCHED_AT, source_identity=SourceIdentity())
        second = normalize_reviewbench(altered_raw, json_bytes(self.manifest), index, fetched_at=FETCHED_AT, source_identity=SourceIdentity())
        self.assertNotEqual(first.provenance[0]["payload_sha256"], second.provenance[0]["payload_sha256"])
        self.assertEqual(first.observations[0]["metric"], second.observations[0]["metric"])


if __name__ == "__main__":
    unittest.main()
