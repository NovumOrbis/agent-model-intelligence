"""OFF-03 SWE-bench official leaderboard adapter.

SWE-bench leaderboard rows are retained as source-native agent/system
configurations.  A row such as ``SWE-agent + Claude`` is never collapsed into a
Claude model observation.  Every row remains PendingEvidence until a future
reviewed identity and benchmark mapping explicitly establishes otherwise.

The live path is gated by the exact environment value
``SWE_BENCH_RIGHTS_REVIEW=PASS``.  The current upstream leaderboard is licensed
CC BY-NC 4.0; this adapter does not make a legal determination about corporate
or internal use and keeps live storage disabled until the runtime gate is
explicitly reviewed.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import ssl
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

from src.contract_validation import (
    stable_json as _stable_json,
    LocalSchemaValidator,
    finite_numeric_findings,
    lint_execution_observation,
    lint_prohibited_fields,
    strict_json_dumps,
    strict_json_loads,
)
from src.ingest import SourceRunResult
from src.ingest.openrouter import IdentityIndex, IngestionArtifact


SCHEMA_VERSION = "1.2.0"
ADAPTER_VERSION = "off03-swe-bench-adapter-1.0.0"
SOURCE_CONTRACT_VERSION = "off03-swe-bench-contract-1.0.0"
SOURCE_ID = "swe-bench-leaderboard"
SOURCE_CLASS = "OFFICIAL_LEADERBOARD"
SOURCE_TIER = 2
RIGHTS_REVIEW_ENV = "SWE_BENCH_RIGHTS_REVIEW"
RIGHTS_REF = "swe-bench-leaderboard-cc-by-nc-4.0-unratified"
UPSTREAM_REPOSITORY = "SWE-bench/swe-bench.github.io"
UPSTREAM_PATH = "data/leaderboards.json"
UPSTREAM_API_BASE = "https://api.github.com"
UPSTREAM_RAW_BASE = "https://raw.githubusercontent.com"
UPSTREAM_REPOSITORY_URL = "https://github.com/SWE-bench/swe-bench.github.io"
UPSTREAM_LICENSE = "Attribution-NonCommercial 4.0 International"
UPSTREAM_LICENSE_SHORT = "CC BY-NC 4.0"
UNKNOWN = "unknown"

MAX_RESPONSE_BYTES = 16 * 1024 * 1024
MAX_LEADERBOARDS = 32
MAX_ROWS = 2_000
MAX_METADATA_BYTES = 4 * 1024 * 1024

_COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
_BLOB_RE = re.compile(r"^[0-9a-f]{40}$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SHA256_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_BRANCH_RE = re.compile(r"^[A-Za-z0-9._/-]{1,200}$")

_ROOT_KEYS = frozenset({"leaderboards"})
_LEADERBOARD_KEYS = frozenset({"name", "results"})
_RESULT_KEYS = frozenset({
    "agent",
    "agent_org",
    "checked",
    "cost",
    "date",
    "folder",
    "instance_calls",
    "instance_cost",
    "logo",
    "logs",
    "mini-swe-agent_version",
    "model_display",
    "model_org",
    "model_release_date",
    "name",
    "os_model",
    "os_system",
    "per_instance_details",
    "reasoning_effort",
    "resolved",
    "site",
    "tags",
    "trajs",
    "trajs_docent",
    "warning",
})
_REQUIRED_RESULT_KEYS = _RESULT_KEYS - {"mini-swe-agent_version", "per_instance_details"}
_DETAIL_KEYS = frozenset({"api_calls", "cost", "resolved"})
_CHECKED_STRING = "false (See README.md for info on how to get your results verified)"


class SweBenchError(Exception):
    """Base error for bounded OFF-03 acquisition or normalization."""

    code = "SWE_BENCH_ERROR"


class SourceSchemaError(SweBenchError):
    code = "SWE_BENCH_SOURCE_SCHEMA_DRIFT"


class FetchError(SweBenchError):
    code = "SWE_BENCH_FETCH_FAILED"


class RightsGateError(SweBenchError):
    code = "BLOCKED_RIGHTS_NOT_RATIFIED"


@dataclass(frozen=True)
class SweBenchAcquisition:
    """Exact pinned upstream bytes or a reviewed bounded fixture."""

    payload: dict[str, Any]
    raw_bytes: bytes
    repository: str
    branch: str
    commit: str
    upstream_path: str
    upstream_blob_sha: str
    source_sha256: str
    endpoint: str
    fetched_at: str
    fixture_subset: bool = False
    fixture_sha256: str | None = None


def _sha256(raw: bytes) -> str:
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def _git_blob_sha(raw: bytes) -> str:
    header = f"blob {len(raw)}\0".encode("ascii")
    return hashlib.sha1(header + raw).hexdigest()


def _now_utc() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _ensure_datetime(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise SourceSchemaError(f"{label} must be an ISO-8601 date-time")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise SourceSchemaError(f"{label} must be an ISO-8601 date-time") from exc
    if parsed.tzinfo is None:
        raise SourceSchemaError(f"{label} must include a timezone")
    return value


def _strict_keys(value: Mapping[str, Any], allowed: Iterable[str], label: str, *, required: Iterable[str] = ()) -> None:
    unknown = sorted(set(value) - set(allowed))
    if unknown:
        raise SourceSchemaError(f"SWE_BENCH_SOURCE_SCHEMA_DRIFT: {label} has unsupported fields: {', '.join(unknown)}")
    missing = sorted(set(required) - set(value))
    if missing:
        raise SourceSchemaError(f"SWE_BENCH_SOURCE_SCHEMA_DRIFT: {label} is missing fields: {', '.join(missing)}")


def _mapping(value: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise SourceSchemaError(f"SWE_BENCH_SOURCE_SCHEMA_DRIFT: {label} must be an object")
    return value


def _string(value: Any, label: str, *, nullable: bool = False) -> str | None:
    if value is None and nullable:
        return None
    if not isinstance(value, str) or not value:
        raise SourceSchemaError(f"SWE_BENCH_SOURCE_SCHEMA_DRIFT: {label} must be a non-empty string")
    return value


def _number(value: Any, label: str, *, nullable: bool = False, minimum: float | None = None, maximum: float | None = None) -> int | float | None:
    if value is None and nullable:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SourceSchemaError(f"SWE_BENCH_SOURCE_SCHEMA_DRIFT: {label} must be a finite number")
    try:
        finite = math.isfinite(value)
        too_large = abs(value) > 1e308
    except (OverflowError, TypeError, ValueError):
        finite = False
        too_large = True
    if not finite or too_large:
        raise SourceSchemaError(f"SWE_BENCH_SOURCE_SCHEMA_DRIFT: {label} must be a finite number")
    if minimum is not None and value < minimum:
        raise SourceSchemaError(f"SWE_BENCH_SOURCE_SCHEMA_DRIFT: {label} is below the allowed minimum")
    if maximum is not None and value > maximum:
        raise SourceSchemaError(f"SWE_BENCH_SOURCE_SCHEMA_DRIFT: {label} is above the allowed maximum")
    return value


def _integer(value: Any, label: str, *, nullable: bool = False, minimum: int = 0) -> int | None:
    result = _number(value, label, nullable=nullable, minimum=minimum)
    if result is None:
        return None
    if not isinstance(result, int):
        raise SourceSchemaError(f"SWE_BENCH_SOURCE_SCHEMA_DRIFT: {label} must be an integer")
    return result


def _boolean(value: Any, label: str, *, nullable: bool = False) -> bool | None:
    if value is None and nullable:
        return None
    if not isinstance(value, bool):
        raise SourceSchemaError(f"SWE_BENCH_SOURCE_SCHEMA_DRIFT: {label} must be boolean")
    return value


def _date_value(value: Any, label: str) -> str:
    result = _string(value, label)
    if _DATE_RE.fullmatch(result) is None:
        raise SourceSchemaError(f"SWE_BENCH_SOURCE_SCHEMA_DRIFT: {label} must be YYYY-MM-DD")
    try:
        date.fromisoformat(result)
    except ValueError as exc:
        raise SourceSchemaError(f"SWE_BENCH_SOURCE_SCHEMA_DRIFT: {label} must be a real calendar date") from exc
    return result


def _validate_detail_map(value: Any, label: str) -> dict[str, Any] | None:
    if value is None:
        return None
    mapping = _mapping(value, label)
    result: dict[str, Any] = {}
    for task_id, detail in mapping.items():
        if not isinstance(task_id, str) or not task_id:
            raise SourceSchemaError(f"SWE_BENCH_SOURCE_SCHEMA_DRIFT: {label} task ids must be non-empty strings")
        nested = _mapping(detail, f"{label}.{task_id}")
        _strict_keys(nested, _DETAIL_KEYS, f"{label}.{task_id}", required=_DETAIL_KEYS)
        result[task_id] = {
            "api_calls": _integer(nested["api_calls"], f"{label}.{task_id}.api_calls", minimum=0),
            "cost": _number(nested["cost"], f"{label}.{task_id}.cost", nullable=True, minimum=0),
            "resolved": _boolean(nested["resolved"], f"{label}.{task_id}.resolved"),
        }
    return result


def _validate_result(value: Any, scope: str, index: int) -> dict[str, Any]:
    label = f"leaderboards[{scope!r}].results[{index}]"
    row = _mapping(value, label)
    _strict_keys(row, _RESULT_KEYS, label, required=_REQUIRED_RESULT_KEYS)
    result: dict[str, Any] = {}
    result["agent"] = _string(row["agent"], f"{label}.agent")
    result["date"] = _date_value(row["date"], f"{label}.date")
    result["folder"] = _string(row["folder"], f"{label}.folder")
    result["model_display"] = _string(row["model_display"], f"{label}.model_display")
    result["name"] = _string(row["name"], f"{label}.name")
    result["os_model"] = _boolean(row["os_model"], f"{label}.os_model")
    result["os_system"] = _boolean(row["os_system"], f"{label}.os_system")
    result["resolved"] = _number(row["resolved"], f"{label}.resolved", minimum=0, maximum=100)
    tags = row["tags"]
    if not isinstance(tags, list) or any(not isinstance(tag, str) or not tag for tag in tags):
        raise SourceSchemaError(f"SWE_BENCH_SOURCE_SCHEMA_DRIFT: {label}.tags must be an array of non-empty strings")
    result["tags"] = list(tags)

    if "agent_org" in row:
        result["agent_org"] = _string(row["agent_org"], f"{label}.agent_org", nullable=True)
    if "checked" in row:
        checked = row["checked"]
        if checked is not None and not isinstance(checked, (bool, str)):
            raise SourceSchemaError(f"SWE_BENCH_SOURCE_SCHEMA_DRIFT: {label}.checked must be boolean, null, or the reviewed status string")
        if isinstance(checked, str) and checked != _CHECKED_STRING:
            raise SourceSchemaError(f"SWE_BENCH_SOURCE_SCHEMA_DRIFT: {label}.checked contains an unknown verification status")
        result["checked"] = checked
    for key in ("cost", "instance_calls", "instance_cost"):
        if key in row:
            result[key] = _number(row[key], f"{label}.{key}", nullable=True, minimum=0)
    if "logo" in row:
        logo = row["logo"]
        if logo is not None and (not isinstance(logo, list) or any(not isinstance(item, str) for item in logo)):
            raise SourceSchemaError(f"SWE_BENCH_SOURCE_SCHEMA_DRIFT: {label}.logo must be null or an array of strings")
        result["logo"] = list(logo) if isinstance(logo, list) else None
    for key in ("logs", "trajs"):
        if key in row:
            item = row[key]
            if item is not None and not isinstance(item, (str, bool)):
                raise SourceSchemaError(f"SWE_BENCH_SOURCE_SCHEMA_DRIFT: {label}.{key} has an unsupported type")
            result[key] = item
    if "mini-swe-agent_version" in row:
        result["mini-swe-agent_version"] = _string(row["mini-swe-agent_version"], f"{label}.mini-swe-agent_version")
    if "model_org" in row:
        result["model_org"] = _string(row["model_org"], f"{label}.model_org", nullable=True)
    if "model_release_date" in row:
        result["model_release_date"] = _integer(row["model_release_date"], f"{label}.model_release_date", nullable=True, minimum=0)
    if "per_instance_details" in row:
        result["per_instance_details"] = _validate_detail_map(row["per_instance_details"], f"{label}.per_instance_details")
    if "reasoning_effort" in row:
        result["reasoning_effort"] = _string(row["reasoning_effort"], f"{label}.reasoning_effort", nullable=True)
    if "site" in row:
        site = row["site"]
        if site is not None and not isinstance(site, (str, list)):
            raise SourceSchemaError(f"SWE_BENCH_SOURCE_SCHEMA_DRIFT: {label}.site has an unsupported type")
        if isinstance(site, list) and any(not isinstance(item, str) for item in site):
            raise SourceSchemaError(f"SWE_BENCH_SOURCE_SCHEMA_DRIFT: {label}.site list must contain strings")
        result["site"] = list(site) if isinstance(site, list) else site
    if "trajs_docent" in row:
        item = row["trajs_docent"]
        if item is not None and not isinstance(item, (str, bool)):
            raise SourceSchemaError(f"SWE_BENCH_SOURCE_SCHEMA_DRIFT: {label}.trajs_docent has an unsupported type")
        result["trajs_docent"] = item
    if "warning" in row:
        result["warning"] = _string(row["warning"], f"{label}.warning", nullable=True)
    return result


def validate_leaderboards(value: Any) -> dict[str, Any]:
    """Validate the exact current root/leaderboard/result shape."""

    root = _mapping(value, "SWE-bench leaderboard root")
    _strict_keys(root, _ROOT_KEYS, "SWE-bench leaderboard root", required=_ROOT_KEYS)
    leaderboards = root["leaderboards"]
    if not isinstance(leaderboards, list) or not leaderboards or len(leaderboards) > MAX_LEADERBOARDS:
        raise SourceSchemaError("SWE_BENCH_SOURCE_SCHEMA_DRIFT: leaderboards must be a bounded non-empty array")
    normalized: list[dict[str, Any]] = []
    seen_scopes: set[str] = set()
    seen_row_ids: set[tuple[str, str]] = set()
    total_rows = 0
    for leaderboard_index, raw_leaderboard in enumerate(leaderboards):
        label = f"leaderboards[{leaderboard_index}]"
        leaderboard = _mapping(raw_leaderboard, label)
        _strict_keys(leaderboard, _LEADERBOARD_KEYS, label, required=_LEADERBOARD_KEYS)
        scope = _string(leaderboard["name"], f"{label}.name")
        if scope in seen_scopes:
            raise SourceSchemaError(f"SWE_BENCH_SOURCE_SCHEMA_DRIFT: duplicate leaderboard split: {scope}")
        seen_scopes.add(scope)
        rows = leaderboard["results"]
        if not isinstance(rows, list) or len(rows) > MAX_ROWS:
            raise SourceSchemaError(f"SWE_BENCH_SOURCE_SCHEMA_DRIFT: {label}.results must be a bounded array")
        normalized_rows: list[dict[str, Any]] = []
        for row_index, raw_row in enumerate(rows):
            row = _validate_result(raw_row, scope, row_index)
            row_id = (scope, row["folder"])
            if row_id in seen_row_ids:
                raise SourceSchemaError(
                    f"SWE_BENCH_SOURCE_SCHEMA_DRIFT: duplicate/conflicting source row identity: {scope}:{row['folder']}"
                )
            seen_row_ids.add(row_id)
            normalized_rows.append(row)
            total_rows += 1
            if total_rows > MAX_ROWS:
                raise SourceSchemaError("SWE_BENCH_SOURCE_SCHEMA_DRIFT: total result row count exceeds adapter bounds")
        normalized.append({"name": scope, "results": normalized_rows})
    return {"leaderboards": normalized}


def _validate_commit(value: Any, label: str) -> str:
    if not isinstance(value, str) or _COMMIT_RE.fullmatch(value) is None:
        raise FetchError(f"{label} was not a full commit SHA")
    return value


def _validate_blob(value: Any, label: str) -> str:
    if not isinstance(value, str) or _BLOB_RE.fullmatch(value) is None:
        raise FetchError(f"{label} was not a valid blob SHA")
    return value


def _validate_https_url(value: Any, label: str, *, host: str | None = None) -> str:
    result = _string(value, label)
    parsed = urllib.parse.urlparse(result)
    if parsed.scheme != "https" or (host is not None and parsed.hostname != host):
        raise FetchError(f"{label} must use HTTPS and the reviewed upstream host")
    if parsed.username or parsed.password:
        raise FetchError(f"{label} must not contain credentials")
    return result


def _content_type(headers: Any) -> str | None:
    if headers is None:
        return None
    try:
        value = headers.get_content_type()
    except AttributeError:
        value = None
    if value:
        return str(value).lower()
    try:
        value = headers.get("Content-Type")
    except AttributeError:
        value = None
    return str(value).split(";", 1)[0].strip().lower() if value else None


def _bounded_body(response: Any) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while total <= MAX_RESPONSE_BYTES:
        chunk = response.read(min(64 * 1024, MAX_RESPONSE_BYTES + 1 - total))
        if not chunk:
            break
        if not isinstance(chunk, bytes):
            raise FetchError("SWE-bench response body was not bytes")
        chunks.append(chunk)
        total += len(chunk)
        if total > MAX_RESPONSE_BYTES:
            raise FetchError("SWE-bench response body exceeded the bounded size")
    return b"".join(chunks)


class SweBenchHTTPClient:
    """GitHub client that resolves branch -> commit -> exact blob before parsing."""

    def __init__(self, *, opener: Any | None = None, timeout: float = 20) -> None:
        if timeout <= 0:
            raise ValueError("SWE-bench timeout must be positive")
        self.opener = opener or urllib.request.urlopen
        self.timeout = timeout

    def _open(self, request: urllib.request.Request) -> Any:
        if hasattr(self.opener, "open"):
            return self.opener.open(request, timeout=self.timeout)
        if self.opener is urllib.request.urlopen:
            return self.opener(request, timeout=self.timeout, context=ssl.create_default_context())
        return self.opener(request, timeout=self.timeout)

    def get(self, url: str, *, accept: str) -> tuple[bytes, str | None]:
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme != "https" or parsed.hostname not in {"api.github.com", "raw.githubusercontent.com"}:
            raise FetchError("SWE-bench request escaped the reviewed GitHub HTTPS hosts")
        request = urllib.request.Request(
            url,
            headers={"Accept": accept, "User-Agent": "AMI-V0-off03/1.0"},
            method="GET",
        )
        try:
            response = self._open(request)
            try:
                final_url = response.geturl() if hasattr(response, "geturl") else url
                final_parsed = urllib.parse.urlparse(final_url)
                if final_parsed.scheme != "https" or final_parsed.hostname not in {"api.github.com", "raw.githubusercontent.com"}:
                    raise FetchError("SWE-bench response redirected outside the reviewed GitHub HTTPS hosts")
                body = _bounded_body(response)
                return body, _content_type(getattr(response, "headers", None))
            finally:
                close = getattr(response, "close", None)
                if callable(close):
                    close()
        except urllib.error.HTTPError as exc:
            raise FetchError(f"GitHub returned HTTP {int(exc.code)}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise FetchError(f"SWE-bench HTTPS request failed: {type(exc).__name__}") from None

    def get_json(self, url: str, *, accept: str = "application/vnd.github+json") -> Mapping[str, Any]:
        body, content_type = self.get(url, accept=accept)
        if content_type not in {"application/json", "application/vnd.github+json"}:
            raise FetchError("GitHub JSON response content type was not JSON")
        try:
            value = strict_json_loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            raise FetchError("GitHub JSON response was not strict UTF-8 JSON") from exc
        return _mapping(value, "GitHub JSON response")

    def resolve_default_branch(self) -> str:
        url = f"{UPSTREAM_API_BASE}/repos/{UPSTREAM_REPOSITORY}"
        payload = self.get_json(url)
        branch = _string(payload.get("default_branch"), "GitHub default_branch")
        if _BRANCH_RE.fullmatch(branch) is None:
            raise FetchError("GitHub default branch contains unsupported characters")
        return branch

    def resolve_branch_commit(self, branch: str) -> str:
        if _BRANCH_RE.fullmatch(branch) is None:
            raise FetchError("GitHub branch is invalid")
        encoded_branch = urllib.parse.quote(branch, safe="")
        payload = self.get_json(f"{UPSTREAM_API_BASE}/repos/{UPSTREAM_REPOSITORY}/commits/{encoded_branch}")
        return _validate_commit(payload.get("sha"), "GitHub branch commit")

    def fetch_pinned_file(self, commit: str) -> tuple[bytes, str]:
        commit = _validate_commit(commit, "upstream commit")
        encoded_path = urllib.parse.quote(UPSTREAM_PATH, safe="/")
        metadata_url = (
            f"{UPSTREAM_API_BASE}/repos/{UPSTREAM_REPOSITORY}/contents/{encoded_path}?"
            + urllib.parse.urlencode({"ref": commit})
        )
        metadata = self.get_json(metadata_url)
        if metadata.get("type") != "file" or metadata.get("path") != UPSTREAM_PATH:
            raise FetchError("GitHub contents metadata did not identify the exact leaderboard file")
        blob_sha = _validate_blob(metadata.get("sha"), "GitHub leaderboard blob")
        raw_url = f"{UPSTREAM_RAW_BASE}/{UPSTREAM_REPOSITORY}/{commit}/{UPSTREAM_PATH}"
        raw_url = _validate_https_url(raw_url, "leaderboard raw URL", host="raw.githubusercontent.com")
        body, content_type = self.get(raw_url, accept="application/vnd.github.raw+json")
        if content_type not in {"application/json", "text/plain"}:
            raise FetchError("SWE-bench leaderboard raw response content type was not JSON-compatible")
        if _git_blob_sha(body) != blob_sha:
            raise FetchError("SWE-bench raw bytes did not match the exact GitHub blob SHA")
        return body, blob_sha

    def acquire(self, *, fetched_at: str | None = None) -> SweBenchAcquisition:
        timestamp = _ensure_datetime(fetched_at or _now_utc(), "fetched_at")
        branch = self.resolve_default_branch()
        commit = self.resolve_branch_commit(branch)
        raw_bytes, blob_sha = self.fetch_pinned_file(commit)
        try:
            payload = strict_json_loads(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            raise SourceSchemaError("SWE-bench leaderboard was not strict UTF-8 JSON") from exc
        return SweBenchAcquisition(
            payload=validate_leaderboards(payload),
            raw_bytes=raw_bytes,
            repository=UPSTREAM_REPOSITORY,
            branch=branch,
            commit=commit,
            upstream_path=UPSTREAM_PATH,
            upstream_blob_sha=blob_sha,
            source_sha256=_sha256(raw_bytes),
            endpoint=f"{UPSTREAM_RAW_BASE}/{UPSTREAM_REPOSITORY}/{commit}/{UPSTREAM_PATH}",
            fetched_at=timestamp,
        )


_FIXTURE_MANIFEST_KEYS = frozenset({
    "source_id",
    "source_contract_version",
    "adapter_version",
    "upstream_repository",
    "upstream_default_branch",
    "upstream_commit",
    "upstream_path",
    "upstream_blob_sha",
    "source_sha256",
    "upstream_license",
    "fixture_file",
    "fixture_sha256",
    "fixture_subset",
    "fixture_leaderboard_count",
    "fixture_row_count",
})


def load_fixture(fixture_dir: Path, *, fetched_at: str | None = None) -> SweBenchAcquisition:
    """Load a sanitized bounded fixture while retaining its upstream pin metadata."""

    manifest_path = fixture_dir / "fixture_manifest.json"
    try:
        manifest = strict_json_loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise SourceSchemaError(f"cannot read SWE-bench fixture manifest: {manifest_path}") from exc
    manifest = _mapping(manifest, "SWE-bench fixture manifest")
    _strict_keys(manifest, _FIXTURE_MANIFEST_KEYS, "SWE-bench fixture manifest", required=_FIXTURE_MANIFEST_KEYS)
    if manifest["source_id"] != SOURCE_ID or manifest["source_contract_version"] != SOURCE_CONTRACT_VERSION:
        raise SourceSchemaError("SWE-bench fixture source identity does not match OFF-03")
    if manifest["adapter_version"] != ADAPTER_VERSION:
        raise SourceSchemaError("SWE-bench fixture adapter version does not match OFF-03")
    repository = _string(manifest["upstream_repository"], "fixture upstream_repository")
    branch = _string(manifest["upstream_default_branch"], "fixture upstream_default_branch")
    if repository != UPSTREAM_REPOSITORY or _BRANCH_RE.fullmatch(branch) is None:
        raise SourceSchemaError("SWE-bench fixture upstream repository/branch is invalid")
    commit = _validate_commit(manifest["upstream_commit"], "fixture upstream_commit")
    blob_sha = _validate_blob(manifest["upstream_blob_sha"], "fixture upstream_blob_sha")
    path = _string(manifest["upstream_path"], "fixture upstream_path")
    if path != UPSTREAM_PATH or manifest["upstream_license"] != UPSTREAM_LICENSE:
        raise SourceSchemaError("SWE-bench fixture upstream pin or license does not match OFF-03")
    source_sha256 = _string(manifest["source_sha256"], "fixture source_sha256")
    if not _SHA256_RE.fullmatch(source_sha256):
        raise SourceSchemaError("SWE-bench fixture source_sha256 is invalid")
    fixture_file = _string(manifest["fixture_file"], "fixture_file")
    if Path(fixture_file).name != fixture_file or not fixture_file.endswith(".json"):
        raise SourceSchemaError("SWE-bench fixture_file must be a local JSON filename")
    if manifest["fixture_subset"] is not True:
        raise SourceSchemaError("SWE-bench fixture_subset must be true")
    counts = (manifest["fixture_leaderboard_count"], manifest["fixture_row_count"])
    if any(isinstance(item, bool) or not isinstance(item, int) or item < 1 for item in counts):
        raise SourceSchemaError("SWE-bench fixture counts must be positive integers")
    fixture_path = fixture_dir / fixture_file
    try:
        raw_bytes = fixture_path.read_bytes()
    except OSError as exc:
        raise SourceSchemaError(f"cannot read SWE-bench fixture source: {fixture_path}") from exc
    fixture_sha256 = _string(manifest["fixture_sha256"], "fixture_sha256")
    if not _SHA256_RE.fullmatch(fixture_sha256) or _sha256(raw_bytes) != fixture_sha256:
        raise SourceSchemaError("SWE-bench fixture source SHA256 does not match fixture manifest")
    try:
        payload = strict_json_loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise SourceSchemaError("SWE-bench fixture source was not strict UTF-8 JSON") from exc
    normalized = validate_leaderboards(payload)
    if len(normalized["leaderboards"]) != manifest["fixture_leaderboard_count"]:
        raise SourceSchemaError("SWE-bench fixture leaderboard count does not match manifest")
    row_count = sum(len(item["results"]) for item in normalized["leaderboards"])
    if row_count != manifest["fixture_row_count"]:
        raise SourceSchemaError("SWE-bench fixture row count does not match manifest")
    endpoint = f"{UPSTREAM_RAW_BASE}/{UPSTREAM_REPOSITORY}/{commit}/{UPSTREAM_PATH}"
    return SweBenchAcquisition(
        payload=normalized,
        raw_bytes=raw_bytes,
        repository=repository,
        branch=branch,
        commit=commit,
        upstream_path=path,
        upstream_blob_sha=blob_sha,
        source_sha256=source_sha256,
        endpoint=endpoint,
        fetched_at=_ensure_datetime(fetched_at or _now_utc(), "fetched_at"),
        fixture_subset=True,
        fixture_sha256=fixture_sha256,
    )


def _contract_fingerprint() -> str:
    material = {
        "adapter": ADAPTER_VERSION,
        "contract": SOURCE_CONTRACT_VERSION,
        "root_keys": sorted(_ROOT_KEYS),
        "leaderboard_keys": sorted(_LEADERBOARD_KEYS),
        "result_keys": sorted(_RESULT_KEYS),
        "required_result_keys": sorted(_REQUIRED_RESULT_KEYS),
        "detail_keys": sorted(_DETAIL_KEYS),
        "checked_string": _CHECKED_STRING,
        "upstream_path": UPSTREAM_PATH,
    }
    return _sha256(_stable_json(material).encode("utf-8"))


def _scope_id(scope: str) -> str:
    value = re.sub(r"[^a-z0-9]+", "_", scope.lower()).strip("_")
    return value or "unknown"


def _row_id(scope: str, row: Mapping[str, Any]) -> str:
    return f"{scope}:{row['folder']}"


def _detail_summary(details: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if details is None:
        return None
    encoded = _stable_json(details).encode("utf-8")
    return {"count": len(details), "sha256": _sha256(encoded)}


def _source_row_projection(scope: str, row: Mapping[str, Any], *, preserve_details: bool) -> dict[str, Any]:
    projection = {key: value for key, value in row.items() if key != "per_instance_details"}
    projection["split"] = scope
    projection["row_id"] = _row_id(scope, row)
    if preserve_details:
        projection["per_instance_details"] = row.get("per_instance_details")
    else:
        projection["per_instance_details"] = _detail_summary(row.get("per_instance_details"))
    return projection


def _attribution(scope: str, row: Mapping[str, Any]) -> str:
    return (
        "SWE-bench official leaderboard; split="
        f"{scope}; source-native system={row['name']}; date={row['date']}; "
        f"resolved={row['resolved']}; checked={row.get('checked', UNKNOWN)}. "
        "The row is retained as agent/system evidence and is not attributed to a bare model."
    )


def _provenance(
    *,
    scope: str,
    row: Mapping[str, Any],
    acquisition: SweBenchAcquisition,
    schema_fingerprint: str,
) -> dict[str, Any]:
    material = {"source_id": SOURCE_ID, "scope": scope, "row_id": _row_id(scope, row)}
    reference = f"prov-swe-{hashlib.sha256(_stable_json(material).encode('utf-8')).hexdigest()[:24]}"
    return {
        "schema_version": SCHEMA_VERSION,
        "provenance_ref": reference,
        "source_id": SOURCE_ID,
        "source_tier": SOURCE_TIER,
        "endpoint": acquisition.endpoint,
        "as_of": None,
        "fetched_at": acquisition.fetched_at,
        "acquisition": "INGESTED",
        "source_identity_seen": _row_id(scope, row),
        "resolved_to": None,
        "mapping_basis": "exact_id",
        "attribution": _attribution(scope, row),
        "rights_ref": RIGHTS_REF,
        "payload_sha256": acquisition.source_sha256 if not acquisition.fixture_subset else _sha256(acquisition.raw_bytes),
        "adapter_version": ADAPTER_VERSION,
        "source_schema_fingerprint": schema_fingerprint,
        "source_snapshot_id": acquisition.commit,
    }


def normalize_acquisition(acquisition: SweBenchAcquisition, identity_index: IdentityIndex | None = None) -> IngestionArtifact:
    """Retain one PendingEvidence item per system row without model collapse."""

    payload = validate_leaderboards(acquisition.payload)
    fetched_at = _ensure_datetime(acquisition.fetched_at, "fetched_at")
    fingerprint = _contract_fingerprint()
    source_rows: list[dict[str, Any]] = []
    artifact = IngestionArtifact(
        source_status={SOURCE_ID: "ok"},
        source_metadata={
            SOURCE_ID: {
                "adapter_version": ADAPTER_VERSION,
                "source_contract_version": SOURCE_CONTRACT_VERSION,
                "source_class": SOURCE_CLASS,
                "endpoint": acquisition.endpoint,
                "repository": acquisition.repository,
                "default_branch": acquisition.branch,
                "upstream_commit": acquisition.commit,
                "upstream_path": acquisition.upstream_path,
                "upstream_blob_sha": acquisition.upstream_blob_sha,
                "source_sha256": acquisition.source_sha256,
                "payload_digest": _sha256(acquisition.raw_bytes),
                "upstream_license": UPSTREAM_LICENSE,
                "upstream_license_short": UPSTREAM_LICENSE_SHORT,
                "rights_ref": RIGHTS_REF,
                "rights_state": "FIXTURE_ONLY_CC_BY_NC_4_0" if acquisition.fixture_subset else "RUNTIME_GATE_PASS_REVIEW_REQUIRED",
                "rights_basis": "Official repository LICENSE is CC BY-NC 4.0; legal corporate/internal-use status is not determined here.",
                "attribution": "SWE-bench official leaderboard",
                "publication": False,
                "fixture_subset": acquisition.fixture_subset,
                "fixture_sha256": acquisition.fixture_sha256,
                "fetched_at": fetched_at,
                "source_schema_fingerprint": fingerprint,
                "source_result_fields": sorted(_RESULT_KEYS),
                "source_row_projection_mode": "full_fixture; bounded_live_detail_digest",
                "leaderboard_splits": [],
                "source_rows": source_rows,
            }
        },
    )
    for leaderboard in payload["leaderboards"]:
        scope = leaderboard["name"]
        artifact.source_metadata[SOURCE_ID]["leaderboard_splits"].append(scope)
        for row in leaderboard["results"]:
            source_rows.append(_source_row_projection(scope, row, preserve_details=acquisition.fixture_subset))
            provenance = _provenance(
                scope=scope,
                row=row,
                acquisition=acquisition,
                schema_fingerprint=fingerprint,
            )
            artifact.provenance.append(provenance)
            benchmark = {
                "id": f"swe-bench.{_scope_id(scope)}",
                "version": f"commit:{acquisition.commit}",
                "policy_version": None,
                "source_label": f"SWE-bench leaderboard split: {scope}",
                "harness": None,
            }
            metric = {
                "kind": "source_defined",
                "value": row["resolved"],
                "unit": "percent",
                "n": None,
                "stddev": None,
                "source_label": "resolved",
            }
            aggregation = {
                "kind": "benchmark_aggregate",
                "window_size": None,
                "window_unit": None,
                "population_n": None,
            }
            temporal = {
                "aggregate_as_of": None,
                "observed_at": None,
                "window_start": None,
                "window_end": None,
            }
            attribution = provenance["attribution"]
            pending_material = {
                "source_id": _row_id(scope, row),
                "benchmark": benchmark,
                "metric": metric,
                "aggregation": aggregation,
            }
            artifact.pending_evidence.append({
                "schema_version": SCHEMA_VERSION,
                "pending_id": f"pending-swe-{hashlib.sha256(_stable_json(pending_material).encode('utf-8')).hexdigest()[:24]}",
                "source_identity_label": row["name"],
                "source_id": _row_id(scope, row),
                "task_ref": None,
                "harness_ref": {
                    "harness_id": None,
                    "harness_version": None,
                    "source_label": f"SWE-bench leaderboard split: {scope}",
                },
                "invocation_profile": {
                    "reasoning_config": row.get("reasoning_effort") or UNKNOWN,
                    "harness": UNKNOWN,
                    "harness_version": None,
                    "effort_label": row.get("reasoning_effort"),
                    "provider_ref": None,
                },
                "benchmark": benchmark,
                "metric": metric,
                "aggregation": aggregation,
                "temporal": temporal,
                "as_of": None,
                "fetched_at": fetched_at,
                "attribution": attribution,
                "provenance_ref": provenance["provenance_ref"],
            })
            artifact.unresolved_identities.append({
                "schema_version": SCHEMA_VERSION,
                "seen_as": _row_id(scope, row),
                "surface": "swe-bench",
                "appeared_in": SOURCE_ID,
                "note": (
                    "This is an agent/system configuration row, not a bare model result; "
                    "multi-model tags and system metadata remain source-native and unresolved."
                ),
            })
    metadata = artifact.source_metadata[SOURCE_ID]
    metadata["source_rows"] = source_rows
    metadata["record_count"] = len(source_rows)
    metadata["pending_count"] = len(artifact.pending_evidence)
    metadata["observation_count"] = len(artifact.observations)
    metadata["leaderboard_count"] = len(payload["leaderboards"])
    metadata["source_row_count"] = len(source_rows)
    encoded_metadata = _stable_json(metadata).encode("utf-8")
    if len(encoded_metadata) > MAX_METADATA_BYTES:
        raise SourceSchemaError("SWE-bench normalized source metadata exceeded the bounded serialization size")
    return artifact.sorted_copy()


def validate_swe_bench_artifact(artifact: IngestionArtifact, validator: LocalSchemaValidator | None = None) -> list[str]:
    """Validate the generic contract plus the no-model-collapse invariant."""

    from src.ingest.openrouter import validate_artifact

    value = artifact.sorted_copy()
    findings = list(validate_artifact(value, validator or LocalSchemaValidator()))
    metadata = value.source_metadata.get(SOURCE_ID)
    if not isinstance(metadata, Mapping):
        findings.append("SourceMetadata: SWE_BENCH_SOURCE_METADATA_MISSING")
    else:
        for field in (
            "adapter_version",
            "source_contract_version",
            "rights_ref",
            "attribution",
            "endpoint",
            "repository",
            "default_branch",
            "upstream_path",
            "upstream_license",
            "payload_digest",
            "upstream_commit",
            "upstream_blob_sha",
            "source_sha256",
            "source_schema_fingerprint",
        ):
            if not isinstance(metadata.get(field), str) or not metadata[field]:
                findings.append(f"SourceMetadata[{SOURCE_ID}]: {field} missing")
        if not _SHA256_RE.fullmatch(str(metadata.get("payload_digest", ""))):
            findings.append(f"SourceMetadata[{SOURCE_ID}]: payload_digest invalid")
        if not _SHA256_RE.fullmatch(str(metadata.get("source_sha256", ""))):
            findings.append(f"SourceMetadata[{SOURCE_ID}]: source_sha256 invalid")
        if not _COMMIT_RE.fullmatch(str(metadata.get("upstream_commit", ""))):
            findings.append(f"SourceMetadata[{SOURCE_ID}]: upstream_commit invalid")
        if not _BLOB_RE.fullmatch(str(metadata.get("upstream_blob_sha", ""))):
            findings.append(f"SourceMetadata[{SOURCE_ID}]: upstream_blob_sha invalid")
        upstream_commit = metadata.get("upstream_commit")
        expected_endpoint = (
            f"{UPSTREAM_RAW_BASE}/{UPSTREAM_REPOSITORY}/{upstream_commit}/{UPSTREAM_PATH}"
            if isinstance(upstream_commit, str) and _COMMIT_RE.fullmatch(upstream_commit)
            else None
        )
        if metadata.get("repository") != UPSTREAM_REPOSITORY:
            findings.append(f"SourceMetadata[{SOURCE_ID}]: repository mismatch")
        if not isinstance(metadata.get("default_branch"), str) or _BRANCH_RE.fullmatch(metadata["default_branch"]) is None:
            findings.append(f"SourceMetadata[{SOURCE_ID}]: default_branch invalid")
        if metadata.get("upstream_path") != UPSTREAM_PATH:
            findings.append(f"SourceMetadata[{SOURCE_ID}]: upstream_path mismatch")
        if metadata.get("upstream_license") != UPSTREAM_LICENSE:
            findings.append(f"SourceMetadata[{SOURCE_ID}]: upstream_license mismatch")
        if expected_endpoint is not None and metadata.get("endpoint") != expected_endpoint:
            findings.append(f"SourceMetadata[{SOURCE_ID}]: endpoint mismatch")
        if metadata.get("source_schema_fingerprint") != _contract_fingerprint():
            findings.append(f"SourceMetadata[{SOURCE_ID}]: source_schema_fingerprint mismatch")
        rows = metadata.get("source_rows")
        if not isinstance(rows, list) or len(rows) != metadata.get("record_count"):
            findings.append(f"SourceMetadata[{SOURCE_ID}]: source_rows count mismatch")
        else:
            for row_index, row in enumerate(rows):
                if not isinstance(row, Mapping) or not isinstance(row.get("split"), str) or not isinstance(row.get("row_id"), str):
                    findings.append(f"SourceMetadata[{SOURCE_ID}].source_rows[{row_index}]: source row identity missing")
                elif row["row_id"] != f"{row['split']}:{row.get('folder', '')}":
                    findings.append(f"SourceMetadata[{SOURCE_ID}].source_rows[{row_index}]: source row identity mismatch")
        splits = metadata.get("leaderboard_splits")
        if not isinstance(splits, list) or any(not isinstance(split, str) for split in splits):
            findings.append(f"SourceMetadata[{SOURCE_ID}]: leaderboard_splits invalid")
        elif len(splits) != metadata.get("leaderboard_count") or len(set(splits)) != len(splits):
            findings.append(f"SourceMetadata[{SOURCE_ID}]: leaderboard_splits count mismatch")
        if metadata.get("publication") is not False:
            findings.append(f"SourceMetadata[{SOURCE_ID}]: PUBLICATION_MUST_REMAIN_DISABLED")
    if value.model_records or value.observations:
        findings.append("SWE_BENCH: SYSTEM_ROWS_MUST_REMAIN_PENDING: no model or observation output is allowed")
    unresolved_ids = {item.get("seen_as") for item in value.unresolved_identities}
    for index, pending in enumerate(value.pending_evidence):
        if pending.get("source_id") not in unresolved_ids:
            findings.append(f"PendingEvidence[{index}]: SYSTEM_ROW_UNRESOLVED_TRACE_MISSING")
    metadata_endpoint = metadata.get("endpoint") if isinstance(metadata, Mapping) else None
    metadata_commit = metadata.get("upstream_commit") if isinstance(metadata, Mapping) else None
    metadata_payload_digest = metadata.get("payload_digest") if isinstance(metadata, Mapping) else None
    for index, provenance in enumerate(value.provenance):
        if provenance.get("source_id") != SOURCE_ID:
            findings.append(f"Provenance[{index}]: SOURCE_ID_MISMATCH")
        if metadata_endpoint is not None and provenance.get("endpoint") != metadata_endpoint:
            findings.append(f"Provenance[{index}]: ENDPOINT_MISMATCH")
        if metadata_commit is not None and provenance.get("source_snapshot_id") != metadata_commit:
            findings.append(f"Provenance[{index}]: SOURCE_COMMIT_MISMATCH")
        if metadata_payload_digest is not None and provenance.get("payload_sha256") != metadata_payload_digest:
            findings.append(f"Provenance[{index}]: PAYLOAD_DIGEST_MISMATCH")
    for object_type, objects in (
        ("PendingEvidence", value.pending_evidence),
        ("UnresolvedIdentity", value.unresolved_identities),
        ("Provenance", value.provenance),
    ):
        for index, item in enumerate(objects):
            for finding in lint_prohibited_fields(item):
                findings.append(f"{object_type}[{index}] {finding.format()}")
            if object_type == "PendingEvidence":
                for finding in lint_execution_observation(item, pending=True):
                    findings.append(f"PendingEvidence[{index}] {finding.format()}")
    findings.extend(finding.format() for finding in finite_numeric_findings(value.semantic_value()))
    return sorted(set(findings))


def _result_from_artifact(artifact: IngestionArtifact, acquisition: SweBenchAcquisition, *, rights_state: str) -> SourceRunResult:
    findings = validate_swe_bench_artifact(artifact)
    if findings:
        raise SourceSchemaError("; ".join(findings))
    return SourceRunResult(
        source_id=SOURCE_ID,
        adapter_version=ADAPTER_VERSION,
        status="SUCCESS",
        source_contract_version=SOURCE_CONTRACT_VERSION,
        fetched_at=acquisition.fetched_at,
        provenance=tuple(artifact.provenance),
        source_digest=_sha256(acquisition.raw_bytes),
        observation_count=len(artifact.observations),
        pending_evidence_count=len(artifact.pending_evidence),
        rights_state=rights_state,
        artifact=artifact,
    )


def _failed_result(*, status: str, fetched_at: str, error_code: str, rights_state: str = "UNKNOWN") -> SourceRunResult:
    return SourceRunResult(
        source_id=SOURCE_ID,
        adapter_version=ADAPTER_VERSION,
        status=status,
        source_contract_version=SOURCE_CONTRACT_VERSION,
        fetched_at=fetched_at,
        error_code=error_code,
        rights_state=rights_state,
    )


def run_swe_bench(
    *,
    mode: str = "fixture",
    fixture_dir: Path | None = None,
    fetched_at: str | None = None,
    client: SweBenchHTTPClient | None = None,
) -> SourceRunResult:
    """Run fixture mode or the exact rights-gated live source path."""

    timestamp = _ensure_datetime(fetched_at or _now_utc(), "fetched_at")
    if mode not in {"fixture", "live"}:
        return _failed_result(status="SOURCE_DRIFT", fetched_at=timestamp, error_code="SWE_BENCH_UNSUPPORTED_MODE")
    if mode == "live" and os.environ.get(RIGHTS_REVIEW_ENV) != "PASS":
        return _failed_result(
            status="BLOCKED_RIGHTS",
            fetched_at=timestamp,
            error_code="BLOCKED_RIGHTS_NOT_RATIFIED",
            rights_state="UNRATIFIED_CC_BY_NC_4_0",
        )
    try:
        if mode == "fixture":
            project_root = Path(__file__).resolve().parents[2]
            acquisition = load_fixture(fixture_dir or project_root / "fixtures" / "swe-bench", fetched_at=timestamp)
            rights_state = "FIXTURE_ONLY_CC_BY_NC_4_0"
        else:
            acquisition = (client or SweBenchHTTPClient()).acquire(fetched_at=timestamp)
            rights_state = "RUNTIME_GATE_PASS_REVIEW_REQUIRED"
        artifact = normalize_acquisition(acquisition)
        return _result_from_artifact(artifact, acquisition, rights_state=rights_state)
    except SourceSchemaError as exc:
        return _failed_result(status="SOURCE_DRIFT", fetched_at=timestamp, error_code=exc.code)
    except SweBenchError as exc:
        return _failed_result(status="FAILED_SOURCE", fetched_at=timestamp, error_code=exc.code)
    except Exception:  # noqa: BLE001 - source failures become an explicit envelope without echoing details
        return _failed_result(status="FAILED_SOURCE", fetched_at=timestamp, error_code="SWE_BENCH_UNEXPECTED_FAILURE")


def run_off03(**kwargs: Any) -> SourceRunResult:
    """Compatibility name used by the OFF-03 CLI and focused tests."""

    return run_swe_bench(**kwargs)


def artifact_to_dict(artifact: IngestionArtifact) -> dict[str, Any]:
    value = artifact.sorted_copy()
    return {
        "model_records": value.model_records,
        "observations": value.observations,
        "unresolved_identities": value.unresolved_identities,
        "pending_evidence": value.pending_evidence,
        "provenance": value.provenance,
        "source_status": value.source_status,
        "source_metadata": value.source_metadata,
    }


def artifact_from_dict(value: Mapping[str, Any]) -> IngestionArtifact:
    return IngestionArtifact(
        model_records=[dict(item) for item in value.get("model_records", [])],
        observations=[dict(item) for item in value.get("observations", [])],
        unresolved_identities=[dict(item) for item in value.get("unresolved_identities", [])],
        pending_evidence=[dict(item) for item in value.get("pending_evidence", [])],
        provenance=[dict(item) for item in value.get("provenance", [])],
        source_status=dict(value.get("source_status", {})),
        source_metadata={key: dict(item) for key, item in value.get("source_metadata", {}).items()},
    )


__all__ = [
    "ADAPTER_VERSION",
    "FetchError",
    "RIGHTS_REF",
    "RIGHTS_REVIEW_ENV",
    "SOURCE_CONTRACT_VERSION",
    "SOURCE_ID",
    "SourceSchemaError",
    "SweBenchAcquisition",
    "SweBenchHTTPClient",
    "artifact_from_dict",
    "artifact_to_dict",
    "load_fixture",
    "normalize_acquisition",
    "run_off03",
    "run_swe_bench",
    "validate_leaderboards",
    "validate_swe_bench_artifact",
]
