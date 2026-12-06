"""OFF-01 Aider Polyglot official-result ingestion.

This adapter imports benchmark-maintainer-published facts from the pinned
``Aider-AI/aider`` GitHub repository.  It never executes the source ``command``
field, creates a model record, derives capability semantics, or publishes a
snapshot.  Unknown Aider model labels remain PendingEvidence until an explicit
``aider-polyglot`` alias is supplied by an existing canonical model registry.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import re
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.parse import quote, urlencode, urlsplit

try:
    import yaml
    from yaml.events import AliasEvent
    from yaml.nodes import MappingNode, ScalarNode
except ModuleNotFoundError as exc:  # pragma: no cover - packaging failure
    raise RuntimeError("OFF-01 requires PyYAML>=6.0,<7 for safe YAML parsing") from exc

from src.contract_validation import (
    stable_json as _stable_json,
    LocalSchemaValidator,
    canonicalize_pending_evidence,
    lint_execution_observation,
    lint_prohibited_fields,
    strict_json_dumps,
    strict_json_loads,
)
from src.ingest.openrouter import IdentityIndex, IngestionArtifact


SCHEMA_VERSION = "1.2.0"
ADAPTER_VERSION = "off01-aider-polyglot-adapter-1.0.0"
SOURCE_ID = "aider-polyglot"
SOURCE_CLASS = "BENCHMARK_MAINTAINER_PUBLISHED"
BENCHMARK_ID = "aider-polyglot"
METRIC_ID = "aider.polyglot.pass_rate_2"
SOURCE_METRIC_LABEL = "pass_rate_2"
UPSTREAM_REPOSITORY = "Aider-AI/aider"
UPSTREAM_BRANCH = "main"
UPSTREAM_PATH = "aider/website/_data/polyglot_leaderboard.yml"
UPSTREAM_API_BASE = "https://api.github.com"
UPSTREAM_RAW_BASE = "https://raw.githubusercontent.com"
UPSTREAM_COMMIT_ENDPOINT = f"{UPSTREAM_API_BASE}/repos/{UPSTREAM_REPOSITORY}/commits/{UPSTREAM_BRANCH}"
RIGHTS_REF = "aider-apache-2.0-source-reuse-reviewed"
UNKNOWN = "unknown"

_SHA256_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
_BLOB_RE = re.compile(r"^[0-9a-f]{40}$")
_ALLOWED_GITHUB_HOSTS = frozenset({"github.com", "api.github.com", "raw.githubusercontent.com"})

# These keys are the complete union observed in the exact pinned upstream
# fixture.  A new upstream key is a source-contract failure until reviewed.
ALLOWED_ROW_KEYS = frozenset(
    {
        "command",
        "commit_hash",
        "completion_tokens",
        "date",
        "dirname",
        "edit_format",
        "editor_edit_format",
        "editor_model",
        "error_outputs",
        "exhausted_context_windows",
        "indentation_errors",
        "lazy_comments",
        "model",
        "num_malformed_responses",
        "num_with_malformed_responses",
        "pass_num_1",
        "pass_num_2",
        "pass_rate_1",
        "pass_rate_2",
        "percent_cases_well_formed",
        "prompt_tokens",
        "reasoning_effort",
        "seconds_per_case",
        "syntax_errors",
        "test_cases",
        "test_timeouts",
        "thinking_tokens",
        "total_cost",
        "total_tests",
        "user_asks",
        "versions",
    }
)
REQUIRED_ROW_KEYS = frozenset(
    {
        "dirname",
        "test_cases",
        "model",
        "edit_format",
        "commit_hash",
        "pass_rate_2",
        "pass_num_2",
        "percent_cases_well_formed",
        "total_tests",
        "command",
        "date",
        "versions",
    }
)
_STRING_KEYS = frozenset(
    {
        "dirname",
        "model",
        "edit_format",
        "commit_hash",
        "command",
        "date",
        "versions",
        "editor_model",
        "editor_edit_format",
        "reasoning_effort",
    }
)
_NULLABLE_STRING_KEYS = frozenset({"commit_hash", "editor_model", "editor_edit_format", "reasoning_effort"})
_INTEGER_KEYS = frozenset(
    {
        "test_cases",
        "pass_num_1",
        "pass_num_2",
        "error_outputs",
        "num_malformed_responses",
        "num_with_malformed_responses",
        "user_asks",
        "lazy_comments",
        "syntax_errors",
        "indentation_errors",
        "exhausted_context_windows",
        "test_timeouts",
        "total_tests",
        "prompt_tokens",
        "completion_tokens",
        "thinking_tokens",
    }
)
_NUMBER_KEYS = frozenset({"pass_rate_1", "pass_rate_2", "percent_cases_well_formed", "seconds_per_case", "total_cost"})
_RF1_REQUIRED_METADATA_KEYS = (
    "row_id",
    "model",
    "date",
    "test_cases",
    "pass_num_2",
    "pass_rate_2",
    "percent_cases_well_formed",
    "edit_format",
    "versions",
    "command",
    "commit_hash",
)


class Off01Error(Exception):
    """Base class for a bounded OFF-01 failure."""

    code = "OFF01_FAILED"


class SourceSchemaError(Off01Error):
    """Pinned Aider source is malformed or outside the reviewed contract."""

    code = "OFF01_SOURCE_SCHEMA_FAILED"


class GitHubAcquisitionError(Off01Error):
    """The bounded GitHub-only replay could not be acquired."""

    code = "OFF01_GITHUB_ACQUISITION_FAILED"


class ContractValidationError(Off01Error):
    """Normalized output is not representable under schema 1.2.0."""

    code = "OFF01_CONTRACT_VALIDATION_FAILED"


class PublicationDisabledError(Off01Error):
    """OFF-01 has no production publication path."""

    code = "OFF01_PUBLICATION_DISABLED"


@dataclass(frozen=True)
class PinnedSource:
    """The exact source bytes and immutable upstream facts used by normalization."""

    rows: tuple[dict[str, Any], ...]
    raw_bytes: bytes
    upstream_commit: str
    upstream_blob_sha: str | None
    source_sha256: str
    endpoint: str
    fetched_at: str
    fixture_subset: bool
    fixture_sha256: str | None = None


@dataclass(frozen=True)
class ReplayReceipt:
    """The output of the read-only GitHub replay acquisition."""

    upstream_commit: str
    upstream_blob_sha: str | None
    raw_bytes: bytes
    source_sha256: str
    endpoint: str


class StrictSafeLoader(yaml.SafeLoader):
    """SafeLoader with timestamps and aliases disabled for this source contract."""


# PyYAML's safe loader resolves an unquoted ``date: 2025-02-25`` to a datetime
# object.  The source contract intentionally preserves it as the source string.
StrictSafeLoader.yaml_implicit_resolvers = copy.deepcopy(yaml.SafeLoader.yaml_implicit_resolvers)
for _resolver_key, _resolvers in list(StrictSafeLoader.yaml_implicit_resolvers.items()):
    StrictSafeLoader.yaml_implicit_resolvers[_resolver_key] = [
        item for item in _resolvers if item[0] != "tag:yaml.org,2002:timestamp"
    ]


def _unsupported_yaml_tag(loader: StrictSafeLoader, node: Any) -> Any:
    del loader, node
    raise SourceSchemaError("YAML tags are not permitted")


def _construct_unique_mapping(loader: StrictSafeLoader, node: MappingNode, deep: bool = False) -> dict[str, Any]:
    seen: set[str] = set()
    for key_node, _ in node.value:
        if not isinstance(key_node, ScalarNode):
            raise SourceSchemaError("YAML mapping keys must be scalar strings")
        key = loader.construct_scalar(key_node)
        if key in seen:
            raise SourceSchemaError(f"duplicate YAML mapping key: {key}")
        seen.add(key)
    return yaml.SafeLoader.construct_mapping(loader, node, deep=deep)


StrictSafeLoader.add_constructor(None, _unsupported_yaml_tag)
StrictSafeLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_unique_mapping)


def _record_id(prefix: str, value: Mapping[str, Any]) -> str:
    digest = hashlib.sha256(_stable_json(value).encode("utf-8")).hexdigest()[:24]
    return f"{prefix}-{digest}"


def _digest(raw: bytes) -> str:
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def _now_utc() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _ensure_datetime(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise SourceSchemaError(f"{label} must be a non-empty ISO-8601 date-time")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise SourceSchemaError(f"{label} must be an ISO-8601 date-time") from exc
    if parsed.tzinfo is None:
        raise SourceSchemaError(f"{label} must include a timezone")
    return value


def _nonempty_string(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise SourceSchemaError(f"{label} must be a non-empty string")
    return value


def _integer(value: Any, label: str, *, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise SourceSchemaError(f"{label} must be an integer")
    if value < minimum:
        raise SourceSchemaError(f"{label} must be >= {minimum}")
    return value


def _number(value: Any, label: str, *, minimum: float | None = None, maximum: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SourceSchemaError(f"{label} must be a number")
    result = float(value)
    if not math.isfinite(result):
        raise SourceSchemaError(f"{label} must be finite")
    if minimum is not None and result < minimum:
        raise SourceSchemaError(f"{label} must be >= {minimum}")
    if maximum is not None and result > maximum:
        raise SourceSchemaError(f"{label} must be <= {maximum}")
    return result


def _parse_yaml(raw_bytes: bytes, label: str) -> list[dict[str, Any]]:
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SourceSchemaError(f"{label} is not UTF-8") from exc
    try:
        for event in yaml.parse(text, Loader=StrictSafeLoader):
            if isinstance(event, AliasEvent):
                raise SourceSchemaError(f"{label} uses YAML aliases; aliases are not permitted")
        value = yaml.load(text, Loader=StrictSafeLoader)
    except SourceSchemaError:
        raise
    except yaml.YAMLError as exc:
        raise SourceSchemaError(f"{label} is malformed YAML: {exc}") from exc
    if not isinstance(value, list):
        raise SourceSchemaError(f"{label} top level must be a list")
    if not value:
        raise SourceSchemaError(f"{label} must contain at least one row")
    rows: list[dict[str, Any]] = []
    for index, raw_row in enumerate(value):
        if not isinstance(raw_row, dict):
            raise SourceSchemaError(f"{label}[{index}] must be an object")
        rows.append(_validate_row(raw_row, index, label))
    return rows


def _validate_row(raw_row: Mapping[str, Any], index: int, label: str) -> dict[str, Any]:
    unknown = sorted(set(raw_row) - ALLOWED_ROW_KEYS)
    if unknown:
        raise SourceSchemaError(f"{label}[{index}] has unsupported fields: {', '.join(unknown)}")
    missing = sorted(REQUIRED_ROW_KEYS - set(raw_row))
    if missing:
        raise SourceSchemaError(f"{label}[{index}] is missing required fields: {', '.join(missing)}")
    row = dict(raw_row)
    prefix = f"{label}[{index}]"
    for key in _STRING_KEYS:
        if key in row:
            if row[key] is None and key in _NULLABLE_STRING_KEYS:
                continue
            if key == "commit_hash" and isinstance(row[key], int) and not isinstance(row[key], bool) and row[key] >= 0:
                continue
            _nonempty_string(row[key], f"{prefix}.{key}")
    for key in _INTEGER_KEYS:
        if key in row:
            _integer(row[key], f"{prefix}.{key}")
    for key in _NUMBER_KEYS:
        if key in row:
            minimum = 0.0
            maximum = 100.0 if key in {"pass_rate_1", "pass_rate_2", "percent_cases_well_formed"} else None
            _number(row[key], f"{prefix}.{key}", minimum=minimum, maximum=maximum)
    try:
        date.fromisoformat(row["date"])
    except (TypeError, ValueError) as exc:
        raise SourceSchemaError(f"{prefix}.date must be an ISO-8601 date") from exc
    if row["test_cases"] < 1:
        raise SourceSchemaError(f"{prefix}.test_cases must be >= 1")
    if row["total_tests"] < 1:
        raise SourceSchemaError(f"{prefix}.total_tests must be >= 1")
    if row["pass_num_2"] > row["test_cases"]:
        raise SourceSchemaError(f"{prefix}.pass_num_2 must not exceed test_cases")
    return row


def _validate_commit(value: Any, label: str) -> str:
    if not isinstance(value, str) or _COMMIT_RE.fullmatch(value) is None:
        raise GitHubAcquisitionError(f"{label} must be a 40-character lowercase commit SHA")
    return value


def _validate_digest(value: Any, label: str) -> str:
    if not isinstance(value, str) or _SHA256_RE.fullmatch(value) is None:
        raise SourceSchemaError(f"{label} must use sha256:<64 lowercase hex>")
    return value


def _validate_url(url: str, *, expected_host: str | None = None) -> None:
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname not in _ALLOWED_GITHUB_HOSTS:
        raise GitHubAcquisitionError(f"URL is outside the GitHub-only boundary: {url}")
    if expected_host is not None and parsed.hostname != expected_host:
        raise GitHubAcquisitionError(f"URL host is not {expected_host}: {url}")


def validate_github_url(url: str) -> bool:
    """Public test hook for the production GitHub-only URL boundary."""

    _validate_url(url)
    return True


def _raw_source_url(commit: str) -> str:
    _validate_commit(commit, "upstream commit")
    return f"{UPSTREAM_RAW_BASE}/{UPSTREAM_REPOSITORY}/{commit}/{UPSTREAM_PATH}"


class GitHubTransport:
    """Small read-only transport limited to the three authorized GitHub hosts."""

    def __init__(
        self,
        *,
        opener: Callable[..., Any] | None = None,
        timeout_seconds: float = 30.0,
    ) -> None:
        self._opener = opener or urllib.request.urlopen
        self.timeout_seconds = timeout_seconds

    def get(self, url: str, *, accept: str) -> bytes:
        _validate_url(url)
        request = urllib.request.Request(
            url,
            headers={"Accept": accept, "User-Agent": "agent-model-intelligence-off01/1.0"},
            method="GET",
        )
        try:
            with self._opener(request, timeout=self.timeout_seconds) as response:
                status = getattr(response, "status", 200)
                final_url = response.geturl() if hasattr(response, "geturl") else url
                body = response.read()
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError) as exc:
            raise GitHubAcquisitionError(f"GitHub read failed for {url}: {exc}") from exc
        _validate_url(final_url)
        if status < 200 or status >= 300:
            raise GitHubAcquisitionError(f"GitHub returned HTTP {status} for {url}")
        if not isinstance(body, bytes):
            raise GitHubAcquisitionError(f"GitHub response for {url} was not bytes")
        return body

    def resolve_main(self) -> str:
        body = self.get(UPSTREAM_COMMIT_ENDPOINT, accept="application/vnd.github+json")
        try:
            payload = strict_json_loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            raise GitHubAcquisitionError("GitHub commit response was not valid UTF-8 JSON") from exc
        if not isinstance(payload, dict):
            raise GitHubAcquisitionError("GitHub commit response must be an object")
        return _validate_commit(payload.get("sha"), "GitHub main resolution")

    def fetch_pinned_file(self, commit: str) -> tuple[bytes, str | None]:
        commit = _validate_commit(commit, "upstream commit")
        encoded_path = quote(UPSTREAM_PATH, safe="/")
        metadata_url = (
            f"{UPSTREAM_API_BASE}/repos/{UPSTREAM_REPOSITORY}/contents/{encoded_path}?"
            + urlencode({"ref": commit})
        )
        metadata_body = self.get(metadata_url, accept="application/vnd.github+json")
        try:
            metadata = strict_json_loads(metadata_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            raise GitHubAcquisitionError("GitHub file metadata was not valid UTF-8 JSON") from exc
        if not isinstance(metadata, dict) or metadata.get("type") != "file" or metadata.get("path") != UPSTREAM_PATH:
            raise GitHubAcquisitionError("GitHub file metadata did not identify the exact expected file")
        blob_sha = metadata.get("sha")
        if blob_sha is not None and (not isinstance(blob_sha, str) or _BLOB_RE.fullmatch(blob_sha) is None):
            raise GitHubAcquisitionError("GitHub file metadata contained an invalid blob SHA")
        raw_url = _raw_source_url(commit)
        return self.get(raw_url, accept="text/plain"), blob_sha


def acquire_replay(*, transport: GitHubTransport | Any | None = None, fetched_at: str | None = None) -> PinnedSource:
    """Resolve ``main`` first, then fetch only the exact commit/path bytes."""

    transport = transport or GitHubTransport()
    commit = _validate_commit(transport.resolve_main(), "GitHub main resolution")
    raw_bytes, blob_sha = transport.fetch_pinned_file(commit)
    source_sha256 = _digest(raw_bytes)
    rows = _parse_yaml(raw_bytes, UPSTREAM_PATH)
    return PinnedSource(
        rows=tuple(rows),
        raw_bytes=raw_bytes,
        upstream_commit=commit,
        upstream_blob_sha=blob_sha,
        source_sha256=source_sha256,
        endpoint=_raw_source_url(commit),
        fetched_at=_ensure_datetime(fetched_at or _now_utc(), "fetched_at"),
        fixture_subset=False,
    )


_FIXTURE_MANIFEST_KEYS = frozenset(
    {
        "source_id",
        "upstream_repository",
        "upstream_default_branch",
        "upstream_commit",
        "upstream_path",
        "upstream_blob_sha",
        "source_sha256",
        "fixture_file",
        "fixture_sha256",
        "fixture_subset",
        "fixture_row_count",
    }
)


def load_fixture(fixture_dir: Path, *, fetched_at: str | None = None) -> PinnedSource:
    """Load and verify the committed bounded fixture without network access."""

    manifest_path = fixture_dir / "fixture_manifest.json"
    try:
        manifest = strict_json_loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise SourceSchemaError(f"cannot read fixture manifest: {manifest_path}") from exc
    if not isinstance(manifest, dict):
        raise SourceSchemaError("fixture manifest must be an object")
    unknown = sorted(set(manifest) - _FIXTURE_MANIFEST_KEYS)
    if unknown:
        raise SourceSchemaError(f"fixture manifest has unsupported fields: {', '.join(unknown)}")
    required = _FIXTURE_MANIFEST_KEYS - {"fixture_file"}
    missing = sorted(required - set(manifest))
    if missing:
        raise SourceSchemaError(f"fixture manifest is missing fields: {', '.join(missing)}")
    if manifest["source_id"] != SOURCE_ID or manifest["upstream_repository"] != UPSTREAM_REPOSITORY:
        raise SourceSchemaError("fixture manifest source identity does not match OFF-01")
    if manifest["upstream_default_branch"] != UPSTREAM_BRANCH or manifest["upstream_path"] != UPSTREAM_PATH:
        raise SourceSchemaError("fixture manifest upstream path/branch does not match OFF-01")
    commit = _validate_commit(manifest["upstream_commit"], "fixture upstream_commit")
    blob_sha = manifest.get("upstream_blob_sha")
    if not isinstance(blob_sha, str) or _BLOB_RE.fullmatch(blob_sha) is None:
        raise SourceSchemaError("fixture upstream_blob_sha must be a 40-character lowercase SHA")
    source_sha256 = _validate_digest(manifest["source_sha256"], "fixture source_sha256")
    fixture_file = manifest.get("fixture_file", "polyglot_leaderboard.yml")
    if not isinstance(fixture_file, str) or Path(fixture_file).name != fixture_file or not fixture_file.endswith(".yml"):
        raise SourceSchemaError("fixture_file must be a local YAML filename")
    if manifest["fixture_subset"] is not True:
        raise SourceSchemaError("fixture_subset must be true for the bounded OFF-01 fixture")
    fixture_row_count = manifest["fixture_row_count"]
    if isinstance(fixture_row_count, bool) or not isinstance(fixture_row_count, int) or fixture_row_count < 1:
        raise SourceSchemaError("fixture_row_count must be a positive integer")
    raw_path = fixture_dir / fixture_file
    try:
        raw_bytes = raw_path.read_bytes()
    except OSError as exc:
        raise SourceSchemaError(f"cannot read fixture source: {raw_path}") from exc
    fixture_sha256 = _validate_digest(manifest["fixture_sha256"], "fixture fixture_sha256")
    if _digest(raw_bytes) != fixture_sha256:
        raise SourceSchemaError("fixture source SHA256 does not match fixture manifest")
    rows = _parse_yaml(raw_bytes, str(raw_path))
    if len(rows) != fixture_row_count:
        raise SourceSchemaError("fixture row count does not match fixture manifest")
    return PinnedSource(
        rows=tuple(rows),
        raw_bytes=raw_bytes,
        upstream_commit=commit,
        upstream_blob_sha=blob_sha,
        source_sha256=source_sha256,
        endpoint=_raw_source_url(commit),
        fetched_at=_ensure_datetime(fetched_at or _now_utc(), "fetched_at"),
        fixture_subset=True,
        fixture_sha256=fixture_sha256,
    )


def _contract_fingerprint() -> str:
    material = {
        "adapter": ADAPTER_VERSION,
        "allowed_row_keys": sorted(ALLOWED_ROW_KEYS),
        "required_row_keys": sorted(REQUIRED_ROW_KEYS),
        "nullable_string_keys": sorted(_NULLABLE_STRING_KEYS),
        "commit_hash_types": ["string", "integer", "null"],
        "yaml_loader": "StrictSafeLoader-no-tags-no-aliases-no-timestamps",
    }
    return _digest(_stable_json(material).encode("utf-8"))


def _row_attribution(row: Mapping[str, Any]) -> str:
    return (
        f"Aider-AI/aider official {UPSTREAM_PATH}; published benchmark result; "
        f"row dirname={row['dirname']}; model={row['model']}; date={row['date']}; "
        f"source-native metric={SOURCE_METRIC_LABEL}."
    )


def _row_metadata(row: Mapping[str, Any]) -> dict[str, Any]:
    # These are source facts, not canonical model or capability semantics.  The
    # command is retained as data only and is never passed to a subprocess.
    return {
        "row_id": row["dirname"],
        "model": row["model"],
        "date": row["date"],
        "test_cases": row["test_cases"],
        "pass_num_2": row["pass_num_2"],
        "pass_rate_2": row["pass_rate_2"],
        "percent_cases_well_formed": row["percent_cases_well_formed"],
        "edit_format": row["edit_format"],
        "versions": row["versions"],
        "command": row["command"],
        "commit_hash": row["commit_hash"],
    }


def _validate_retained_source_rows(source_metadata: Any) -> list[str]:
    """Validate the reviewed RF-1 source-native row projection."""

    findings: list[str] = []
    if not isinstance(source_metadata, Mapping):
        return ["SourceMetadata: SOURCE_METADATA_INVALID: expected object"]

    metadata = source_metadata.get(SOURCE_ID)
    if not isinstance(metadata, Mapping):
        return [f"SourceMetadata[{SOURCE_ID}]: SOURCE_METADATA_MISSING"]

    source_row_count = metadata.get("source_row_count")
    count_valid = isinstance(source_row_count, int) and not isinstance(source_row_count, bool) and source_row_count >= 0
    if not count_valid:
        findings.append(f"SourceMetadata[{SOURCE_ID}]: SOURCE_ROW_COUNT_INVALID")

    source_rows = metadata.get("source_rows")
    if source_rows is None:
        findings.append(f"SourceMetadata[{SOURCE_ID}]: SOURCE_ROWS_MISSING")
        return sorted(set(findings))
    if not isinstance(source_rows, list):
        findings.append(f"SourceMetadata[{SOURCE_ID}]: SOURCE_ROWS_NOT_LIST")
        return sorted(set(findings))
    if count_valid and len(source_rows) != source_row_count:
        findings.append(
            f"SourceMetadata[{SOURCE_ID}]: SOURCE_ROW_COUNT_MISMATCH: expected {source_row_count}, actual {len(source_rows)}"
        )

    for index, row in enumerate(source_rows):
        row_prefix = f"SourceMetadata[{SOURCE_ID}].source_rows[{index}]"
        if not isinstance(row, Mapping):
            findings.append(f"{row_prefix}: SOURCE_ROW_NOT_OBJECT")
            continue
        for key in _RF1_REQUIRED_METADATA_KEYS:
            if key not in row:
                findings.append(f"{row_prefix}: RF1_REQUIRED_FIELD_MISSING: {key}")

        if "test_cases" in row:
            test_cases = row["test_cases"]
            if isinstance(test_cases, bool) or not isinstance(test_cases, int) or test_cases < 1:
                findings.append(f"{row_prefix}: RF1_FIELD_INVALID: test_cases")
        else:
            test_cases = None
        if "pass_num_2" in row:
            pass_num_2 = row["pass_num_2"]
            if (
                isinstance(pass_num_2, bool)
                or not isinstance(pass_num_2, int)
                or pass_num_2 < 0
                or not isinstance(test_cases, int)
                or isinstance(test_cases, bool)
                or pass_num_2 > test_cases
            ):
                findings.append(f"{row_prefix}: RF1_FIELD_INVALID: pass_num_2")

        for key in ("row_id", "model", "edit_format", "versions", "command"):
            if key in row and (not isinstance(row[key], str) or not row[key]):
                findings.append(f"{row_prefix}: RF1_FIELD_INVALID: {key}")
        if "date" in row:
            value = row["date"]
            try:
                date.fromisoformat(value)
                date_valid = isinstance(value, str) and bool(value)
            except (TypeError, ValueError):
                date_valid = False
            if not date_valid:
                findings.append(f"{row_prefix}: RF1_FIELD_INVALID: date")

        for key in ("pass_rate_2", "percent_cases_well_formed"):
            if key not in row:
                continue
            value = row[key]
            try:
                number_valid = (
                    isinstance(value, (int, float))
                    and not isinstance(value, bool)
                    and 0 <= value <= 100
                    and math.isfinite(value)
                )
            except (OverflowError, TypeError, ValueError):
                number_valid = False
            if not number_valid:
                findings.append(f"{row_prefix}: RF1_FIELD_INVALID: {key}")

        if "commit_hash" in row:
            value = row["commit_hash"]
            commit_valid = (
                value is None
                or (isinstance(value, str) and bool(value))
                or (isinstance(value, int) and not isinstance(value, bool) and value >= 0)
            )
            if not commit_valid:
                findings.append(f"{row_prefix}: RF1_FIELD_INVALID: commit_hash")

    return sorted(set(findings))


def normalize_rows(source: PinnedSource, identity_index: IdentityIndex) -> IngestionArtifact:
    """Normalize validated source rows into observations or PendingEvidence."""

    fetched_at = _ensure_datetime(source.fetched_at, "fetched_at")
    seen_row_ids: set[str] = set()
    seen_unresolved_models: set[str] = set()
    artifact = IngestionArtifact(
        source_status={SOURCE_ID: "ok"},
        source_metadata={
            SOURCE_ID: {
                "adapter_version": ADAPTER_VERSION,
                "source_class": SOURCE_CLASS,
                "benchmark_id": BENCHMARK_ID,
                "metric_id": METRIC_ID,
                "upstream_repository": UPSTREAM_REPOSITORY,
                "upstream_default_branch": UPSTREAM_BRANCH,
                "upstream_commit": source.upstream_commit,
                "upstream_path": UPSTREAM_PATH,
                "upstream_blob_sha": source.upstream_blob_sha,
                "source_sha256": source.source_sha256,
                "fixture_subset": source.fixture_subset,
                "fixture_sha256": source.fixture_sha256,
                "fetched_at": fetched_at,
                "source_row_count": len(source.rows),
                "source_schema_fingerprint": _contract_fingerprint(),
                "rights_ref": RIGHTS_REF,
                "publication": False,
                "source_rows": [],
            }
        },
    )
    if not _COMMIT_RE.fullmatch(source.upstream_commit):
        raise SourceSchemaError("source upstream_commit is not a full commit SHA")
    if not _SHA256_RE.fullmatch(source.source_sha256):
        raise SourceSchemaError("source source_sha256 is not a content digest")

    for index, row in enumerate(source.rows):
        row_id = row["dirname"]
        if row_id in seen_row_ids:
            raise SourceSchemaError(f"duplicate source row identity dirname: {row_id}")
        seen_row_ids.add(row_id)
        source_model = row["model"]
        binding = identity_index.resolve(SOURCE_ID, source_model)
        source_date = f"{row['date']}T00:00:00Z"
        benchmark = {
            "id": BENCHMARK_ID,
            "version": UNKNOWN,
            "policy_version": None,
            "source_label": "Aider Polyglot",
            "harness": None,
        }
        harness_ref = {
            "harness_id": None,
            "harness_version": None,
            "source_label": "Aider Polyglot",
        }
        invocation = {
            "reasoning_config": UNKNOWN,
            "harness": UNKNOWN,
            "harness_version": None,
            "effort_label": None,
            "provider_ref": None,
        }
        metric = {
            "kind": "source_defined",
            "value": float(row["pass_rate_2"]),
            "unit": "percent",
            "n": row["test_cases"],
            "stddev": None,
            "source_label": SOURCE_METRIC_LABEL,
        }
        aggregation = {
            "kind": "benchmark_aggregate",
            "window_size": None,
            "window_unit": None,
            "population_n": row["test_cases"],
        }
        temporal = {
            # The source exposes a date but no time.  The UTC midnight value is
            # a schema-compatible day marker, not an inferred run timestamp.
            "aggregate_as_of": None,
            "observed_at": source_date,
            "window_start": None,
            "window_end": None,
        }
        attribution = _row_attribution(row)
        identity_material = {
            "source_id": SOURCE_ID,
            "row_id": row_id,
            "source_model": source_model,
            "benchmark": benchmark,
            "metric": metric,
            "aggregation": aggregation,
            "temporal": temporal,
        }
        provenance_ref = _record_id("prov-aider", identity_material)
        provenance = {
            "schema_version": SCHEMA_VERSION,
            "provenance_ref": provenance_ref,
            "source_id": SOURCE_ID,
            "source_tier": 2,
            "endpoint": source.endpoint,
            "as_of": None,
            "fetched_at": fetched_at,
            "acquisition": "INGESTED",
            "source_identity_seen": source_model,
            "resolved_to": binding.model_key if binding is not None else None,
            "mapping_basis": binding.mapping_basis if binding is not None else "exact_id",
            "attribution": attribution,
            "rights_ref": RIGHTS_REF,
            "payload_sha256": source.source_sha256,
            "adapter_version": ADAPTER_VERSION,
            "source_schema_fingerprint": _contract_fingerprint(),
            "source_snapshot_id": source.upstream_commit,
        }
        artifact.provenance.append(provenance)
        artifact.source_metadata[SOURCE_ID]["source_rows"].append(_row_metadata(row))

        if binding is None:
            if source_model not in seen_unresolved_models:
                seen_unresolved_models.add(source_model)
                artifact.unresolved_identities.append(
                    {
                        "schema_version": SCHEMA_VERSION,
                        "seen_as": source_model,
                        "surface": "aider",
                        "appeared_in": SOURCE_ID,
                        "note": (
                            "No exact aider-polyglot alias was supplied by the canonical model registry; "
                            "the published result is retained as PendingEvidence and no ModelRecord is created."
                        ),
                    }
                )
            pending_identity = {
                "source_identity_label": source_model,
                "source_id": source_model,
                "benchmark": benchmark,
                "metric": metric,
                "aggregation": aggregation,
                "temporal": temporal,
                "provenance_ref": provenance_ref,
                "row_id": row_id,
            }
            artifact.pending_evidence.append(
                {
                    "schema_version": SCHEMA_VERSION,
                    "pending_id": _record_id("pending-aider", pending_identity),
                    "source_identity_label": source_model,
                    "source_id": source_model,
                    "task_ref": None,
                    "harness_ref": harness_ref,
                    "invocation_profile": invocation,
                    "benchmark": benchmark,
                    "metric": metric,
                    "aggregation": aggregation,
                    "temporal": temporal,
                    "as_of": None,
                    "fetched_at": fetched_at,
                    "attribution": attribution,
                    "provenance_ref": provenance_ref,
                }
            )
            continue

        confidence = binding.confidence if binding.confidence in {"HIGH", "MEDIUM", "LOW", "UNKNOWN"} else UNKNOWN.upper()
        observation = {
            "schema_version": SCHEMA_VERSION,
            "obs_id": "",
            "subject": {
                "model_key": binding.model_key,
                "release": binding.release["tag"] if binding.release else None,
                "surface_ref": None,
                "identity_confidence": confidence,
            },
            "harness_ref": harness_ref,
            "task_ref": None,
            "invocation_profile": invocation,
            "source": SOURCE_ID,
            "benchmark": benchmark,
            "metric": metric,
            "aggregation": aggregation,
            "temporal": temporal,
            "as_of": None,
            "fetched_at": fetched_at,
            "attribution": attribution,
            "provenance_ref": provenance_ref,
        }
        observation["obs_id"] = _record_id(
            "obs-aider",
            {key: value for key, value in observation.items() if key not in {"obs_id", "fetched_at"}},
        )
        artifact.observations.append(observation)

    artifact.source_metadata[SOURCE_ID].update(
        {
            "normalized_observation_count": len(artifact.observations),
            "pending_evidence_count": len(artifact.pending_evidence),
            "exact_model_resolution_count": len(artifact.observations),
            "exact_model_identity_count": len({item["subject"]["model_key"] for item in artifact.observations}),
        }
    )
    return artifact.sorted_copy()


def validate_aider_polyglot_artifact(
    artifact: IngestionArtifact,
    validator: LocalSchemaValidator | None = None,
) -> list[str]:
    """Validate canonical output and OFF-01-specific no-derivation invariants."""

    validator = validator or LocalSchemaValidator()
    value = artifact.sorted_copy()
    findings: list[str] = []
    findings.extend(_validate_retained_source_rows(value.source_metadata))
    if value.model_records:
        findings.append("ModelRecord: AUTOMATIC_MODEL_CREATION: OFF-01 must not create ModelRecord objects")
    pending_canonicalization = canonicalize_pending_evidence(value.pending_evidence)
    if pending_canonicalization.collisions:
        findings.extend(f"PendingEvidence: PENDING_EVIDENCE_ID_COLLISION: {item}" for item in pending_canonicalization.collisions)
    provenance_by_ref = {item.get("provenance_ref"): item for item in value.provenance}
    if len(provenance_by_ref) != len(value.provenance):
        findings.append("Provenance: PROVENANCE_DUPLICATE: duplicate provenance_ref")
    for object_type, objects, schema_name in (
        ("Observation", value.observations, "observation.schema.json"),
        ("PendingEvidence", value.pending_evidence, "pending_evidence.schema.json"),
        ("UnresolvedIdentity", value.unresolved_identities, "unresolved_identity.schema.json"),
        ("Provenance", value.provenance, "provenance.schema.json"),
    ):
        for index, item in enumerate(objects):
            for finding in validator.validate(item, schema_name):
                findings.append(f"{object_type}[{index}] {finding.format()}")
            for finding in lint_prohibited_fields(item):
                findings.append(f"{object_type}[{index}] {finding.format()}")
            if object_type in {"Observation", "PendingEvidence"}:
                for finding in lint_execution_observation(item, pending=object_type == "PendingEvidence"):
                    findings.append(f"{object_type}[{index}] {finding.format()}")
    unresolved_models = {item["seen_as"] for item in value.unresolved_identities}
    for index, provenance in enumerate(value.provenance):
        if provenance.get("source_id") != SOURCE_ID:
            findings.append(f"Provenance[{index}]: SOURCE_ID_MISMATCH")
        if not isinstance(provenance.get("endpoint"), str):
            findings.append(f"Provenance[{index}]: ENDPOINT_MISSING")
        else:
            try:
                _validate_url(provenance["endpoint"])
            except Off01Error as exc:
                findings.append(f"Provenance[{index}]: GITHUB_BOUNDARY: {exc}")
        if provenance.get("resolved_to") is None and provenance.get("source_identity_seen") not in unresolved_models:
            findings.append(f"Provenance[{index}]: UNRESOLVED_TRACE_MISSING")
        if not _SHA256_RE.fullmatch(str(provenance.get("payload_sha256", ""))):
            findings.append(f"Provenance[{index}]: SOURCE_SHA256_MISSING")
        if provenance.get("source_snapshot_id") is None or _COMMIT_RE.fullmatch(str(provenance.get("source_snapshot_id"))) is None:
            findings.append(f"Provenance[{index}]: UPSTREAM_COMMIT_MISSING")
    for object_type, objects, id_field in (("Observation", value.observations, "obs_id"), ("PendingEvidence", value.pending_evidence, "pending_id")):
        seen: dict[str, str] = {}
        for index, item in enumerate(objects):
            identity = item.get(id_field)
            if not isinstance(identity, str):
                continue
            encoded = _stable_json(item)
            if identity in seen:
                findings.append(f"{object_type}[{index}]: ID_COLLISION: {identity}")
            seen[identity] = encoded
            if item.get("provenance_ref") not in provenance_by_ref:
                findings.append(f"{object_type}[{index}]: PROVENANCE_MISSING")
            if item.get("benchmark", {}).get("id") != BENCHMARK_ID:
                findings.append(f"{object_type}[{index}]: BENCHMARK_ID_MISMATCH")
            if item.get("metric", {}).get("source_label") != SOURCE_METRIC_LABEL:
                findings.append(f"{object_type}[{index}]: SOURCE_METRIC_LABEL_MISMATCH")
    return sorted(set(findings))


def _artifact_payload(artifact: IngestionArtifact) -> dict[str, Any]:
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


def _summary(
    *,
    source: PinnedSource,
    artifact: IngestionArtifact,
    mode: str,
    ami_sha: str,
    fetched_at: str,
) -> dict[str, Any]:
    metadata = artifact.source_metadata[SOURCE_ID]
    return {
        "status": "PASS",
        "schema_version": SCHEMA_VERSION,
        "source_id": SOURCE_ID,
        "benchmark_id": BENCHMARK_ID,
        "metric_id": METRIC_ID,
        "mode": mode,
        "dry_run": True,
        "ami_sha": ami_sha,
        "upstream_repository": UPSTREAM_REPOSITORY,
        "upstream_default_branch": UPSTREAM_BRANCH,
        "resolved_upstream_sha": source.upstream_commit,
        "upstream_path": UPSTREAM_PATH,
        "upstream_blob_sha": source.upstream_blob_sha,
        "source_sha256": source.source_sha256,
        "fixture_sha256": source.fixture_sha256,
        "fixture_subset": source.fixture_subset,
        "source_row_count": len(source.rows),
        "normalized_observation_count": len(artifact.observations),
        "exact_model_resolution_count": metadata["exact_model_resolution_count"],
        "exact_model_identity_count": metadata["exact_model_identity_count"],
        "pending_evidence_count": len(artifact.pending_evidence),
        "source_contract_validation": "PASS",
        "schema_validation": "PASS",
        "rights_reference": RIGHTS_REF,
        "publication": False,
        "benchmark_semantics": 0,
        "mapping_rules": 0,
        "capability_evidence": 0,
        "routing_active": 0,
        "task_fit": "BLOCKED",
        "content_digest": artifact.content_digest(),
        "fetched_at": fetched_at,
    }


def _git_head(project_root: Path) -> str:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=project_root,
            check=True,
            capture_output=True,
            text=True,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        raise Off01Error("cannot resolve AMI HEAD") from exc
    return result.stdout.strip()


def _write_json(path: Path, value: Any) -> None:
    path.write_text(_stable_json(value) + "\n", encoding="utf-8")


def _run_receipt(summary: Mapping[str, Any]) -> str:
    lines = [
        "# OFF-01 Aider Polyglot Run Receipt",
        "",
        f"AMI SHA: {summary['ami_sha']}",
        f"mode: {summary['mode']}",
        f"dry_run: {str(summary['dry_run']).lower()}",
        f"upstream repository: {summary['upstream_repository']}",
        f"resolved upstream SHA: {summary['resolved_upstream_sha']}",
        f"upstream path: {summary['upstream_path']}",
        f"upstream blob SHA: {summary['upstream_blob_sha']}",
        f"source SHA256: {summary['source_sha256']}",
        f"source row count: {summary['source_row_count']}",
        f"normalized observation count: {summary['normalized_observation_count']}",
        f"exact-resolved model count: {summary['exact_model_resolution_count']}",
        f"PendingEvidence count: {summary['pending_evidence_count']}",
        f"source-contract validation: {summary['source_contract_validation']}",
        f"schema validation: {summary['schema_validation']}",
        f"rights reference: {summary['rights_reference']}",
        "publication: false",
        "BenchmarkSemantics: 0",
        "MappingRules: 0",
        "CapabilityEvidence: 0",
        "ROUTING_ACTIVE: 0",
        "Task-Fit: BLOCKED",
    ]
    return "\n".join(lines) + "\n"


def write_evidence(
    output_dir: Path,
    *,
    source: PinnedSource,
    artifact: IngestionArtifact,
    summary: Mapping[str, Any],
) -> None:
    """Write only bounded local evidence; no publisher or remote mutation exists."""

    output_dir.mkdir(parents=True, exist_ok=True)
    artifact_payload = _artifact_payload(artifact)
    normalized_output = {
        "schema_version": SCHEMA_VERSION,
        "content_digest": artifact.content_digest(),
        "acquisition": {"fetched_at": summary["fetched_at"]},
        "artifact": artifact_payload,
        "canonical": artifact.semantic_value(),
    }
    provenance_output = {
        "schema_version": SCHEMA_VERSION,
        "source_id": SOURCE_ID,
        "benchmark_id": BENCHMARK_ID,
        "metric_id": METRIC_ID,
        "source_class": SOURCE_CLASS,
        "upstream_repository": UPSTREAM_REPOSITORY,
        "upstream_default_branch": UPSTREAM_BRANCH,
        "upstream_commit": source.upstream_commit,
        "upstream_path": UPSTREAM_PATH,
        "upstream_blob_sha": source.upstream_blob_sha,
        "source_sha256": source.source_sha256,
        "fixture_subset": source.fixture_subset,
        "fixture_sha256": source.fixture_sha256,
        "rights_ref": RIGHTS_REF,
        "provenance": artifact.sorted_copy().provenance,
    }
    _write_json(output_dir / "OFF01_RESULT.json", dict(summary))
    _write_json(output_dir / "SOURCE_PROVENANCE.json", provenance_output)
    _write_json(output_dir / "NORMALIZED_OUTPUT.json", normalized_output)
    (output_dir / "RUN_RECEIPT.md").write_text(_run_receipt(summary), encoding="utf-8")
    evidence_names = ["OFF01_RESULT.json", "SOURCE_PROVENANCE.json", "NORMALIZED_OUTPUT.json", "RUN_RECEIPT.md"]
    checksum_lines = []
    for name in evidence_names:
        checksum_lines.append(f"{hashlib.sha256((output_dir / name).read_bytes()).hexdigest()}  {name}")
    (output_dir / "SHA256SUMS").write_text("\n".join(checksum_lines) + "\n", encoding="utf-8")


def _evidence_checksum_findings(output_dir: Path) -> list[str]:
    """Check every evidence file against the SHA256SUMS written with it."""

    try:
        lines = (output_dir / "SHA256SUMS").read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return ["EVIDENCE_CHECKSUMS: SHA256SUMS missing or unreadable"]
    expected = {"OFF01_RESULT.json", "SOURCE_PROVENANCE.json", "NORMALIZED_OUTPUT.json", "RUN_RECEIPT.md"}
    findings: list[str] = []
    listed: set[str] = set()
    for line in lines:
        digest, separator, name = line.partition("  ")
        if not separator or name not in expected or name in listed:
            findings.append(f"EVIDENCE_CHECKSUMS: unexpected line: {line!r}")
            continue
        listed.add(name)
        try:
            actual = hashlib.sha256((output_dir / name).read_bytes()).hexdigest()
        except OSError:
            findings.append(f"EVIDENCE_CHECKSUMS: {name} unreadable")
            continue
        if actual != digest:
            findings.append(f"EVIDENCE_CHECKSUMS: {name} does not match SHA256SUMS")
    for name in sorted(expected - listed):
        findings.append(f"EVIDENCE_CHECKSUMS: {name} not listed")
    return findings


def validate_evidence(output_dir: Path) -> list[str]:
    """Re-validate the generated evidence without acquiring or publishing anything."""

    findings: list[str] = []
    try:
        result = strict_json_loads((output_dir / "OFF01_RESULT.json").read_text(encoding="utf-8"))
        normalized = strict_json_loads((output_dir / "NORMALIZED_OUTPUT.json").read_text(encoding="utf-8"))
        provenance = strict_json_loads((output_dir / "SOURCE_PROVENANCE.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        return [f"EVIDENCE_READ: {exc}"]
    for label, envelope in (
        ("OFF01_RESULT", result),
        ("SOURCE_PROVENANCE", provenance),
        ("NORMALIZED_OUTPUT", normalized),
    ):
        if not isinstance(envelope, dict) or envelope.get("schema_version") != SCHEMA_VERSION:
            findings.append(f"{label}_SCHEMA_VERSION: expected {SCHEMA_VERSION}")
    if result.get("status") != "PASS":
        findings.append("RESULT_STATUS: expected PASS")
    if result.get("publication") is not False or result.get("dry_run") is not True:
        findings.append("PUBLICATION_GUARD: publication must be false and dry_run true")
    if normalized.get("content_digest") != result.get("content_digest"):
        findings.append("CONTENT_DIGEST: normalized output does not match result")
    if provenance.get("upstream_commit") != result.get("resolved_upstream_sha"):
        findings.append("PROVENANCE_COMMIT: evidence commit mismatch")
    artifact_value = normalized.get("artifact")
    if not isinstance(artifact_value, dict):
        findings.append("NORMALIZED_OUTPUT: artifact object missing")
        return findings
    artifact = IngestionArtifact(
        model_records=artifact_value.get("model_records", []),
        observations=artifact_value.get("observations", []),
        unresolved_identities=artifact_value.get("unresolved_identities", []),
        pending_evidence=artifact_value.get("pending_evidence", []),
        provenance=artifact_value.get("provenance", []),
        source_status=artifact_value.get("source_status", {}),
        source_metadata=artifact_value.get("source_metadata", {}),
    )
    findings.extend(validate_aider_polyglot_artifact(artifact))
    # The declared digests only bind the content if they are recomputed from it.
    recomputed_digest = artifact.content_digest()
    if normalized.get("content_digest") != recomputed_digest:
        findings.append("CONTENT_DIGEST_RECOMPUTED: normalized artifact does not match its declared digest")
    if result.get("content_digest") != recomputed_digest:
        findings.append("CONTENT_DIGEST_RECOMPUTED: normalized artifact does not match the result digest")
    if normalized.get("canonical") != artifact.semantic_value():
        findings.append("CANONICAL: canonical value does not match the normalized artifact")
    findings.extend(_evidence_checksum_findings(output_dir))
    if len(artifact.observations) != result.get("normalized_observation_count"):
        findings.append("COUNT: observation count mismatch")
    if len(artifact.pending_evidence) != result.get("pending_evidence_count"):
        findings.append("COUNT: PendingEvidence count mismatch")
    return sorted(set(findings))


def run_off01(
    *,
    mode: str = "fixture",
    fixture_dir: Path | None = None,
    output_dir: Path | None = None,
    model_registry: Path | None = None,
    fetched_at: str | None = None,
    ami_sha: str | None = None,
    dry_run: bool = True,
    transport: GitHubTransport | Any | None = None,
) -> dict[str, Any]:
    """Execute bounded fixture/replay normalization and local evidence output."""

    if not dry_run:
        raise PublicationDisabledError("OFF-01 has no production-write mode; dry_run must remain true")
    if mode not in {"fixture", "replay"}:
        raise Off01Error(f"unsupported OFF-01 mode: {mode}")
    project_root = Path(__file__).resolve().parents[2]
    if mode == "fixture":
        source = load_fixture(fixture_dir or project_root / "fixtures" / SOURCE_ID, fetched_at=fetched_at)
    else:
        source = acquire_replay(transport=transport, fetched_at=fetched_at)
    identity_index = IdentityIndex()
    if model_registry is not None:
        candidates: list[Path]
        if model_registry.is_file():
            candidates = [model_registry]
        elif model_registry.is_dir():
            candidates = sorted(model_registry.rglob("*.json"))
        else:
            raise Off01Error(f"model registry path does not exist: {model_registry}")
        identity_index = IdentityIndex.from_model_records(candidates)
    artifact = normalize_rows(source, identity_index)
    findings = validate_aider_polyglot_artifact(artifact)
    if findings:
        raise ContractValidationError(" | ".join(findings))
    acquisition_time = source.fetched_at
    summary = _summary(
        source=source,
        artifact=artifact,
        mode=mode,
        ami_sha=ami_sha or _git_head(project_root),
        fetched_at=acquisition_time,
    )
    if output_dir is not None:
        write_evidence(output_dir, source=source, artifact=artifact, summary=summary)
    return summary


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="OFF-01 bounded Aider Polyglot official-result ingestion")
    parser.add_argument("--mode", choices=("fixture", "replay"), default="fixture")
    parser.add_argument("--fixture-dir", type=Path, default=None)
    parser.add_argument("--model-registry", type=Path, default=None)
    parser.add_argument("--output-dir", type=Path, default=Path("off01-output"))
    parser.add_argument("--fetched-at", default=None)
    parser.add_argument("--ami-sha", default=None)
    parser.add_argument("--dry-run", action="store_true", default=True, help="Required safety mode; publication is never implemented")
    parser.add_argument("--validate-output", type=Path, default=None)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.validate_output is not None:
        findings = validate_evidence(args.validate_output)
        if findings:
            for finding in findings:
                print(finding, file=sys.stderr)
            return 1
        print("OFF-01 evidence validation: PASS")
        return 0
    try:
        summary = run_off01(
            mode=args.mode,
            fixture_dir=args.fixture_dir,
            output_dir=args.output_dir,
            model_registry=args.model_registry,
            fetched_at=args.fetched_at,
            ami_sha=args.ami_sha,
            dry_run=args.dry_run,
        )
    except Off01Error as exc:
        print(f"{exc.code}: {exc}", file=sys.stderr)
        return 2
    print(_stable_json(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
