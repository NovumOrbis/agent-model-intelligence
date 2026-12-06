"""RB-2 private, offline ReviewBench multi-run evidence binding.

This module adds source-consistency checks around the accepted RB-1 adapter.
It accepts caller-held raw bytes; hashes are integrity bindings, *not* an
attestation that the benchmark, container or judge actually executed. Neither
raw findings nor manifest contacts/secrets are retained in the output.

This is not a public producer, a website leaderboard feed, a runnable judge,
or an authorization to attribute opaque/ensemble systems to a model.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping, Sequence

BATCH_SCHEMA = "rb2-private-reviewbench-batch-1.0.0"
RUN_LIMIT = 32
RESULT_BYTES_LIMIT = 16 * 1024 * 1024
MANIFEST_BYTES_LIMIT = 256 * 1024
SELECTED_BYTES_LIMIT = 256 * 1024
DETAIL_BYTES_LIMIT = 64 * 1024 * 1024
MAX_PR_COUNT = 400
UPSTREAM_COMMIT = "ceb0794a3768da6ef4a56e5311dfb4afd29e5dee"
UPSTREAM_REPOSITORY = "review-bench/ReviewBench"
RB1_ADAPTER_VERSION = "rb1-reviewbench-private-adapter-1.0.0"
RB1_ADAPTER_SHA256 = "sha256:e560a33b1bc1207cc80e51760c4a1b73ed1173e347c5d56c29675dcd0fe2e31b"
UPSTREAM_TREE = "d7f1349aaccf9c170d9c5fcfb3e8da7acfb73fe1"
MANIFEST_SCHEMA_BLOB = "914f39e69d357bcd53cf1697b9190576ef1e7a6e"
METRICS = ("grounded_precision", "grounded_recall", "augmented_precision", "augmented_recall")
EVAL_FIELDS = (
    "golden_hash", "classifier_model", "classifier_prompt_hash",
    "matcher_model", "matcher_prompt_hash", "evaluated_prs_hash",
)
_ALLOWED_MANIFEST = frozenset({
    "name", "display_name", "provider", "image", "configuration", "secrets", "egress",
    "model_api_url", "pr_timeout_seconds", "contact", "contacts", "notes", "image_visibility",
})
_MANIFEST_REQUIRED = frozenset({"name", "display_name", "image", "contact", "contacts"})
_NAME_RE = re.compile(r"[a-z0-9][a-z0-9._-]{1,63}\Z")
_IMAGE_RE = re.compile(
    r"ghcr\.io/[a-z0-9]+([._-][a-z0-9]+)*"
    r"(/[a-z0-9]+([._-][a-z0-9]+)*)+@sha256:[a-f0-9]{64}\Z"
)
_CONFIG_KEY_RE = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,31}\Z")
_ENV_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
_HOST_RE = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+\Z")
# Full frozen JSON Schema URL pattern; conservative validation may be narrower.
_API_URL_RE = re.compile(
    r"https://([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+"
    r"[a-z]([a-z0-9-]{0,61}[a-z0-9])?"
    r"(/([A-Za-z0-9._~!$&'()*+,;=:@/-]|%[0-9A-Fa-f]{2})*)?\Z"
)
_CONTACT_RE = re.compile(r"[a-z0-9](?:[a-z0-9]|-(?=[a-z0-9])){0,38}\Z")
_RUN_KEY_RE = re.compile(r"[a-z][a-z0-9_.-]{0,47}\Z")
_HEX64_RE = re.compile(r"[0-9a-f]{64}\Z")
_PR_KEY_RE = re.compile(r"[!-~]{1,256}\Z")
_SAFE_SOURCE_LABEL_RE = re.compile(r"[A-Za-z0-9._:/+\-]{1,128}\Z")
# RFC3339 subset: seconds required, max six fractional digits, and offsets <= 14h.
_FETCHED_AT_RE = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-9]{2})\Z"
)
# Exact six patterns in pinned ReviewBench schema/validate-manifest.mjs, lines 99-106.
_SECRET_SHAPES = (
    re.compile(r"sk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"sk-ant-[A-Za-z0-9_-]{16,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\."),
)
_RESERVED_IDENTITY_PREFIX = "reviewbench-agent:"


class BatchValidationError(ValueError):
    """Fail-closed invalid local ReviewBench run or collision."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class LocalRun:
    """Bytes of ONE independently acquired local scoring run (never website data)."""

    run_key: str
    results_bytes: bytes
    manifest_bytes: bytes
    fetched_at: str
    selected_pr_keys_bytes: bytes | None = None
    details_bytes: bytes | None = None


