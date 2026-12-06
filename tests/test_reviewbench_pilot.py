"""RB-3 synthetic, network-free structural-pilot regression tests.

These are NOT genuine ReviewBench judge runs. A real-result smoke test requires
independently obtained caller-held result/manifest/selected-key bytes.
"""

from __future__ import annotations

import copy
import hashlib
import io
import json
import os
import socket
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tools import reviewbench_batch as rb2
from tools import reviewbench_pilot as rb3


def encode(o, *, pretty=False):
    return json.dumps(o, indent=2 if pretty else None, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()


def sample():
    """Deterministic synthetic PR counters, not real benchmark measurements."""
    def per_pr(key, *, mtp, matched, gtp, covered, utp, ufp):
        counts = {
            "novel_tp_count": utp,
            "candidate_count": matched + utp + ufp,
            "golden_tp_count": gtp,
            "matched_count": matched,
            "matched_tp_count": mtp,
            "unmatched_count": utp + ufp,
            "unmatched_tp_count": utp,
            "unmatched_fp_count": ufp,
            "golden_covered_count": covered,
        }
        overall = {**counts, **rb3._derived(counts)}
        return {"pr_key": key, "metrics": {"overall": overall, "by_severity": {}, "by_category": {}}}

    rows = [
        per_pr("repo_one_17-a1978cb7", mtp=1, matched=1, gtp=2, covered=1, utp=1, ufp=0),
        per_pr("repo_two_93-1f3d1020", mtp=1, matched=2, gtp=4, covered=1, utp=1, ufp=1),
    ]
    sums = {k: sum(v["metrics"]["overall"][k] for v in rows) for k in rb3.COUNTERS}
    macro = {
        key: sum(row["metrics"]["overall"][key] for row in rows) / len(rows)
        for key in rb3.METRICS
    }
    macro["novel_tp_yield"] = sum(row["metrics"]["overall"]["novel_tp_yield"] for row in rows) / len(rows)
    macro.update(sums)
    micro = {**sums, **rb3._derived(sums)}
    keys = [row["pr_key"] for row in rows]
    result = {
        "macro": {"overall": macro, "by_severity": {}, "by_category": {}},
        "micro": {"overall": micro, "by_severity": {}, "by_category": {}},
        "pr_count": len(rows),
        "per_pr": rows,
        "eval_config": {
            "golden_hash": "1" * 64,
            "classifier_model": "synthetic-judge",
            "classifier_prompt_hash": "2" * 64,
            "matcher_model": "synthetic-judge",
            "matcher_prompt_hash": "3" * 64,
            "evaluated_prs_hash": hashlib.sha256("\n".join(sorted(keys)).encode()).hexdigest(),
        },
    }
    manifest = {
        "name": "synthetic-reviewer", "display_name": "Synthetic Reviewer",
        "image": "ghcr.io/synthetic/reviewer@sha256:" + "a" * 64,
        "contact": "PRIVATE-NEVER-EMIT@example.invalid", "contacts": ["synthetic-owner"],
        "model_api_url": "https://api.example.invalid/v1",
        "configuration": [
            {"key": "model", "value": "safe-unknown-model"},
            {"key": "effort", "value": "high"},
        ],
        "notes": "PRIVATE-DO-NOT-ECHO",
        "secrets": {"env": ["PRIVATE_ENV_NAME"], "files": ["/private/secret/file"]},
    }
    return result, manifest, keys


def run(result, manifest, keys, *, name="synthetic-001", pretty=False, when="2026-10-09T18:00:00Z", selected=True):
    return rb2.LocalRun(
        name, encode(result, pretty=pretty), encode(manifest), when,
        encode(keys) if selected else None,
    )


class RB3PrivatePilotTests(unittest.TestCase):
    def setUp(self):
        self.result, self.manifest, self.keys = sample()
        # Fail tests that try network or accidental remote acquisition.
        for target in ("socket.create_connection", "socket.getaddrinfo"):
            p = patch(target, side_effect=AssertionError("network denied"))
            p.start()
            self.addCleanup(p.stop)

    def one(self, *, result=None, manifest=None, keys=None, **kw):
        return run(self.result if result is None else result,
                   self.manifest if manifest is None else manifest,
                   self.keys if keys is None else keys, **kw)

    def preflight(self, runs=None):
        return json.loads(rb3.preflight_private_pilot([self.one()] if runs is None else runs))

    def rejects(self, code, runs=None):
        with self.assertRaises(rb2.BatchValidationError) as ctx:
            self.preflight(runs)
        self.assertEqual(code, ctx.exception.code)

    def test_success_micro_source_counters_recomputed(self):
        out = self.preflight()
        self.assertEqual(rb3.PILOT_SCHEMA, out["schema_version"])
        self.assertEqual("STRUCTURAL_PRECHECK_PASS_NOT_EXECUTION_ATTESTED", out["status"])
        self.assertEqual("RECOMPUTED_FROM_PER_PR_INTEGER_COUNTERS", out["runs"][0]["overall_micro_verification"])
        self.assertEqual("RECOMPUTED_AND_COUNTER_SUM_CHECKED", out["runs"][0]["overall_macro_verification"])
        self.assertEqual("NOT_RECOMPUTED", out["runs"][0]["stratified_metric_verification"])
        self.assertFalse(out["judge_execution_attested"])
        self.assertFalse(out["official_leaderboard_result"])
        self.assertFalse(out["publication"])
        self.assertEqual("unknown", out["rights_ref"])
        self.assertEqual(2, out["runs"][0]["scored_pr_count"])

    def test_sensitive_manifest_and_score_contents_do_not_leak(self):
        out = rb3.preflight_private_pilot([self.one()]).decode()
        for private in ("PRIVATE-NEVER-EMIT", "PRIVATE-DO-NOT-ECHO", "PRIVATE_ENV_NAME", "synthetic-judge", "repo_one", "ghcr.io/"):
            self.assertNotIn(private, out)

    def test_genuine_selected_keys_required(self):
        self.rejects("PILOT_SELECTED_PR_KEYS_REQUIRED", [self.one(selected=False)])

    def test_selected_keys_source_hash_preserved(self):
        out = self.preflight()
        self.assertEqual("CALLER_LIST_HASH_AND_SUBSET_MATCH", out["runs"][0]["selected_pr_verification"])
        self.assertEqual(self.result["eval_config"]["evaluated_prs_hash"], out["runs"][0]["evaluated_prs_hash"])

    def test_selected_hash_tamper_rejected(self):
        self.rejects("EVALUATED_PRS_HASH_MISMATCH", [self.one(keys=self.keys + ["repo_three_1-12345678"])])

    def test_single_micro_ratio_tamper_rejected(self):
        for metric in rb3.METRICS:
            with self.subTest(metric=metric):
                altered = copy.deepcopy(self.result)
                altered["micro"]["overall"][metric] = 0.001
                self.rejects("MICRO_PER_PR_COUNTER_MISMATCH", [self.one(result=altered)])

    def test_micro_ratio_null_for_nonzero_denominator_rejected(self):
        altered = copy.deepcopy(self.result)
        altered["micro"]["overall"]["grounded_precision"] = None
        self.rejects("MICRO_PER_PR_COUNTER_MISMATCH", [self.one(result=altered)])

    def test_micro_counter_sum_tamper_rejected(self):
        altered = copy.deepcopy(self.result)
        altered["micro"]["overall"]["candidate_count"] += 1
        self.rejects("MICRO_COUNTER_SUM_MISMATCH", [self.one(result=altered)])

    def test_macro_counter_sum_tamper_rejected(self):
        altered = copy.deepcopy(self.result)
        altered["macro"]["overall"]["golden_tp_count"] += 1
        self.rejects("MACRO_COUNTER_SUM_MISMATCH", [self.one(result=altered)])

    def test_macro_yield_tamper_rejected(self):
        altered = copy.deepcopy(self.result)
        altered["macro"]["overall"]["novel_tp_yield"] = 0.01
        self.rejects("MACRO_YIELD_MISMATCH", [self.one(result=altered)])

    def test_micro_yield_tamper_rejected(self):
        altered = copy.deepcopy(self.result)
        altered["micro"]["overall"]["novel_tp_yield"] = 0.01
        self.rejects("MICRO_PER_PR_COUNTER_MISMATCH", [self.one(result=altered)])

    def test_per_pr_ratio_counter_mismatch(self):
        altered = copy.deepcopy(self.result)
        altered["per_pr"][0]["metrics"]["overall"]["grounded_recall"] = 0.25
        # Update submitted macro so RB-2's macro gate does not mask RB-3's check.
        altered["macro"]["overall"]["grounded_recall"] = 0.25
        self.rejects("PER_PR_RATIO_COUNTER_MISMATCH", [self.one(result=altered)])

    def test_per_pr_counter_negative_rejected(self):
        altered = copy.deepcopy(self.result)
        altered["per_pr"][0]["metrics"]["overall"]["golden_tp_count"] = -1
        self.rejects("PER_PR_COUNTER_INVALID", [self.one(result=altered)])

    def test_per_pr_counter_bool_rejected(self):
        altered = copy.deepcopy(self.result)
        altered["per_pr"][0]["metrics"]["overall"]["golden_tp_count"] = True
        self.rejects("PER_PR_COUNTER_INVALID", [self.one(result=altered)])

    def test_per_pr_counter_float_rejected(self):
        altered = copy.deepcopy(self.result)
        altered["per_pr"][0]["metrics"]["overall"]["golden_tp_count"] = 2.0
        self.rejects("PER_PR_COUNTER_INVALID", [self.one(result=altered)])

    def test_per_pr_counter_too_large_rejected(self):
        altered = copy.deepcopy(self.result)
        altered["per_pr"][0]["metrics"]["overall"]["golden_tp_count"] = rb3.MAX_SOURCE_COUNTER + 1
        self.rejects("PER_PR_COUNTER_INVALID", [self.one(result=altered)])

    def test_per_pr_candidate_count_inconsistent(self):
        altered = copy.deepcopy(self.result)
        altered["per_pr"][0]["metrics"]["overall"]["candidate_count"] += 1
        self.rejects("PER_PR_COUNTER_INCONSISTENT", [self.one(result=altered)])

    def test_per_pr_novel_tp_inconsistent(self):
        altered = copy.deepcopy(self.result)
        altered["per_pr"][0]["metrics"]["overall"]["novel_tp_count"] += 1
        self.rejects("PER_PR_COUNTER_INCONSISTENT", [self.one(result=altered)])

    def test_per_pr_unmatched_count_inconsistent(self):
        altered = copy.deepcopy(self.result)
        altered["per_pr"][0]["metrics"]["overall"]["unmatched_count"] += 1
        self.rejects("PER_PR_COUNTER_INCONSISTENT", [self.one(result=altered)])

    def test_per_pr_covered_golden_overflow(self):
        altered = copy.deepcopy(self.result)
        altered["per_pr"][0]["metrics"]["overall"]["golden_covered_count"] = 3
        self.rejects("PER_PR_COUNTER_INCONSISTENT", [self.one(result=altered)])

    def test_missing_micro_counter_rejected(self):
        altered = copy.deepcopy(self.result)
        del altered["micro"]["overall"]["matched_count"]
        self.rejects("MICRO_COUNTER_SUM_MISMATCH", [self.one(result=altered)])

    def test_zero_denominator_null_values_accepted(self):
        alt = copy.deepcopy(self.result)
        # A synthetic PR with no candidates/golden: all ratios become null.
        metrics = alt["per_pr"][0]["metrics"]["overall"]
        for field in rb3.COUNTERS:
            metrics[field] = 0
        for field in (*rb3.METRICS, "novel_tp_yield"):
            metrics[field] = None
        sums = {k: sum(v["metrics"]["overall"][k] for v in alt["per_pr"]) for k in rb3.COUNTERS}
        macro = alt["macro"]["overall"]
        row2 = alt["per_pr"][1]["metrics"]["overall"]
        for field in (*rb3.METRICS, "novel_tp_yield"):
            macro[field] = row2[field]
        macro.update(sums)
        alt["micro"]["overall"] = {**sums, **rb3._derived(sums)}
        self.assertEqual(1, self.preflight([self.one(result=alt)])["run_count"])

    def test_semantic_collision_whitespace_and_key_order(self):
        a = self.one()
        manifest2 = copy.deepcopy(self.manifest)
        manifest2["name"] = "different-synthetic-reviewer"
        b = run(self.result, manifest2, self.keys, name="synthetic-002", pretty=True)
        self.rejects("PILOT_DUPLICATE_SCORED_CONTENT", [a, b])

    def test_semantic_collision_macro_small_perturbation(self):
        a = self.one()
        altered = copy.deepcopy(self.result)
        altered["macro"]["overall"]["grounded_precision"] += 1e-10
        manifest2 = copy.deepcopy(self.manifest)
        manifest2["name"] = "different-synthetic-reviewer"
        b = run(altered, manifest2, self.keys, name="synthetic-002")
        self.rejects("PILOT_DUPLICATE_SCORED_CONTENT", [a, b])

    def test_micro_numeric_perturbation_cannot_evade_collision(self):
        altered = copy.deepcopy(self.result)
        altered["micro"]["overall"]["grounded_precision"] += 1e-5
        self.rejects("MICRO_PER_PR_COUNTER_MISMATCH", [self.one(), self.one(result=altered, name="synthetic-002")])

    def test_different_counts_same_ratios_not_forced_duplicate(self):
        a = self.one()
        altered = copy.deepcopy(self.result)
        # Scale each PR count up x2: rates remain identical but input evidence differs.
        for pr in altered["per_pr"]:
            overall = pr["metrics"]["overall"]
            for key in rb3.COUNTERS:
                overall[key] *= 2
        for agg in (altered["micro"], altered["macro"]):
            for key in rb3.COUNTERS:
                agg["overall"][key] *= 2
        b = self.one(result=altered, name="synthetic-002")
        self.assertEqual(2, self.preflight([a, b])["run_count"])

    def test_derived_counter_types_reject_bool_and_equal_floats(self):
        # True == 1 and 6.0 == 6 in Python. Source counters must be JSON ints,
        # even for macro/micro sums; equality alone is not a type check.
        for aggregate, field, forged, code in (
            ("macro", "unmatched_fp_count", True, "MACRO_COUNTER_SUM_MISMATCH"),
            ("micro", "unmatched_fp_count", True, "MICRO_COUNTER_SUM_MISMATCH"),
            ("macro", "candidate_count", 6.0, "MACRO_COUNTER_SUM_MISMATCH"),
            ("micro", "candidate_count", 6.0, "MICRO_COUNTER_SUM_MISMATCH"),
        ):
            with self.subTest(aggregate=aggregate, field=field, forged=forged):
                tampered = copy.deepcopy(self.result)
                tampered[aggregate]["overall"][field] = forged
                self.rejects(code, [self.one(result=tampered)])

    def test_duplicate_gate_uses_recomputed_counts_not_tolerated_ratios(self):
        # No scorer counts changed; a tiny change to one source-declared ratio
        # passes normal relative-tolerance checking but is not a new score.
        a = self.one(name="sample-run-1")
        changed = copy.deepcopy(self.result)
        changed["per_pr"][1]["metrics"]["overall"]["grounded_precision"] += 1e-10
        different_agent = copy.deepcopy(self.manifest)
        different_agent["name"] = "different-reviewer"
        b = self.one(result=changed, manifest=different_agent, name="sample-run-2")
        self.rejects("PILOT_DUPLICATE_SCORED_CONTENT", [a, b])

    def test_matched_true_positive_requires_a_golden_true_positive(self):
        changed = copy.deepcopy(self.result)
        row = changed["per_pr"][0]["metrics"]["overall"]
        row["golden_tp_count"] = 0
        row["golden_covered_count"] = 0
        self.rejects("PER_PR_COUNTER_INCONSISTENT", [self.one(result=changed)])

    def test_upstream_matcher_distinct_golden_tp_coverage_invariant(self):
        """resolveForScoring maps each matched TP to a distinct covered Golden TP.

        All submitted macro/micro ratios and counters are self-consistent;
        the only invalidity is the upstream matcher invariant.
        """
        for changes in (
            {"golden_tp_count": 1, "matched_tp_count": 2,
             "matched_count": 2, "candidate_count": 3},
            {"golden_covered_count": 0},
            {"matched_tp_count": 2, "matched_count": 2,
             "candidate_count": 3},
            {"matched_tp_count": 0, "matched_count": 0,
             "candidate_count": 1},
        ):
            with self.subTest(changes=changes):
                r = copy.deepcopy(self.result)
                first = r["per_pr"][0]["metrics"]["overall"]
                first.update(changes)
                first.update(rb3._derived(first))
                counts = {k: sum(pr["metrics"]["overall"][k] for pr in r["per_pr"])
                          for k in rb3.COUNTERS}
                macro = {
                    metric: (sum(vals) / len(vals) if vals else None)
                    for metric in rb3.METRICS
                    for vals in ([pr["metrics"]["overall"][metric] for pr in r["per_pr"]
                                 if pr["metrics"]["overall"][metric] is not None],)
                }
                yields = [pr["metrics"]["overall"]["novel_tp_yield"] for pr in r["per_pr"]
                          if pr["metrics"]["overall"]["novel_tp_yield"] is not None]
                macro["novel_tp_yield"] = sum(yields) / len(yields) if yields else None
                macro.update(counts)
                r["macro"]["overall"] = macro
                r["micro"]["overall"] = {**counts, **rb3._derived(counts)}
                self.rejects("PER_PR_COUNTER_INCONSISTENT", [self.one(result=r)])

    def test_reordered_distinct_runs_have_same_bytes(self):
        a = self.one()
        result2 = copy.deepcopy(self.result)
        result2["eval_config"]["golden_hash"] = "c" * 64
        b = self.one(result=result2, name="synthetic-002")
        self.assertEqual(rb3.preflight_private_pilot([a, b]), rb3.preflight_private_pilot([b, a]))

    def test_duplicate_run_keys_rejected(self):
        result2 = copy.deepcopy(self.result)
        result2["eval_config"]["golden_hash"] = "c" * 64
        self.rejects("PILOT_RUN_KEY_COLLISION", [self.one(), self.one(result=result2)])

    def test_duplicate_raw_results_rejected(self):
        a = self.one()
        self.rejects("PILOT_DUPLICATE_RAW_RESULTS", [a, self.one(name="synthetic-002")])

    def test_max_batch_gate(self):
        self.rejects("PILOT_BATCH_SIZE_INVALID", [])
        self.rejects("PILOT_BATCH_SIZE_INVALID", tuple(self.one() for _ in range(33)))

    def test_rb2_import_path_shadow_rejected(self):
        with patch.object(rb2, "__file__", "/tmp/other/reviewbench_batch.py"):
            self.rejects("PILOT_RB2_MODULE_LOCATION_MISMATCH")

    def test_rb2_file_digest_must_match_frozen_bytes(self):
        with patch.object(Path, "read_bytes", return_value=b"corrupted previous adapter"):
            self.rejects("PILOT_RB2_MODULE_BYTES_DRIFT")

    def test_hour24_rejected_independent_of_python_date_parser(self):
        self.rejects("PILOT_FETCHED_AT_INVALID", [self.one(when="2026-10-09T24:00:00Z")])
        self.rejects("PILOT_FETCHED_AT_INVALID", [self.one(when="2026-10-09T23:60:00Z")])

    def test_secret_shape_is_rejected_without_secret_echo(self):
        m = copy.deepcopy(self.manifest)
        secret = "ghp_" + "X" * 35
        m["configuration"][0]["value"] = secret
        try:
            self.preflight([self.one(manifest=m)])
        except rb2.BatchValidationError as exc:
            self.assertEqual("MANIFEST_SECRET_VALUE_SHAPE", exc.code)
            self.assertNotIn(secret, str(exc))
        else:
            self.fail("credential-shaped model value passed preflight")

    def test_raw_run_schema_and_source_remain_private(self):
        data = self.preflight()
        self.assertEqual(rb2.UPSTREAM_COMMIT, data["source_commit"])
        self.assertFalse(data["runner_execution_attested"])
        self.assertFalse(data["judge_execution_attested"])
        self.assertEqual("unknown", data["rights_ref"])

    def test_integration_wrapper_calls_rb2_only_after_valid_math(self):
        evidence = []
        def fake_rb2(runs, index):
            evidence.append((runs, index))
            return rb2._json({
                "run_count": 1,
                "runs": [{"run_key": runs[0].run_key, "source_binding": {
                    "results_sha256": rb2._hash(runs[0].results_bytes),
                    "agent_manifest_sha256": rb2._hash(runs[0].manifest_bytes),
                }}],
            })
        with patch.object(rb2, "normalize_private_batch", side_effect=fake_rb2):
            out = json.loads(rb3.normalize_private_pilot([self.one()], object()))
        self.assertEqual(1, len(evidence))
        self.assertFalse(out["publication"])
        self.assertFalse(out["model_identity_authority"])
        self.assertEqual("RECOMPUTED_FROM_PER_PR_INTEGER_COUNTERS", out["source_quality_preflight"]["runs"][0]["overall_micro_verification"])

    def test_integration_wrapper_rejects_record_binding_drift(self):
        with patch.object(rb2, "normalize_private_batch", return_value=rb2._json({
            "run_count": 1,
            "runs": [{"run_key": "synthetic-001", "source_binding": {
                "results_sha256": "sha256:" + "0" * 64,
                "agent_manifest_sha256": "sha256:" + "0" * 64,
            }}],
        })):
            with self.assertRaises(rb3.PilotValidationError) as ctx:
                rb3.normalize_private_pilot([self.one()], object())
            self.assertEqual("RB2_PILOT_BINDING_DRIFT", ctx.exception.code)

    def test_input_symlink_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            a = root / "a.json"
            a.write_text("{}")
            b = root / "b.json"
            b.symlink_to(a)
            with self.assertRaises(rb3.PilotValidationError) as ctx:
                rb3._read_local_file(str(b), 100)
            self.assertEqual("LOCAL_INPUT_NOT_A_REGULAR_BOUNDED_FILE", ctx.exception.code)

    def test_cli_no_files_no_secret_echo(self):
        with io.StringIO() as out, redirect_stdout(out):
            rc = rb3.main(["--results", "/invalid/no-result.json", "--manifest", "/invalid/no-manifest.json",
                           "--selected", "/invalid/no-selected.json", "--fetched-at", "2026-10-09T00:00:00Z",
                           "--run-key", "run-one"])
            self.assertEqual(2, rc)
            self.assertEqual({"status": "REJECTED", "code": "LOCAL_INPUT_NOT_A_REGULAR_BOUNDED_FILE"}, json.loads(out.getvalue()))

    def test_cli_valid_file_preflight_writes_only_stdout(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            for name, data in (("result", self.result), ("manifest", self.manifest), ("selected", self.keys)):
                (path / f"{name}.json").write_bytes(encode(data))
            buffer = io.BytesIO()
            with patch.object(sys, "stdout", SimpleNamespace(buffer=buffer)):
                rc = rb3.main(["--results", str(path / "result.json"), "--manifest", str(path / "manifest.json"),
                               "--selected", str(path / "selected.json"), "--fetched-at", "2026-10-09T12:00:00Z",
                               "--run-key", "pilot-001"])
            self.assertEqual(0, rc)
            d = json.loads(buffer.getvalue())
            self.assertEqual("STRUCTURAL_PRECHECK_PASS_NOT_EXECUTION_ATTESTED", d["status"])
            self.assertEqual({"result.json", "manifest.json", "selected.json"}, {p.name for p in path.iterdir()})


if __name__ == "__main__":
    unittest.main()
