"""RB-3 private ReviewBench local-result preflight and optional RB-2 wrapping.

A score source is caller-held, not an attested judge run. This module has no
network, disk-writing, registry-creation, leaderboard or publishing capability.
It strengthens RB-2 without changing RB-1/RB-2 or V3 trusted objects.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

from tools import reviewbench_batch as rb2

PILOT_SCHEMA = "rb3-private-reviewbench-pilot-0.1.0"
# Exact source SHA256 of accepted RB-2 at main f5283653...; non-source objects
# (pyc and imported dependencies) need separate runtime custody review.
RB2_SOURCE_SHA256 = "sha256:fae956f4a2b577df474f453db0c1af084254fcfc3024e745d5fc9d2a5e3fab67"
# Integer values may be aggregated over <=400 PRs without losing exactness in JS.
MAX_SOURCE_COUNTER = 1_000_000_000
COUNTERS = (
    "novel_tp_count", "candidate_count", "golden_tp_count", "matched_count",
    "matched_tp_count", "unmatched_count", "unmatched_tp_count",
    "unmatched_fp_count", "golden_covered_count",
)
METRICS = rb2.METRICS


class PilotValidationError(rb2.BatchValidationError):
    """Stable, non-reflecting source-data error code."""


def _fail(code: str) -> None:
    raise PilotValidationError(code)


def _integer(value: Any) -> bool:
    return type(value) is int and 0 <= value <= MAX_SOURCE_COUNTER


def _source_count_map(overall: Mapping[str, Any]) -> dict[str, int]:
    if not isinstance(overall, dict) or any(
        key not in overall or not _integer(overall[key]) for key in COUNTERS
    ):
        _fail("PER_PR_COUNTER_INVALID")
    values = {key: overall[key] for key in COUNTERS}
    matched = values["matched_count"]
    un_tp = values["unmatched_tp_count"]
    un_fp = values["unmatched_fp_count"]
    if (
        values["unmatched_count"] != un_tp + un_fp
        or values["candidate_count"] != matched + un_tp + un_fp
        or values["novel_tp_count"] != un_tp
        or values["matched_tp_count"] > matched
        # resolveForScoring() assigns distinct Golden indices to matched
        # candidates and adds each matched Golden index to coveredGolden.
        # Every matched TP therefore consumes one distinct covered Golden TP.
        or values["matched_tp_count"] > values["golden_covered_count"]
        # coveredGolden is populated only by nonempty matches; the first such
        # candidate necessarily claims one previously unused Golden index.
        or (values["golden_covered_count"] > 0 and matched == 0)
        # A matched TP necessarily refers to a golden TP; absent golden TPs
        # there can be no matched TP (the scorer iterates golden TP indices).
        or (values["matched_tp_count"] > 0 and values["golden_tp_count"] == 0)
        or values["golden_covered_count"] > values["golden_tp_count"]
    ):
        _fail("PER_PR_COUNTER_INCONSISTENT")
    return values


def _divide(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def _derived(counts: Mapping[str, int]) -> dict[str, float | None]:
    mtp = counts["matched_tp_count"]
    m = counts["matched_count"]
    gtp = counts["golden_tp_count"]
    gc = counts["golden_covered_count"]
    utp = counts["unmatched_tp_count"]
    cc = counts["candidate_count"]
    return {
        "grounded_precision": _divide(mtp, m),
        "grounded_recall": _divide(gc, gtp),
        "augmented_precision": _divide(mtp + utp, cc),
        "augmented_recall": _divide(gc + utp, gtp + utp),
        "novel_tp_yield": _divide(utp, cc),
    }


def _match(expected: float | None, actual: Any) -> bool:
    if expected is None:
        return actual is None
    return (rb2._ratio(actual) and actual is not None
            and math.isclose(float(expected), float(actual), rel_tol=1e-9, abs_tol=1e-12))


def _verify_derived(actual: Mapping[str, Any], derived: Mapping[str, float | None], code: str) -> None:
    if any(label not in actual or not _match(expected, actual[label]) for label, expected in derived.items()):
        _fail(code)


def _canon(value: float | int | None) -> int | float | None:
    if type(value) is float and value.is_integer() and abs(value) <= 2**53:
        return int(value)
    return value


def _scored_source_identity(results: Mapping[str, Any]) -> str:
    """Within-call duplicate identity over independently validated count inputs.

    Source ratios and macro/micro are derived from the counters, and source
    ratios may pass a tiny numeric tolerance. Including the submitted ratios
    in this key would let tolerably perturbed copies evade duplicate checks.
    This is NOT an authenticity, execution, or cross-batch uniqueness guarantee.
    """
    rows = []
    for entry in results["per_pr"]:
        overall = entry["metrics"]["overall"]
        rows.append({
            "pr_key": entry["pr_key"],
            "counters": {key: overall[key] for key in COUNTERS},
        })
    content = {
        "pr_count": results["pr_count"],
        "per_pr": sorted(rows, key=lambda r: r["pr_key"]),
        "eval_config": {key: results["eval_config"][key] for key in rb2.EVAL_FIELDS},
    }
    return rb2._hash(rb2._json(content))


def _verify_source_math(results: Mapping[str, Any]) -> dict[str, Any]:
    """Recompute pinned scorer.ts overall and micro formulas exactly."""
    accum = {key: 0 for key in COUNTERS}
    yields: list[float] = []
    for entry in results["per_pr"]:
        overall = entry["metrics"]["overall"]
        counts = _source_count_map(overall)
        expected = _derived(counts)
        _verify_derived(overall, expected, "PER_PR_RATIO_COUNTER_MISMATCH")
        for key in COUNTERS:
            accum[key] += counts[key]
        if expected["novel_tp_yield"] is not None:
            yields.append(expected["novel_tp_yield"])

    micro = results["micro"]["overall"]
    _verify_derived(micro, _derived(accum), "MICRO_PER_PR_COUNTER_MISMATCH")
    if any(key not in micro or type(micro[key]) is not int or micro[key] != accum[key] for key in COUNTERS):
        _fail("MICRO_COUNTER_SUM_MISMATCH")

    macro = results["macro"]["overall"]
    if any(key not in macro or type(macro[key]) is not int or macro[key] != accum[key] for key in COUNTERS):
        _fail("MACRO_COUNTER_SUM_MISMATCH")
    macro_yield = sum(yields) / len(yields) if yields else None
    if "novel_tp_yield" not in macro or not _match(macro_yield, macro["novel_tp_yield"]):
        _fail("MACRO_YIELD_MISMATCH")
    if "novel_tp_yield" not in micro or not _match(_derived(accum)["novel_tp_yield"], micro["novel_tp_yield"]):
        _fail("MICRO_YIELD_MISMATCH")

    return {
        "source_score_semantic_sha256": _scored_source_identity(results),
        "overall_micro_verification": "RECOMPUTED_FROM_PER_PR_INTEGER_COUNTERS",
        "overall_macro_verification": "RECOMPUTED_AND_COUNTER_SUM_CHECKED",
        "per_pr_ratio_verification": "RECOMPUTED_FROM_PER_PR_INTEGER_COUNTERS",
        "stratified_metric_verification": "NOT_RECOMPUTED",
        "scored_pr_count": results["pr_count"],
    }


def _guard_rb2() -> None:
    expected = Path(__file__).resolve().with_name("reviewbench_batch.py")
    location = getattr(rb2, "__file__", None)
    if not isinstance(location, str) or Path(location).resolve() != expected:
        _fail("PILOT_RB2_MODULE_LOCATION_MISMATCH")
    try:
        if rb2._hash(expected.read_bytes()) != RB2_SOURCE_SHA256:
            _fail("PILOT_RB2_MODULE_BYTES_DRIFT")
    except OSError as exc:
        raise PilotValidationError("PILOT_RB2_MODULE_READ_FAILED") from exc


def _inspect(runs: Sequence[rb2.LocalRun]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    _guard_rb2()
    if not isinstance(runs, (list, tuple)) or not 1 <= len(runs) <= rb2.RUN_LIMIT:
        _fail("PILOT_BATCH_SIZE_INVALID")
    inspected, validated = [], []
    for run in runs:
        # Python 3.14 accepts T24:00:00 with date rollover. Fail closed
        # regardless of interpreter version before invoking RB-2.
        if isinstance(run, rb2.LocalRun) and isinstance(run.fetched_at, str) and rb2._FETCHED_AT_RE.fullmatch(run.fetched_at):
            if int(run.fetched_at[11:13]) > 23 or int(run.fetched_at[14:16]) > 59 or int(run.fetched_at[17:19]) > 59:
                _fail("PILOT_FETCHED_AT_INVALID")
        # Delegation retains the exact RB-2 manifest, source and selected-PR gates.
        # Required selected keys prevent an unverified selection from receiving PASS.
        if not isinstance(run, rb2.LocalRun):
            _fail("PILOT_RUN_INVALID")
        if run.selected_pr_keys_bytes is None:
            _fail("PILOT_SELECTED_PR_KEYS_REQUIRED")
        rb2meta = rb2._preflight(run)
        results = rb2._decode(run.results_bytes, rb2.RESULT_BYTES_LIMIT, "RESULTS_JSON_INVALID")
        math_proof = _verify_source_math(results)
        inspected.append(rb2meta)
        validated.append({"run_key": run.run_key, **math_proof})
    if len({i["run_key"] for i in inspected}) != len(inspected):
        _fail("PILOT_RUN_KEY_COLLISION")
    if len({i["results_sha256"] for i in inspected}) != len(inspected):
        _fail("PILOT_DUPLICATE_RAW_RESULTS")
    if len({i["source_score_semantic_sha256"] for i in validated}) != len(validated):
        _fail("PILOT_DUPLICATE_SCORED_CONTENT")
    return inspected, validated


def preflight_private_pilot(runs: Sequence[rb2.LocalRun]) -> bytes:
    """Read-only data-quality report: does NOT claim real execution/authenticity."""
    inspected, validated = _inspect(runs)
    reports = []
    for src, math_result in sorted(zip(inspected, validated), key=lambda p: p[0]["run_key"]):
        reports.append({
            "run_key": src["run_key"],
            "results_sha256": src["results_sha256"],
            "agent_manifest_sha256": src["agent_manifest_sha256"],
            "selected_pr_keys_sha256": src["selected_pr_keys_sha256"],
            "selected_pr_verification": src["selected_pr_verification"],
            "evaluated_prs_hash": src["eval_config"]["evaluated_prs_hash"],
            "source_score_semantic_sha256": math_result["source_score_semantic_sha256"],
            "scored_pr_count": math_result["scored_pr_count"],
            "overall_micro_verification": math_result["overall_micro_verification"],
            "overall_macro_verification": math_result["overall_macro_verification"],
            "per_pr_ratio_verification": math_result["per_pr_ratio_verification"],
            "stratified_metric_verification": math_result["stratified_metric_verification"],
        })
    return rb2._json({
        "schema_version": PILOT_SCHEMA,
        "pilot_type": "PRIVATE_OFFLINE_SOURCE_DATA_QUALITY_PRECHECK",
        "source_repository": rb2.UPSTREAM_REPOSITORY,
        "source_commit": rb2.UPSTREAM_COMMIT,
        "run_count": len(reports),
        "status": "STRUCTURAL_PRECHECK_PASS_NOT_EXECUTION_ATTESTED",
        "runner_execution_attested": False,
        "judge_execution_attested": False,
        "official_leaderboard_result": False,
        "publication": False,
        "rights_ref": "unknown",
        "runs": reports,
    })


def normalize_private_pilot(runs: Sequence[rb2.LocalRun], identity_index: Any) -> bytes:
    """After source-math verification, wrap existing RB-2 private artifacts."""
    preflight = json.loads(preflight_private_pilot(runs))
    artifact = json.loads(rb2.normalize_private_batch(runs, identity_index))
    if artifact["run_count"] != preflight["run_count"]:
        _fail("RB2_PILOT_RUN_COUNT_DRIFT")
    by_key = {r["run_key"]: r for r in artifact["runs"]}
    for result in preflight["runs"]:
        run = by_key.get(result["run_key"])
        if run is None or run["source_binding"]["results_sha256"] != result["results_sha256"] or (
            run["source_binding"]["agent_manifest_sha256"] != result["agent_manifest_sha256"]
        ):
            _fail("RB2_PILOT_BINDING_DRIFT")
    return rb2._json({
        "schema_version": PILOT_SCHEMA,
        "mode": "PRIVATE_CANONICAL_ONLY",
        "source_quality_preflight": preflight,
        "rb2_batch": artifact,
        "publication": False,
        "official_leaderboard_result": False,
        "model_identity_authority": False,
    })


def _read_local_file(filename: str, limit: int) -> bytes:
    # Caller-invoked command-line reads are explicit and bounded, no network.
    file = Path(filename)
    try:
        if file.is_symlink() or not file.is_file() or not 0 < file.stat().st_size <= limit:
            _fail("LOCAL_INPUT_NOT_A_REGULAR_BOUNDED_FILE")
        return file.read_bytes()
    except OSError as exc:
        raise PilotValidationError("LOCAL_INPUT_READ_FAILED") from exc


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Private ReviewBench result structural preflight; no writes or network")
    parser.add_argument("--results", required=True)
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--selected", required=True)
    parser.add_argument("--fetched-at", required=True)
    parser.add_argument("--run-key", required=True)
    parser.add_argument("--details")
    args = parser.parse_args(argv)
    try:
        run = rb2.LocalRun(
            args.run_key,
            _read_local_file(args.results, rb2.RESULT_BYTES_LIMIT),
            _read_local_file(args.manifest, rb2.MANIFEST_BYTES_LIMIT),
            args.fetched_at,
            _read_local_file(args.selected, rb2.SELECTED_BYTES_LIMIT),
            _read_local_file(args.details, rb2.DETAIL_BYTES_LIMIT) if args.details else None,
        )
        sys.stdout.buffer.write(preflight_private_pilot([run]))
        return 0
    except rb2.BatchValidationError as exc:
        # Never expose raw JSON bodies, credential-like values or file paths.
        sys.stdout.write(json.dumps({"status": "REJECTED", "code": exc.code}, separators=(",", ":")) + "\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