def _hash(value: bytes) -> str:
    return "sha256:" + hashlib.sha256(value).hexdigest()


def _json(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise BatchValidationError("DUPLICATE_JSON_KEY")
        obj[key] = value
    return obj


def _nonfinite(token: str) -> Any:
    raise BatchValidationError("NONFINITE_JSON_TOKEN")


def _finite_float(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise BatchValidationError("NONFINITE_JSON_TOKEN")
    return value


def _decode(data: bytes, limit: int, code: str) -> Any:
    if not isinstance(data, bytes) or not data or len(data) > limit:
        raise BatchValidationError(code)
    try:
        return json.loads(
            data.decode("utf-8"), object_pairs_hook=_unique_pairs,
            parse_constant=_nonfinite, parse_float=_finite_float,
        )
    except (UnicodeError, ValueError, RecursionError) as exc:
        if isinstance(exc, BatchValidationError):
            raise
        raise BatchValidationError(code) from exc


def _utf16_length(value: str) -> int:
    # JS String.length counts UTF-16 code units, including lone surrogates.
    return len(value.encode("utf-16-le", errors="surrogatepass")) // 2


def _nonempty_string(value: Any, maximum: int) -> bool:
    return isinstance(value, str) and 0 < _utf16_length(value) <= maximum


def _reject_secret_shapes(raw: str, parsed: Any, error_code: str) -> None:
    # Scan both source text and decoded values, as the frozen upstream gate does.
    # Do not leak the candidate credential into an error or report.
    decoded = json.dumps(parsed, ensure_ascii=False, separators=(",", ":"))
    if any(pattern.search(raw) or pattern.search(decoded) for pattern in _SECRET_SHAPES):
        raise BatchValidationError(error_code)


def _validate_url(url: Any) -> bool:
    if not _nonempty_string(url, 200) or any(ord(ch) < 33 or ord(ch) > 126 for ch in url):
        return False
    if not _API_URL_RE.fullmatch(url):
        return False
    # Conservative: path double-slashes rejected although the frozen schema allows them.
    authority_and_path = url.split("://", 1)[1]
    slash_at = authority_and_path.find("/")
    path = authority_and_path[slash_at:] if slash_at >= 0 else ""
    if "//" in path:
        return False
    return True


def _validate_manifest(value: Any) -> Mapping[str, Any]:
    """Closed-field subset of pinned manifest schema, including safe metadata.

    The source JSON Schema is authoritative; this Python gate is restrictive
    and may reject unusual source-valid endpoints instead of widening trust.
    """
    if not isinstance(value, dict) or not _MANIFEST_REQUIRED <= value.keys() or set(value) - _ALLOWED_MANIFEST:
        raise BatchValidationError("MANIFEST_FIELDS_INVALID")
    if not isinstance(value["name"], str) or not _NAME_RE.fullmatch(value["name"]):
        raise BatchValidationError("MANIFEST_NAME_INVALID")
    if not _nonempty_string(value["display_name"], 64):
        raise BatchValidationError("MANIFEST_IDENTITY_INVALID")
    if not isinstance(value["image"], str) or not _IMAGE_RE.fullmatch(value["image"]):
        raise BatchValidationError("MANIFEST_IDENTITY_INVALID")
    if not _nonempty_string(value["contact"], 128) or len(value["contact"]) < 3:
        raise BatchValidationError("MANIFEST_CONTACT_SHAPE_INVALID")
    contacts = value["contacts"]
    if not isinstance(contacts, list) or not 1 <= len(contacts) <= 8 or any(
        not isinstance(item, str) or not _CONTACT_RE.fullmatch(item) for item in contacts
    ):
        raise BatchValidationError("MANIFEST_CONTACT_SHAPE_INVALID")
    if "provider" in value and not _nonempty_string(value["provider"], 64):
        raise BatchValidationError("MANIFEST_PROVIDER_INVALID")
    if "notes" in value and (not isinstance(value["notes"], str) or _utf16_length(value["notes"]) > 1000):
        raise BatchValidationError("MANIFEST_NOTES_INVALID")
    if "image_visibility" in value and value["image_visibility"] not in ("public", "private"):
        raise BatchValidationError("MANIFEST_VISIBILITY_INVALID")
    if "pr_timeout_seconds" in value and (
        isinstance(value["pr_timeout_seconds"], bool) or not isinstance(value["pr_timeout_seconds"], int)
        or not 60 <= value["pr_timeout_seconds"] <= 3600
    ):
        raise BatchValidationError("MANIFEST_TIMEOUT_INVALID")
    cfg = value.get("configuration", [])
    if not isinstance(cfg, list) or len(cfg) > 6:
        raise BatchValidationError("MANIFEST_CONFIG_INVALID")
    seen_keys: set[str] = set()
    for item in cfg:
        if not isinstance(item, dict) or not {"key", "value"} <= item.keys() or set(item) - {"key", "value", "display_value"}:
            raise BatchValidationError("MANIFEST_CONFIG_INVALID")
        key = item["key"]
        if not isinstance(key, str) or not _CONFIG_KEY_RE.fullmatch(key):
            raise BatchValidationError("MANIFEST_CONFIG_INVALID")
        # Frozen upstream maps each non-alphanumeric character to '_' before
        # uppercase; e.g. max-tokens and MAX_TOKENS collide at the ENV boundary.
        env_key = re.sub(r"[^A-Za-z0-9]", "_", key).upper()
        if env_key in seen_keys:
            raise BatchValidationError("MANIFEST_CONFIG_COLLISION")
        seen_keys.add(env_key)
        if not isinstance(item["value"], str) or _utf16_length(item["value"]) > 64:
            raise BatchValidationError("MANIFEST_CONFIG_INVALID")
        # RB-1 projects these attribution labels into private evidence. Avoid
        # accidental projection of email addresses or control characters.
        if key in {"model", "effort", "reasoning"} and item["value"] and (
            not _SAFE_SOURCE_LABEL_RE.fullmatch(item["value"])
            or item["value"].startswith(_RESERVED_IDENTITY_PREFIX)
        ):
            raise BatchValidationError("MANIFEST_ATTRIBUTION_LABEL_INVALID")
        if "display_value" in item and (not isinstance(item["display_value"], str) or _utf16_length(item["display_value"]) > 64):
            raise BatchValidationError("MANIFEST_CONFIG_INVALID")
    secrets = value.get("secrets", {})
    if not isinstance(secrets, dict) or set(secrets) - {"env", "files"}:
        raise BatchValidationError("MANIFEST_SECRETS_SHAPE_INVALID")
    for key, limit in (("env", 16), ("files", 8)):
        items = secrets.get(key, [])
        if not isinstance(items, list) or len(items) > limit:
            raise BatchValidationError("MANIFEST_SECRETS_SHAPE_INVALID")
        for item in items:
            if not isinstance(item, str):
                raise BatchValidationError("MANIFEST_SECRETS_SHAPE_INVALID")
            if key == "env" and not _ENV_RE.fullmatch(item):
                raise BatchValidationError("MANIFEST_SECRETS_SHAPE_INVALID")
            if key == "files" and (re.fullmatch(r"/[^\x00\n\r]+", item) is None):
                raise BatchValidationError("MANIFEST_SECRETS_SHAPE_INVALID")
    egress = value.get("egress", [])
    if not isinstance(egress, list) or len(egress) > 32 or any(
        not isinstance(host, str) or not _HOST_RE.fullmatch(host) for host in egress
    ):
        raise BatchValidationError("MANIFEST_EGRESS_INVALID")
    if "model_api_url" in value and not _validate_url(value["model_api_url"]):
        raise BatchValidationError("MANIFEST_API_URL_INVALID")
    if "model_api_url" not in value and not egress:
        raise BatchValidationError("MANIFEST_REQUIRES_EGRESS_OR_URL")
    return value


def _ratio(value: Any) -> bool:
    # Compare before conversion: math.isfinite(10**1000) may overflow.
    if value is None:
        return True
    if type(value) not in (int, float) or not 0 <= value <= 1:
        return False
    return math.isfinite(float(value))


def _verify_per_pr(results: Mapping[str, Any]) -> tuple[list[str], int]:
    count = results.get("pr_count")
    if type(count) is not int or not 1 <= count <= MAX_PR_COUNT:
        raise BatchValidationError("PR_COUNT_INVALID_FOR_REAL_RUN")
    per_pr = results.get("per_pr")
    if not isinstance(per_pr, list) or len(per_pr) != count:
        raise BatchValidationError("PR_COUNT_PER_PR_MISMATCH")
    keys: list[str] = []
    seen_keys: set[str] = set()
    sets: dict[str, list[float]] = {label: [] for label in METRICS}
    for row in per_pr:
        if not isinstance(row, dict) or not isinstance(row.get("pr_key"), str) or not _PR_KEY_RE.fullmatch(row["pr_key"]):
            raise BatchValidationError("PER_PR_KEY_INVALID")
        key = row["pr_key"]
        if key in seen_keys:
            raise BatchValidationError("PER_PR_DUPLICATE_KEY")
        seen_keys.add(key)
        keys.append(key)
        metrics = row.get("metrics")
        overall = metrics.get("overall") if isinstance(metrics, dict) else None
        if not isinstance(overall, dict):
            raise BatchValidationError("PER_PR_METRICS_MISSING")
        for label in METRICS:
            if label not in overall or not _ratio(overall[label]):
                raise BatchValidationError("PER_PR_METRIC_INVALID")
            if overall[label] is not None:
                sets[label].append(float(overall[label]))
    # Macro is explicitly the arithmetic mean of *non-null per-PR primitive*
    # scores in the pinned upstream scorer.ts; micro is not recomputed here.
    macro = results.get("macro")
    macro_overall = macro.get("overall") if isinstance(macro, dict) else None
    if not isinstance(macro_overall, dict):
        raise BatchValidationError("MACRO_OVERALL_MISSING")
    for label in METRICS:
        expected = sum(sets[label]) / len(sets[label]) if sets[label] else None
        supplied = macro_overall.get(label)
        if not _ratio(supplied):
            raise BatchValidationError("MACRO_METRIC_INVALID")
        mismatch = (
            (expected is None and supplied is not None)
            or (expected is not None and (
                supplied is None or not math.isclose(expected, supplied, abs_tol=1e-12, rel_tol=1e-9)
            ))
        )
        if mismatch:
            raise BatchValidationError("MACRO_PER_PR_MISMATCH")
    return keys, count


def _scoring_semantic_hash(results: Mapping[str, Any], keys: Sequence[str]) -> str:
    """Stable score identity, ignoring whitespace/order and unscored extras.

    This is a within-batch collision gate, not evidence of score authenticity.
    The source-defined evaluator config is retained as part of score identity.
    """
    by_pr = {row["pr_key"]: row["metrics"]["overall"] for row in results["per_pr"]}
    def metrics(overall: Mapping[str, Any]) -> dict[str, Any]:
        # 1 and 1.0 are numerically equivalent JSON scores (same for -0 and 0).
        return {
            label: (int(v) if type(v) is float and v.is_integer() and abs(v) <= 2**53 else v)
            for label in METRICS for v in (overall[label],)
        }
    content = {
        "pr_count": results["pr_count"],
        "per_pr": [{"pr_key": key, "overall": metrics(by_pr[key])} for key in sorted(keys)],
        "macro": metrics(results["macro"]["overall"]),
        "micro": metrics(results["micro"]["overall"]),
        "eval_config": {key: results["eval_config"][key] for key in EVAL_FIELDS},
    }
    return _hash(_json(content))


def _verify_selection(
    selected_bytes: bytes | None, eval_config: Mapping[str, Any], actual_keys: Sequence[str]
) -> tuple[str, str | None, int | None]:
    if selected_bytes is None:
        return "UNVERIFIED_NO_SELECTED_KEYS", None, None
    value = _decode(selected_bytes, SELECTED_BYTES_LIMIT, "SELECTED_KEYS_JSON_INVALID")
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_PR_COUNT or any(
        not isinstance(key, str) or not _PR_KEY_RE.fullmatch(key) for key in value
    ) or len(set(value)) != len(value):
        raise BatchValidationError("SELECTED_KEYS_INVALID")
    if not set(actual_keys) <= set(value):
        raise BatchValidationError("SCORED_PR_NOT_SELECTED")
    expected_hash = hashlib.sha256("\n".join(sorted(value)).encode("utf-8")).hexdigest()
    if eval_config.get("evaluated_prs_hash") != expected_hash:
        raise BatchValidationError("EVALUATED_PRS_HASH_MISMATCH")
    # Selection is caller-provided; verify only consistency, not its origin.
    return "CALLER_LIST_HASH_AND_SUBSET_MATCH", _hash(selected_bytes), len(value)


def _preflight(run: LocalRun) -> dict[str, Any]:
    if not isinstance(run, LocalRun) or not isinstance(run.run_key, str) or not _RUN_KEY_RE.fullmatch(run.run_key):
        raise BatchValidationError("RUN_KEY_INVALID")
    if any(pattern.search(run.run_key) for pattern in _SECRET_SHAPES):
        raise BatchValidationError("RUN_KEY_SECRET_VALUE_SHAPE")
    if not isinstance(run.fetched_at, str) or not _FETCHED_AT_RE.fullmatch(run.fetched_at):
        raise BatchValidationError("FETCHED_AT_INVALID")
    offset = run.fetched_at[-6:] if run.fetched_at[-6:-5] in ("+", "-") else None
    if offset is not None:
        hours, minutes = int(offset[1:3]), int(offset[4:6])
        if hours > 14 or (hours == 14 and minutes != 0) or minutes > 59:
            raise BatchValidationError("FETCHED_AT_INVALID")
    try:
        fetched = datetime.fromisoformat(run.fetched_at.replace("Z", "+00:00"))
    except ValueError as exc:
        raise BatchValidationError("FETCHED_AT_INVALID") from exc
    if fetched.tzinfo is None or fetched.utcoffset() is None:
        raise BatchValidationError("FETCHED_AT_INVALID")
    results = _decode(run.results_bytes, RESULT_BYTES_LIMIT, "RESULTS_JSON_INVALID")
    manifest = _decode(run.manifest_bytes, MANIFEST_BYTES_LIMIT, "MANIFEST_JSON_INVALID")
    if not isinstance(results, dict):
        raise BatchValidationError("RESULTS_OBJECT_REQUIRED")
    _reject_secret_shapes(run.manifest_bytes.decode("utf-8"), manifest, "MANIFEST_SECRET_VALUE_SHAPE")
    manifest = _validate_manifest(manifest)
    keys, count = _verify_per_pr(results)
    config = results.get("eval_config")
    if not isinstance(config, dict) or any(not _nonempty_string(config.get(k), 256) for k in EVAL_FIELDS):
        raise BatchValidationError("EVAL_CONFIG_INCOMPLETE")
    if any(not _HEX64_RE.fullmatch(config[k]) for k in EVAL_FIELDS if k.endswith("hash")):
        raise BatchValidationError("EVAL_HASH_INVALID")
    if any(not _SAFE_SOURCE_LABEL_RE.fullmatch(config[k]) for k in ("classifier_model", "matcher_model")):
        raise BatchValidationError("EVALUATOR_LABEL_INVALID")
    _reject_secret_shapes("", {key: config[key] for key in ("classifier_model", "matcher_model")}, "EVALUATOR_SECRET_VALUE_SHAPE")
    micro = results.get("micro")
    micro_overall = micro.get("overall") if isinstance(micro, dict) else None
    if not isinstance(micro_overall, dict) or any(
        label not in micro_overall or not _ratio(micro_overall[label]) for label in METRICS
    ):
        raise BatchValidationError("MICRO_OVERALL_INVALID")
    semantic_hash = _scoring_semantic_hash(results, keys)
    selected_status, selected_digest, selected_count = _verify_selection(run.selected_pr_keys_bytes, config, keys)
    if run.details_bytes is not None and (not isinstance(run.details_bytes, bytes) or len(run.details_bytes) > DETAIL_BYTES_LIMIT):
        raise BatchValidationError("DETAILS_BYTES_INVALID")
    return {
        "run_key": run.run_key,
        "results_sha256": _hash(run.results_bytes),
        "results_score_semantic_sha256": semantic_hash,
        "agent_manifest_sha256": _hash(run.manifest_bytes),
        "agent_manifest_schema_blob": MANIFEST_SCHEMA_BLOB,
        "eval_config": {key: config[key] for key in EVAL_FIELDS},
        "scored_pr_count": count,
        "scored_pr_keys_sha256": _hash("\n".join(sorted(keys)).encode("utf-8")),
        "selected_pr_key_count": selected_count,
        "selected_pr_keys_sha256": selected_digest,
        "selected_pr_verification": selected_status,
        "details_sha256": _hash(run.details_bytes) if run.details_bytes is not None else None,
        "details_binding": "DIGEST_ONLY_NOT_VALIDATED" if run.details_bytes is not None else "NOT_PROVIDED",
        "micro_verification": "NOT_RECOMPUTED_SOURCE_DECLARATION_ONLY",
    }


def _load_rb1() -> Any:
    from tools import reviewbench  # Local package: no network, no publication.
    # Namespace packages can resolve parts from another checkout on sys.path.
    # Never silently normalize using an older or shadowed adapter copy.
    location = getattr(reviewbench, "__file__", None)
    expected = Path(__file__).resolve().with_name("reviewbench.py")
    if not isinstance(location, str) or Path(location).resolve() != expected:
        raise BatchValidationError("RB1_ADAPTER_LOCATION_MISMATCH")
    try:
        if _hash(expected.read_bytes()) != RB1_ADAPTER_SHA256:
            raise BatchValidationError("RB1_ADAPTER_BYTES_DRIFT")
    except OSError as exc:
        raise BatchValidationError("RB1_ADAPTER_BYTES_DRIFT") from exc
    return reviewbench


def normalize_private_batch(runs: Sequence[LocalRun], identity_index: Any) -> bytes:
    """Return byte-deterministic private per-run evidence, never a combined score.

    Accepts no workflow token, website result, shell command or URL; all bytes
    must be supplied by the caller. Each result is validated before a single
    serialized batch is returned, so failures yield no partial batch.
    """
    if not isinstance(runs, (list, tuple)) or not 1 <= len(runs) <= RUN_LIMIT:
        raise BatchValidationError("BATCH_SIZE_INVALID")
    # Preflight *every* result and collision before invoking the RB-1 adapter.
    inspected = [_preflight(item) for item in runs]
    if len({item["run_key"] for item in inspected}) != len(inspected):
        raise BatchValidationError("RUN_KEY_COLLISION")
    result_digests = [item["results_sha256"] for item in inspected]
    # Two inputs with identical raw bytes cannot constitute distinct runs.
    if len(set(result_digests)) != len(result_digests):
        raise BatchValidationError("DUPLICATE_RESULT_BYTES")
    # Raw SHA256 does not prevent whitespace, key order, number-format, PR
    # ordering or deferred metadata from disguising the same scored result.
    semantic_digests = [item["results_score_semantic_sha256"] for item in inspected]
    if len(set(semantic_digests)) != len(semantic_digests):
        raise BatchValidationError("DUPLICATE_RESULT_SEMANTICS")
    rb1 = _load_rb1()
    if not hasattr(rb1, "SourceIdentity") or not hasattr(rb1, "normalize_reviewbench") or not hasattr(rb1, "serialize_artifact"):
        raise BatchValidationError("RB1_ADAPTER_MISSING")
    source = rb1.SourceIdentity()
    if (
        getattr(source, "repository", None) != UPSTREAM_REPOSITORY
        or getattr(source, "commit", None) != UPSTREAM_COMMIT
        or getattr(source, "tree", None) != UPSTREAM_TREE
        or getattr(rb1, "ADAPTER_VERSION", None) != RB1_ADAPTER_VERSION
        or getattr(rb1, "METRICS", None) != METRICS
        or getattr(rb1, "EVAL_FIELDS", None) != EVAL_FIELDS
        or getattr(rb1, "SOURCE_BLOBS", {}).get("schema/agent-manifest.schema.json") != MANIFEST_SCHEMA_BLOB
    ):
        raise BatchValidationError("RB1_FROZEN_SOURCE_CONTRACT_DRIFT")
    output: list[dict[str, Any]] = []
    for run, meta in sorted(zip(runs, inspected), key=lambda pair: pair[1]["run_key"]):
        artifact = rb1.normalize_reviewbench(
            run.results_bytes, run.manifest_bytes, identity_index,
            fetched_at=run.fetched_at, source_identity=source,
        )
        data = _decode(rb1.serialize_artifact(artifact), RESULT_BYTES_LIMIT, "RB1_ARTIFACT_INVALID")
        if not isinstance(data, dict) or any(k not in data for k in (
            "observations", "pending_evidence", "provenance", "source_metadata",
        )):
            raise BatchValidationError("RB1_ARTIFACT_INVALID")
        ids: list[str] = []
        for key, field in (("observations", "obs_id"), ("pending_evidence", "pending_id")):
            if not isinstance(data[key], list):
                raise BatchValidationError("RB1_ARTIFACT_INVALID")
            for record in data[key]:
                if not isinstance(record, dict) or not _nonempty_string(record.get(field), 128):
                    raise BatchValidationError("RB1_RECORD_ID_MISSING")
                ids.append(record[field])
        if len(ids) != len(set(ids)):
            raise BatchValidationError("RB1_RECORD_ID_COLLISION")
        safe_core = {key: meta[key] for key in meta if key != "run_key"}
        run_ref = "rb2-run-" + hashlib.sha256(_json({"run_key": run.run_key, "bindings": safe_core})).hexdigest()[:32]
        # Every individual record is resolvably bound to one raw manifest and
        # result digest. No metadata dictionary is merged across separate runs.
        bindings = [{
            "record_id": record_id,
            "run_ref": run_ref,
            "agent_manifest_sha256": meta["agent_manifest_sha256"],
            "results_sha256": meta["results_sha256"],
        } for record_id in sorted(ids)]
        output.append({
            "run_key": run.run_key, "run_ref": run_ref,
            "source_binding": safe_core,
            "record_bindings": bindings,
            "artifact": data,
            "artifact_sha256": _hash(_json(data)),
        })
    return _json({
        "schema_version": BATCH_SCHEMA,
        "mode": "PRIVATE_CANONICAL_ONLY",
        "repository": UPSTREAM_REPOSITORY,
        "source_commit": UPSTREAM_COMMIT,
        "source_tree": UPSTREAM_TREE,
        "publication": False,
        "model_identity_authority": False,
        "leaderboard_attestation": False,
        "evidence_strength": "CALLER_HELD_BYTES_AND_SOURCE_DECLARATIONS_ONLY",
        "batch_aggregation": "NONE_PER_RUN_ONLY",
        "run_count": len(output),
        "runs": output,
    })
