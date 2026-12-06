"""RB-2 private multi-run source integrity tests; network-free, no real scores."""
from __future__ import annotations

import hashlib
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
import tools
from unittest.mock import patch

from tools import reviewbench_batch as rb2


def raw(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False).encode("utf-8")


def fixtures():
    sample = {
        "name": "synthetic-reviewer", "display_name": "Synthetic Reviewer",
        "image": "ghcr.io/synthetic/reviewer@sha256:" + "a" * 64,
        "contact": "PII-NEVER-PERSIST@example.invalid", "contacts": ["synthetic-owner"],
        "model_api_url": "https://api.example.invalid/v1",
        "configuration": [{"key": "model", "value": "gpt-6.1-sol"}, {"key": "effort", "value": "high"}],
        "secrets": {"env": ["NEVER_PERSIST_SECRET_ENV"], "files": ["/never/persist/secret"]},
        "notes": "NEVER_PERSIST_PRIVATE_NOTES",
    }
    def metric_set(gp, gr, ap, ar):
        return {"grounded_precision": gp, "grounded_recall": gr, "augmented_precision": ap, "augmented_recall": ar}
    one = metric_set(1, 0.5, 1, 2 / 3)
    two = metric_set(0, 0.25, 0.5, 0.5)
    def pr(key, metric):
        return {"pr_key": key, "metrics": {"overall": metric, "by_severity": {}, "by_category": {}}}
    keys = ["repo--1", "repo--2"]
    metric_macro = {k: (one[k] + two[k]) / 2 for k in rb2.METRICS}
    result = {
        "macro": {"overall": metric_macro}, "micro": {"overall": metric_set(0.7, 0.6, 0.8, 0.4)},
        "pr_count": 2,
        "per_pr": [pr(keys[0], one), pr(keys[1], two)],
        "eval_config": {
            "golden_hash": "1" * 64, "classifier_model": "synthetic-judge",
            "classifier_prompt_hash": "2" * 64, "matcher_model": "synthetic-judge",
            "matcher_prompt_hash": "3" * 64,
            "evaluated_prs_hash": hashlib.sha256("\n".join(sorted(keys)).encode()).hexdigest(),
        },
    }
    return result, sample, keys


class FakeRB1:
    ADAPTER_VERSION = rb2.RB1_ADAPTER_VERSION
    METRICS = rb2.METRICS
    EVAL_FIELDS = rb2.EVAL_FIELDS
    SOURCE_BLOBS = {"schema/agent-manifest.schema.json": rb2.MANIFEST_SCHEMA_BLOB}

    class SourceIdentity:
        repository = rb2.UPSTREAM_REPOSITORY
        commit = rb2.UPSTREAM_COMMIT
        tree = rb2.UPSTREAM_TREE

    @staticmethod
    def normalize_reviewbench(results_bytes, manifest_bytes, identity_index, *, fetched_at, source_identity):
        del manifest_bytes, identity_index, fetched_at, source_identity
        # Include no sensitive source bytes. This stub validates RB-2 mechanics,
        # not the existing RB-1 canonical schema/attribution contract.
        result = json.loads(results_bytes)
        obs_id = "obs-" + hashlib.sha256(results_bytes).hexdigest()[:20]
        return SimpleNamespace(obs_id=obs_id, count=result["pr_count"])

    @staticmethod
    def serialize_artifact(artifact):
        return raw({
            "observations": [{"obs_id": artifact.obs_id}], "pending_evidence": [],
            "provenance": [], "source_metadata": {"reviewbench": {"pr_count": artifact.count}},
        })


class TestPrivateReviewBenchBatch(unittest.TestCase):
    def setUp(self):
        for name in ("socket.create_connection", "socket.getaddrinfo", "urllib.request.urlopen"):
            stub = patch(name, side_effect=AssertionError("network forbidden"))
            stub.start()
            self.addCleanup(stub.stop)
        self.rb1_patch = patch.object(rb2, "_load_rb1", return_value=FakeRB1)
        self.rb1_patch.start()
        self.addCleanup(self.rb1_patch.stop)
        self.result, self.manifest, self.selected = fixtures()

    def run_obj(self, name="synthetic-round-1", selected=True, details=None):
        return rb2.LocalRun(
            run_key=name, results_bytes=raw(self.result), manifest_bytes=raw(self.manifest),
            fetched_at="2026-10-08T12:00:00Z",
            selected_pr_keys_bytes=raw(self.selected) if selected else None,
            details_bytes=details,
        )

    def normalize(self, runs=None):
        return json.loads(rb2.normalize_private_batch([self.run_obj()] if runs is None else runs, object()))

    def error(self, code, *, runs=None):
        with self.assertRaises(rb2.BatchValidationError) as context:
            self.normalize([self.run_obj()] if runs is None else runs)
        self.assertEqual(code, context.exception.code)

    def test_single_run_contains_per_record_digests_and_not_raw_inputs(self):
        doc = self.normalize()
        self.assertEqual(rb2.BATCH_SCHEMA, doc["schema_version"])
        self.assertFalse(doc["publication"])
        self.assertFalse(doc["leaderboard_attestation"])
        self.assertFalse(doc["model_identity_authority"])
        self.assertEqual("NONE_PER_RUN_ONLY", doc["batch_aggregation"])
        run = doc["runs"][0]
        self.assertEqual(1, len(run["record_bindings"]))
        self.assertEqual(run["source_binding"]["agent_manifest_sha256"], run["record_bindings"][0]["agent_manifest_sha256"])
        self.assertEqual("CALLER_LIST_HASH_AND_SUBSET_MATCH", run["source_binding"]["selected_pr_verification"])
        text = json.dumps(doc)
        for item in ("PII-NEVER-PERSIST", "NEVER_PERSIST_PRIVATE_NOTES", "NEVER_PERSIST_SECRET_ENV", "/never/persist/secret"):
            self.assertNotIn(item, text)

    def test_missing_selected_list_honestly_unverified(self):
        run = self.normalize([self.run_obj(selected=False)])["runs"][0]
        self.assertEqual("UNVERIFIED_NO_SELECTED_KEYS", run["source_binding"]["selected_pr_verification"])
        self.assertIsNone(run["source_binding"]["selected_pr_keys_sha256"])

    def test_details_are_digest_only(self):
        secret = b"SENSITIVE FINDING BODY / PRIVATE SOURCE"
        run = self.normalize([self.run_obj(details=secret)])["runs"][0]
        self.assertEqual(rb2._hash(secret), run["source_binding"]["details_sha256"])
        self.assertNotIn(secret.decode(), json.dumps(run))
        self.assertEqual("DIGEST_ONLY_NOT_VALIDATED", run["source_binding"]["details_binding"])

    def test_order_independent_multi_run_no_metric_merging(self):
        a = self.run_obj()
        self.result["per_pr"][0]["metrics"]["overall"]["grounded_precision"] = 0.8
        self.result["macro"]["overall"]["grounded_precision"] = 0.4
        b = self.run_obj(name="synthetic-round-2")
        direct = rb2.normalize_private_batch([b, a], object())
        reverse = rb2.normalize_private_batch([a, b], object())
        self.assertEqual(direct, reverse)
        self.assertEqual(["synthetic-round-1", "synthetic-round-2"], [x["run_key"] for x in json.loads(direct)["runs"]])
        self.assertEqual(2, json.loads(direct)["run_count"])
        self.assertEqual(1, len(json.loads(direct)["runs"][0]["artifact"]["observations"]))



    def test_rb1_source_identity_contract_drift_blocks_all_runs(self):
        broken = type("BrokenRB1", (FakeRB1,), {"ADAPTER_VERSION": "future-unreviewed-adapter"})
        with patch.object(rb2, "_load_rb1", return_value=broken):
            self.error("RB1_FROZEN_SOURCE_CONTRACT_DRIFT")
        broken_source = type("OtherSource", (), {"repository": "other/project", "commit": rb2.UPSTREAM_COMMIT, "tree": rb2.UPSTREAM_TREE})
        broken = type("BrokenRB1Source", (FakeRB1,), {"SourceIdentity": broken_source})
        with patch.object(rb2, "_load_rb1", return_value=broken):
            self.error("RB1_FROZEN_SOURCE_CONTRACT_DRIFT")

    def test_same_result_different_manifest_cannot_rebind_attribution(self):
        a = self.run_obj()
        self.manifest["name"] = "another-reviewer"
        b = self.run_obj(name="other-run")
        self.error("DUPLICATE_RESULT_BYTES", runs=[a, b])

    def test_unicode_pr_keys_rejected_to_preserve_js_sort_semantics(self):
        self.result["per_pr"][1]["pr_key"] = "repo--😀"
        self.error("PER_PR_KEY_INVALID")

    def test_nonfinite_exponent_in_deferred_field_rejected(self):
        run = self.run_obj()
        data = run.results_bytes[:-1] + b', "unused_score":1e999}'
        self.error("NONFINITE_JSON_TOKEN", runs=[rb2.LocalRun(run.run_key, data, run.manifest_bytes, run.fetched_at)])

    def test_bad_fetched_at_rejected_at_preflight(self):
        run = self.run_obj()
        self.error("FETCHED_AT_INVALID", runs=[rb2.LocalRun(run.run_key, run.results_bytes, run.manifest_bytes, "2026-10-08")])

    def test_manifest_untrusted_ghcr_domain_rejected(self):
        self.manifest["image"] = "ghcr.evil/synthetic/reviewer@sha256:" + "a" * 64
        self.error("MANIFEST_IDENTITY_INVALID")

    def test_api_url_controls_and_explicit_port_rejected(self):
        self.manifest["model_api_url"] = " https://api.example.invalid/v1"
        self.error("MANIFEST_API_URL_INVALID")
        self.manifest["model_api_url"] = "https://api.example.invalid:443/v1"
        self.error("MANIFEST_API_URL_INVALID")
        self.manifest["model_api_url"] = "https://api.123/v1"
        self.error("MANIFEST_API_URL_INVALID")

    def test_huge_integer_metric_rejected_without_overflow(self):
        self.result["per_pr"][0]["metrics"]["overall"]["grounded_recall"] = 10 ** 1000
        self.error("PER_PR_METRIC_INVALID")

    def test_run_key_collision(self):
        one = self.run_obj()
        self.error("RUN_KEY_COLLISION", runs=[one, one])

    def test_same_source_bytes_different_keys_cannot_double_count(self):
        self.error("DUPLICATE_RESULT_BYTES", runs=[self.run_obj(), self.run_obj(name="round-two")])

    def test_missing_or_bad_per_pr_count_is_rejected(self):
        self.result["pr_count"] = 1
        self.error("PR_COUNT_PER_PR_MISMATCH")
        self.result["pr_count"] = 0
        self.error("PR_COUNT_INVALID_FOR_REAL_RUN")
        self.result["pr_count"] = True
        self.error("PR_COUNT_INVALID_FOR_REAL_RUN")

    def test_duplicate_or_malformed_pr_key_is_rejected(self):
        self.result["per_pr"][1]["pr_key"] = self.result["per_pr"][0]["pr_key"]
        self.error("PER_PR_DUPLICATE_KEY")
        self.result["per_pr"][1]["pr_key"] = "bad\nkey"
        self.error("PER_PR_KEY_INVALID")

    def test_invalid_per_pr_metrics_fail_closed(self):
        self.result["per_pr"][0]["metrics"]["overall"]["grounded_recall"] = True
        self.error("PER_PR_METRIC_INVALID")
        self.result["per_pr"][0]["metrics"]["overall"]["grounded_recall"] = 100
        self.error("PER_PR_METRIC_INVALID")

    def test_macro_cross_validation_rejects_score_tamper(self):
        self.result["macro"]["overall"]["grounded_precision"] = 0.7
        self.error("MACRO_PER_PR_MISMATCH")

    def test_null_macro_is_not_zero(self):
        for row in self.result["per_pr"]:
            row["metrics"]["overall"]["grounded_precision"] = None
        self.result["macro"]["overall"]["grounded_precision"] = 0.0
        self.error("MACRO_PER_PR_MISMATCH")
        self.result["macro"]["overall"]["grounded_precision"] = None
        self.assertEqual(1, self.normalize()["run_count"])

    def test_selected_keys_hash_is_source_algorithm_not_per_pr_hash(self):
        self.selected.insert(0, "repo--not-scored")
        self.result["eval_config"]["evaluated_prs_hash"] = hashlib.sha256("\n".join(sorted(self.selected)).encode()).hexdigest()
        obj = self.normalize()
        self.assertEqual(3, obj["runs"][0]["source_binding"]["selected_pr_key_count"])
        # This is legal: selected-key set may exceed successful scored PR set.

    def test_evaluated_prs_hash_mismatch(self):
        self.result["eval_config"]["evaluated_prs_hash"] = "f" * 64
        self.error("EVALUATED_PRS_HASH_MISMATCH")

    def test_scored_key_must_belong_to_selected_set(self):
        self.selected = ["repo--1"]
        self.error("SCORED_PR_NOT_SELECTED")

    def test_duplicate_or_invalid_selected_keys(self):
        self.selected.append(self.selected[0])
        self.error("SELECTED_KEYS_INVALID")


    def test_sensitive_source_labels_are_rejected_before_projection(self):
        self.manifest["configuration"][0]["value"] = "someone@example.invalid"
        self.error("MANIFEST_ATTRIBUTION_LABEL_INVALID")
        self.manifest["configuration"][0]["value"] = "gpt-6.1-sol"
        self.result["eval_config"]["classifier_model"] = "judge-secret@example.invalid"
        self.error("EVALUATOR_LABEL_INVALID")

    def test_manifest_unknown_fields_and_invalid_contact(self):
        self.manifest["unknown_source"] = "not safe"
        self.error("MANIFEST_FIELDS_INVALID")
        del self.manifest["unknown_source"]
        self.manifest["contacts"] = []
        self.error("MANIFEST_CONTACT_SHAPE_INVALID")

    def test_manifest_rejects_unpinned_image_and_credentials(self):
        self.manifest["image"] = "ghcr.io/synthetic/reviewer:latest"
        self.error("MANIFEST_IDENTITY_INVALID")
        self.manifest["image"] = "ghcr.io/synthetic/reviewer@sha256:" + "a" * 64
        self.manifest["credentials"] = "DO_NOT_STORE"
        self.error("MANIFEST_FIELDS_INVALID")

    def test_manifest_rejects_config_env_collisions(self):
        self.manifest["configuration"].append({"key": "MODEL", "value": "different"})
        self.error("MANIFEST_CONFIG_COLLISION")

    def test_manifest_rejects_bad_egress_and_api_url(self):
        self.manifest["egress"] = ["localhost"]
        self.error("MANIFEST_EGRESS_INVALID")
        self.manifest["egress"] = ["api.example.invalid"]
        self.manifest["model_api_url"] = "https://user:pass@api.example.invalid/v1"
        self.error("MANIFEST_API_URL_INVALID")

    def test_duplicate_json_keys_and_nan_fail_closed(self):
        item = self.run_obj()
        one = rb2.LocalRun(item.run_key, b'{"pr_count":1,"pr_count":2}', item.manifest_bytes, item.fetched_at)
        self.error("DUPLICATE_JSON_KEY", runs=[one])
        other = rb2.LocalRun(item.run_key, b'{"score":NaN}', item.manifest_bytes, item.fetched_at)
        self.error("NONFINITE_JSON_TOKEN", runs=[other])

    def test_malformed_json_and_nonbytes_fail_closed(self):
        item = self.run_obj()
        self.error("RESULTS_JSON_INVALID", runs=[rb2.LocalRun(item.run_key, "{}", item.manifest_bytes, item.fetched_at)])
        self.error("RESULTS_JSON_INVALID", runs=[rb2.LocalRun(item.run_key, b"\xff", item.manifest_bytes, item.fetched_at)])

    def test_invalid_run_keys_and_input_bounds(self):
        self.error("RUN_KEY_INVALID", runs=[self.run_obj(name="Bad / key")])
        self.error("BATCH_SIZE_INVALID", runs=[])
        self.error("BATCH_SIZE_INVALID", runs=[self.run_obj()] * (rb2.RUN_LIMIT + 1))

    def test_hashes_are_byte_sensitive_not_just_json_semantic(self):
        a = self.run_obj()
        b = rb2.LocalRun(a.run_key, a.results_bytes + b"\n", a.manifest_bytes, a.fetched_at, a.selected_pr_keys_bytes)
        digest_a = self.normalize([a])["runs"][0]["source_binding"]["results_sha256"]
        digest_b = self.normalize([b])["runs"][0]["source_binding"]["results_sha256"]
        self.assertNotEqual(digest_a, digest_b)
        self.assertEqual(json.loads(a.results_bytes), json.loads(b.results_bytes))

    def test_no_f1_synthesis_or_public_flag(self):
        output = json.dumps(self.normalize())
        self.assertNotIn('"f1"', output)
        self.assertIn('"publication": false', output)

    def test_eval_config_missing_rejected_before_normalizer(self):
        del self.result["eval_config"]["matcher_prompt_hash"]
        self.error("EVAL_CONFIG_INCOMPLETE")


    # ---------------- RB2-C1 independently reported corrective regressions ----------------

    def test_rb2_f01_formatted_duplicate_score_rejected(self):
        first = self.run_obj()
        self.manifest["name"] = "another-reviewer"
        self.manifest["configuration"][0]["value"] = "other-model"
        reformatted = (json.dumps(self.result, indent=2, sort_keys=False) + "\n").encode()
        second = rb2.LocalRun(
            "another-run", reformatted, raw(self.manifest), "2026-10-08T12:00:00Z",
        )
        self.assertNotEqual(first.results_bytes, second.results_bytes)
        self.error("DUPLICATE_RESULT_SEMANTICS", runs=[first, second])

    def test_rb2_f01_deferred_fields_and_pr_order_cannot_mask_duplicate(self):
        first = self.run_obj()
        self.result["per_pr"].reverse()
        self.result["candidate_usage"] = {"ignored": "different"}
        self.result["corpus_stats"] = {"ignored": True}
        self.result["macro"]["overall"]["grounded_precision"] = 0.5
        self.result["per_pr"][0]["metrics"]["overall"]["grounded_precision"] = 0.0
        # Restore exact scores, changing only representation and deferred fields.
        self.result["per_pr"][0]["metrics"]["overall"]["grounded_precision"] = 0
        self.manifest["name"] = "another-reviewer"
        second = self.run_obj(name="round-two")
        self.error("DUPLICATE_RESULT_SEMANTICS", runs=[first, second])

    def test_rb2_f01_numeric_one_and_one_point_zero_share_score_digest(self):
        first = self.run_obj()
        self.result["per_pr"][0]["metrics"]["overall"]["grounded_precision"] = 1.0
        self.manifest["name"] = "different-reviewer"
        second = self.run_obj(name="another-run")
        self.assertNotEqual(first.results_bytes, second.results_bytes)
        self.error("DUPLICATE_RESULT_SEMANTICS", runs=[first, second])

    def test_rb2_f01_source_binding_records_both_digest_types(self):
        first = self.run_obj()
        b = rb2.LocalRun("other", json.dumps(self.result, indent=2).encode(), first.manifest_bytes, first.fetched_at)
        a_binding = self.normalize([first])["runs"][0]["source_binding"]
        b_binding = self.normalize([b])["runs"][0]["source_binding"]
        self.assertNotEqual(a_binding["results_sha256"], b_binding["results_sha256"])
        self.assertEqual(a_binding["results_score_semantic_sha256"], b_binding["results_score_semantic_sha256"])

    def test_rb2_f02_openai_style_key_in_agent_name_rejected(self):
        self.manifest["name"] = "sk-" + "a" * 20
        self.error("MANIFEST_SECRET_VALUE_SHAPE")

    def test_rb2_f02_sensitive_run_key_is_not_projected(self):
        self.error("RUN_KEY_SECRET_VALUE_SHAPE", runs=[self.run_obj(name="sk-" + "a" * 20)])

    def test_rb2_f02_github_token_in_model_label_rejected(self):
        self.manifest["configuration"][0]["value"] = "ghp_" + "A" * 36
        self.error("MANIFEST_SECRET_VALUE_SHAPE")

    def test_rb2_f02_aws_access_key_in_effort_rejected(self):
        self.manifest["configuration"][1]["value"] = "AKIA" + "X" * 16
        self.error("MANIFEST_SECRET_VALUE_SHAPE")

    def test_rb2_f02_anthropic_private_key_and_jwt_in_notes_rejected(self):
        for sentinel in (
            "sk-ant-" + "A" * 20,
            "-----BEGIN RSA PRIVATE KEY-----",
            "eyJ" + "A" * 12 + "." + "B" * 12 + ".",
        ):
            with self.subTest(shape=sentinel[:6]):
                self.manifest["notes"] = sentinel
                self.error("MANIFEST_SECRET_VALUE_SHAPE")

    def test_rb2_f02_unicode_escape_cannot_hide_secret(self):
        self.manifest["notes"] = "sk-" + "a" * 20
        escaped = json.dumps(self.manifest).replace("sk-", r"\u0073k-").encode()
        self.assertNotIn(b"sk-", escaped)
        a = self.run_obj()
        replaced = rb2.LocalRun(a.run_key, a.results_bytes, escaped, a.fetched_at, a.selected_pr_keys_bytes)
        self.error("MANIFEST_SECRET_VALUE_SHAPE", runs=[replaced])

    def test_rb2_f02_evaluator_label_secret_rejected(self):
        self.result["eval_config"]["matcher_model"] = "gho_" + "A" * 30
        self.error("EVALUATOR_SECRET_VALUE_SHAPE")

    def test_rb2_f02_benign_short_secret_like_label_allowed(self):
        self.manifest["configuration"][0]["value"] = "sk-abcd"
        self.assertEqual(1, self.normalize()["run_count"])

    def test_rb2_f03_utf16_manifest_limits(self):
        self.manifest["display_name"] = "😀" * 33
        self.error("MANIFEST_IDENTITY_INVALID")
        self.manifest["display_name"] = "A"
        self.manifest["notes"] = "😀" * 501
        self.error("MANIFEST_NOTES_INVALID")
        del self.manifest["notes"]
        self.manifest["configuration"][0]["display_value"] = "😀" * 33
        self.error("MANIFEST_CONFIG_INVALID")

    def test_rb2_f03_secret_file_requires_nonempty_path_after_slash(self):
        self.manifest["secrets"]["files"] = ["/"]
        self.error("MANIFEST_SECRETS_SHAPE_INVALID")

    def test_rb2_f03_url_schema_pattern_rejects_fragment_and_bad_chars(self):
        for url in (
            "https://api.example.invalid/v1#fragment",
            "https://api.example.invalid/v1?x=1",
            "https://api.example.invalid/v1<bad>",
            "https://api.example.invalid/v1%ZZ",
            "https://api.example.invalid/v1`foo",
            "https://api.example.invalid//v1",
        ):
            with self.subTest(url=url):
                self.manifest["model_api_url"] = url
                self.error("MANIFEST_API_URL_INVALID")

    def test_rb2_f04_config_env_rewrites_dash_to_underscore(self):
        self.manifest["configuration"].extend([
            {"key": "max-tokens", "value": "100"},
            {"key": "MAX_TOKENS", "value": "200"},
        ])
        self.error("MANIFEST_CONFIG_COLLISION")

    def test_rb2_f05_strict_rfc3339_subset(self):
        first = self.run_obj()
        for timestamp in (
            "2026-W41-4T12:00:00Z", "20261008T120000Z",
            "2026-10-08 12:00:00Z", "2026-10-08T12:00:00+0530",
            "2026-10-08T12:00:00+23:59", "2026-10-08T12:00:00+14:01",
            "2026-10-08T12:00:00.1234567Z", "2026-10-08T12:00:00,5Z",
        ):
            with self.subTest(timestamp=timestamp):
                other = rb2.LocalRun(first.run_key, first.results_bytes, first.manifest_bytes, timestamp)
                self.error("FETCHED_AT_INVALID", runs=[other])
        for timestamp in ("2026-10-08T12:00:00Z", "2026-10-08T12:00:00+05:30", "2026-10-08T12:00:00.500-08:00"):
            with self.subTest(timestamp=timestamp):
                other = rb2.LocalRun(first.run_key, first.results_bytes, first.manifest_bytes, timestamp)
                self.assertEqual(1, self.normalize([other])["run_count"])

    def test_rb2_f06_micro_verification_explicitly_unverified(self):
        self.result["micro"]["overall"]["grounded_precision"] = 0.01
        out = self.normalize()["runs"][0]
        self.assertEqual("NOT_RECOMPUTED_SOURCE_DECLARATION_ONLY", out["source_binding"]["micro_verification"])
        self.assertEqual(0.01, self.result["micro"]["overall"]["grounded_precision"])

    def test_rb2_f07_shadowed_rb1_path_rejected(self):
        self.rb1_patch.stop()
        fake = SimpleNamespace(__file__="/tmp/stale-reviewbench/reviewbench.py")
        with patch.dict(sys.modules, {"tools.reviewbench": fake}), patch.object(tools, "reviewbench", fake, create=True):
            with self.assertRaises(rb2.BatchValidationError) as ctx:
                rb2._load_rb1()
        self.assertEqual("RB1_ADAPTER_LOCATION_MISMATCH", ctx.exception.code)

    def test_rb2_f07_local_rb1_bytes_must_be_exact_pin(self):
        self.rb1_patch.stop()
        fake = SimpleNamespace(__file__=str(Path(rb2.__file__).resolve().with_name("reviewbench.py")))
        with patch.dict(sys.modules, {"tools.reviewbench": fake}), patch.object(tools, "reviewbench", fake, create=True):
            with patch.object(Path, "read_bytes", return_value=b"bad old copy"):
                with self.assertRaises(rb2.BatchValidationError) as ctx:
                    rb2._load_rb1()
        self.assertEqual("RB1_ADAPTER_BYTES_DRIFT", ctx.exception.code)

    def test_rb2_f08_reserved_fallback_identity_namespace_rejected(self):
        for key in ("model", "effort"):
            with self.subTest(key=key):
                row = next(x for x in self.manifest["configuration"] if x["key"] == key)
                original = row["value"]
                row["value"] = "reviewbench-agent:victim-agent"
                self.error("MANIFEST_ATTRIBUTION_LABEL_INVALID")
                row["value"] = original


try:
    from tools.reviewbench import ExactIdentityIndex  # type: ignore
    from tests.test_reviewbench_adapter import aggregate_result, agent_manifest, canonical_record  # type: ignore
    HAVE_RB1 = True
except ImportError:
    HAVE_RB1 = False


@unittest.skipUnless(HAVE_RB1, "requires complete AMI repository checkout")
class TestRB2WithRealRB1(unittest.TestCase):
    def test_end_to_end_existing_rb1_canonical_schema(self):
        result = aggregate_result()
        manifest = agent_manifest()
        run = rb2.LocalRun("synthetic-integrated", raw(result), raw(manifest), "2026-10-08T12:00:00Z")
        doc = json.loads(rb2.normalize_private_batch([run], ExactIdentityIndex([canonical_record()])))
        item = doc["runs"][0]
        self.assertEqual(8, len(item["artifact"]["observations"]))
        self.assertEqual(0, len(item["artifact"]["pending_evidence"]))
        self.assertEqual("UNVERIFIED_NO_SELECTED_KEYS", item["source_binding"]["selected_pr_verification"])
        self.assertEqual(8, len(item["record_bindings"]))



    def test_unknown_canonical_model_remains_pending_in_real_rb1(self):
        result = aggregate_result()
        manifest = agent_manifest()
        manifest["configuration"][0]["value"] = "safe-unknown-model"
        run = rb2.LocalRun("synthetic-pending", raw(result), raw(manifest), "2026-10-08T12:00:00Z")
        doc = json.loads(rb2.normalize_private_batch([run], ExactIdentityIndex([canonical_record()])))
        item = doc["runs"][0]
        self.assertEqual(0, len(item["artifact"]["observations"]))
        self.assertEqual(8, len(item["artifact"]["pending_evidence"]))
        self.assertEqual(8, len(item["record_bindings"]))
        self.assertFalse(item["artifact"]["source_metadata"]["reviewbench"]["model_attribution_allowed"])


if __name__ == "__main__":
    unittest.main()
