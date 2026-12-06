"""OFF-02 Artificial Analysis bounded Data API adapter.

This module is intentionally a Layer-1 source adapter.  It retains the
Artificial Analysis model catalog and source-native evaluation, cost, pricing,
and performance facts.  It does not infer a canonical capability, ranking,
recommendation, route, or universal model score.

Live acquisition is opt-in through ``ARTIFICIAL_ANALYSIS_API_KEY``.  The key is
used only as an HTTP header and is never part of an exception, receipt, digest,
or serialized artifact.  Fixture mode is fully offline.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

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
from src.ingest.openrouter import IdentityBinding, IdentityIndex, IngestionArtifact


SCHEMA_VERSION = "1.2.0"
ADAPTER_VERSION = "off02-artificial-analysis-adapter-1.0.0"
SOURCE_CONTRACT_VERSION = "off02-artificial-analysis-contract-1.0.0"
SOURCE_ID = "artificial-analysis-language"
SOURCE_CLASS = "MODEL_DATA_API"
SOURCE_TIER = 2
API_KEY_ENV = "ARTIFICIAL_ANALYSIS_API_KEY"
API_BASE = "https://artificialanalysis.ai/api/v2"
MODELS_ENDPOINT = f"{API_BASE}/language/models/free"
RIGHTS_REF = "artificial-analysis-data-api-terms-current"
UNKNOWN = "unknown"

MAX_RESPONSE_BYTES = 8 * 1024 * 1024
MAX_TOTAL_MODELS = 2_000
MAX_PAGES = 32
MAX_RETRIES = 2
MAX_RETRY_AFTER_SECONDS = 30
MAX_SOURCE_METADATA_BYTES = 4 * 1024 * 1024
DEFAULT_TIMEOUT_SECONDS = 20

_SHA256_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# These sets are the reviewed current API shape.  A newly added source field
# is a drift signal until the contract is reviewed; it is never silently
# discarded.
_ROOT_KEYS = frozenset({"tier", "intelligence_index_version", "pagination", "data"})
_PAGINATION_KEYS = frozenset({"page", "page_size", "total_pages", "has_more"})
_MODEL_REQUIRED_KEYS = frozenset({
    "id",
    "name",
    "slug",
    "release_date",
    "model_creator",
    "evaluations",
    "artificial_analysis_intelligence_index_cost",
    "pricing",
    "performance",
})
_MODEL_KEYS = _MODEL_REQUIRED_KEYS
_CREATOR_KEYS = frozenset({"id", "name"})
_EVALUATION_KEYS = frozenset({
    "artificial_analysis_intelligence_index",
    "artificial_analysis_coding_index",
    "artificial_analysis_agentic_index",
})
_COST_KEYS = frozenset({"total_cost", "cost_per_task"})
_COST_PER_TASK_KEYS = frozenset({"total_cost"})
_PRICING_KEYS = frozenset({
    "price_1m_input_tokens",
    "price_1m_output_tokens",
    "price_1m_cache_hit_tokens",
    "price_1m_cache_write_tokens",
})
_PERFORMANCE_KEYS = frozenset({
    "median_output_tokens_per_second",
    "median_time_to_first_token_seconds",
    "median_time_to_first_answer_token_seconds",
    "median_end_to_end_response_time_seconds",
})


class ArtificialAnalysisError(Exception):
    """Base error for a bounded OFF-02 run."""

    code = "AA_ERROR"


class SourceSchemaError(ArtificialAnalysisError):
    """The API or fixture shape is outside the reviewed contract."""

    code = "AA_SOURCE_SCHEMA_DRIFT"


class FetchError(ArtificialAnalysisError):
    """A bounded HTTPS request failed."""

    code = "AA_FETCH_FAILED"


class AuthError(FetchError):
    code = "AA_AUTH_FAILED"


class AccessForbiddenError(FetchError):
    code = "AA_ACCESS_FORBIDDEN"


class RateLimitError(FetchError):
    code = "AA_RATE_LIMITED"


@dataclass(frozen=True)
class AAAcquisition:
    """Validated response pages and bounded acquisition metadata."""

    pages: tuple[dict[str, Any], ...]
    raw_bodies: tuple[bytes, ...]
    endpoint: str
    tier: str
    fetched_at: str
    source_digest: str
    fixture_subset: bool = False
    fixture_sha256: str | None = None


def _digest(raw: bytes) -> str:
    return "sha256:" + hashlib.sha256(raw).hexdigest()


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
        raise SourceSchemaError(f"AA_SOURCE_SCHEMA_DRIFT: {label} has unsupported fields: {', '.join(unknown)}")
    missing = sorted(set(required) - set(value))
    if missing:
        raise SourceSchemaError(f"AA_SOURCE_SCHEMA_DRIFT: {label} is missing fields: {', '.join(missing)}")


def _mapping(value: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise SourceSchemaError(f"AA_SOURCE_SCHEMA_DRIFT: {label} must be an object")
    return value


def _string(value: Any, label: str, *, nullable: bool = False) -> str | None:
    if value is None and nullable:
        return None
    if not isinstance(value, str) or not value:
        raise SourceSchemaError(f"AA_SOURCE_SCHEMA_DRIFT: {label} must be a non-empty string")
    return value


def _number(value: Any, label: str, *, nullable: bool = False, minimum: float | None = None) -> int | float | None:
    if value is None and nullable:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SourceSchemaError(f"AA_SOURCE_SCHEMA_DRIFT: {label} must be a finite number")
    try:
        finite = math.isfinite(value)
        too_large = abs(value) > 1e308
    except (OverflowError, TypeError, ValueError):
        finite = False
        too_large = True
    if not finite or too_large:
        raise SourceSchemaError(f"AA_SOURCE_SCHEMA_DRIFT: {label} must be a finite number")
    if minimum is not None and value < minimum:
        raise SourceSchemaError(f"AA_SOURCE_SCHEMA_DRIFT: {label} is below the allowed minimum")
    return value


def _boolean(value: Any, label: str, *, nullable: bool = False) -> bool | None:
    if value is None and nullable:
        return None
    if not isinstance(value, bool):
        raise SourceSchemaError(f"AA_SOURCE_SCHEMA_DRIFT: {label} must be boolean")
    return value


def _date_value(value: Any, label: str, *, nullable: bool = False) -> str | None:
    result = _string(value, label, nullable=nullable)
    if result is None:
        return None
    if _DATE_RE.fullmatch(result) is None:
        raise SourceSchemaError(f"AA_SOURCE_SCHEMA_DRIFT: {label} must be YYYY-MM-DD")
    try:
        date.fromisoformat(result)
    except ValueError as exc:
        raise SourceSchemaError(f"AA_SOURCE_SCHEMA_DRIFT: {label} must be a real calendar date") from exc
    return result


def _validate_url(value: Any, label: str) -> str:
    result = _string(value, label)
    parsed = urllib.parse.urlparse(result)
    if parsed.scheme != "https" or parsed.hostname != "artificialanalysis.ai":
        raise SourceSchemaError(f"AA_SOURCE_SCHEMA_DRIFT: {label} must use the official HTTPS Artificial Analysis host")
    if parsed.path != "/api/v2/language/models/free":
        raise SourceSchemaError(f"AA_SOURCE_SCHEMA_DRIFT: {label} must use the reviewed free language-model endpoint")
    if parsed.username or parsed.password:
        raise SourceSchemaError(f"AA_SOURCE_SCHEMA_DRIFT: {label} must not contain credentials")
    return result


def _validate_numeric_map(value: Any, label: str, allowed: Iterable[str]) -> dict[str, int | float | None]:
    mapping = _mapping(value, label)
    _strict_keys(mapping, allowed, label, required=allowed)
    return {key: _number(item, f"{label}.{key}", nullable=True, minimum=0) for key, item in mapping.items()}


def _validate_model_creator(value: Any, label: str) -> dict[str, Any] | None:
    if value is None:
        return None
    mapping = _mapping(value, label)
    _strict_keys(mapping, _CREATOR_KEYS, label, required={"id", "name"})
    return {
        "id": _string(mapping["id"], f"{label}.id"),
        "name": _string(mapping["name"], f"{label}.name"),
    }


def _validate_cost(value: Any, label: str) -> dict[str, Any] | None:
    if value is None:
        return None
    mapping = _mapping(value, label)
    _strict_keys(mapping, _COST_KEYS, label, required=_COST_KEYS)
    total_cost = _number(mapping["total_cost"], f"{label}.total_cost", minimum=0)
    cost_per_task = mapping["cost_per_task"]
    if cost_per_task is None:
        normalized_cost_per_task = None
    else:
        nested = _mapping(cost_per_task, f"{label}.cost_per_task")
        _strict_keys(nested, _COST_PER_TASK_KEYS, f"{label}.cost_per_task", required=_COST_PER_TASK_KEYS)
        normalized_cost_per_task = {
            "total_cost": _number(nested["total_cost"], f"{label}.cost_per_task.total_cost", minimum=0),
        }
    return {"total_cost": total_cost, "cost_per_task": normalized_cost_per_task}


def _validate_model(value: Any, index: int) -> dict[str, Any]:
    label = f"data[{index}]"
    mapping = _mapping(value, label)
    _strict_keys(mapping, _MODEL_KEYS, label, required=_MODEL_REQUIRED_KEYS)
    result: dict[str, Any] = {
        "id": _string(mapping["id"], f"{label}.id"),
        "name": _string(mapping["name"], f"{label}.name"),
        "slug": _string(mapping["slug"], f"{label}.slug"),
        "release_date": _date_value(mapping["release_date"], f"{label}.release_date", nullable=True),
        "model_creator": _validate_model_creator(mapping["model_creator"], f"{label}.model_creator"),
        "evaluations": {},
        "artificial_analysis_intelligence_index_cost": _validate_cost(
            mapping["artificial_analysis_intelligence_index_cost"],
            f"{label}.artificial_analysis_intelligence_index_cost",
        ),
        "pricing": _validate_numeric_map(mapping["pricing"], f"{label}.pricing", _PRICING_KEYS),
        "performance": _validate_numeric_map(mapping["performance"], f"{label}.performance", _PERFORMANCE_KEYS),
    }
    evaluations = _mapping(mapping["evaluations"], f"{label}.evaluations")
    _strict_keys(evaluations, _EVALUATION_KEYS, f"{label}.evaluations", required=_EVALUATION_KEYS)
    result["evaluations"] = {
        key: _number(item, f"{label}.evaluations.{key}", nullable=True)
        for key, item in evaluations.items()
    }
    return result


def validate_page_envelope(value: Any, *, expected_page: int | None = None) -> dict[str, Any]:
    """Validate one exact API response page and return a normalized copy."""

    root = _mapping(value, "Artificial Analysis response")
    _strict_keys(root, _ROOT_KEYS, "Artificial Analysis response", required=_ROOT_KEYS)
    tier = _string(root["tier"], "response.tier")
    if tier not in {"free", "pro", "commercial"}:
        raise SourceSchemaError("AA_SOURCE_SCHEMA_DRIFT: response.tier is not a documented tier")
    index_version = _number(root["intelligence_index_version"], "response.intelligence_index_version", minimum=0)
    pagination = _mapping(root["pagination"], "response.pagination")
    _strict_keys(pagination, _PAGINATION_KEYS, "response.pagination", required=_PAGINATION_KEYS)
    page = _number(pagination["page"], "response.pagination.page", minimum=1)
    page_size = _number(pagination["page_size"], "response.pagination.page_size", minimum=1)
    total_pages = _number(pagination["total_pages"], "response.pagination.total_pages", minimum=1)
    if any(not isinstance(item, int) for item in (page, page_size, total_pages)):
        raise SourceSchemaError("AA_SOURCE_SCHEMA_DRIFT: pagination values must be integers")
    if page_size > MAX_TOTAL_MODELS or total_pages > MAX_PAGES:
        raise SourceSchemaError("AA_SOURCE_SCHEMA_DRIFT: pagination exceeds adapter bounds")
    if expected_page is not None and page != expected_page:
        raise SourceSchemaError("AA_SOURCE_SCHEMA_DRIFT: response page does not match requested page")
    has_more = _boolean(pagination["has_more"], "response.pagination.has_more")
    data = root["data"]
    if not isinstance(data, list):
        raise SourceSchemaError("AA_SOURCE_SCHEMA_DRIFT: response.data must be an array")
    if len(data) > page_size:
        raise SourceSchemaError("AA_SOURCE_SCHEMA_DRIFT: response.data exceeds page_size")
    return {
        "tier": tier,
        "intelligence_index_version": index_version,
        "pagination": {
            "page": page,
            "page_size": page_size,
            "total_pages": total_pages,
            "has_more": has_more,
        },
        "data": [_validate_model(item, index) for index, item in enumerate(data)],
    }


def _validate_pages(pages: Iterable[Mapping[str, Any]]) -> tuple[dict[str, Any], ...]:
    normalized: list[dict[str, Any]] = []
    expected_total: int | None = None
    expected_tier: str | None = None
    expected_index_version: int | float | None = None
    seen_ids: set[str] = set()
    total_models = 0
    for ordinal, page in enumerate(pages, start=1):
        current = validate_page_envelope(page, expected_page=ordinal)
        pagination = current["pagination"]
        if expected_total is None:
            expected_total = pagination["total_pages"]
            expected_tier = current["tier"]
            expected_index_version = current["intelligence_index_version"]
        if pagination["total_pages"] != expected_total:
            raise SourceSchemaError("AA_SOURCE_SCHEMA_DRIFT: pagination total_pages changed between pages")
        if current["tier"] != expected_tier or current["intelligence_index_version"] != expected_index_version:
            raise SourceSchemaError("AA_SOURCE_SCHEMA_DRIFT: response envelope metadata changed between pages")
        expected_has_more = ordinal < expected_total
        if pagination["has_more"] is not expected_has_more:
            raise SourceSchemaError("AA_SOURCE_SCHEMA_DRIFT: pagination has_more is inconsistent with total_pages")
        for model in current["data"]:
            if model["id"] in seen_ids:
                raise SourceSchemaError(f"AA_SOURCE_SCHEMA_DRIFT: duplicate model id: {model['id']}")
            seen_ids.add(model["id"])
        total_models += len(current["data"])
        if total_models > MAX_TOTAL_MODELS:
            raise SourceSchemaError("AA_SOURCE_SCHEMA_DRIFT: total model count exceeds adapter bounds")
        normalized.append(current)
    if not normalized:
        raise SourceSchemaError("AA_SOURCE_SCHEMA_DRIFT: response contains no pages")
    if len(normalized) != normalized[0]["pagination"]["total_pages"]:
        raise SourceSchemaError("AA_SOURCE_SCHEMA_DRIFT: response did not provide every page")
    return tuple(normalized)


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
    if not value:
        return None
    return str(value).split(";", 1)[0].strip().lower()


def _header(headers: Any, name: str) -> str | None:
    if headers is None:
        return None
    try:
        value = headers.get(name)
    except AttributeError:
        value = None
    return str(value).strip() if value is not None else None


def _bounded_body(response: Any) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while total <= MAX_RESPONSE_BYTES:
        chunk = response.read(min(64 * 1024, MAX_RESPONSE_BYTES + 1 - total))
        if not chunk:
            break
        if not isinstance(chunk, bytes):
            raise FetchError("AA response body was not bytes")
        chunks.append(chunk)
        total += len(chunk)
        if total > MAX_RESPONSE_BYTES:
            raise FetchError("AA response body exceeded the bounded size")
    return b"".join(chunks)


def _retry_after(headers: Any) -> int:
    value = _header(headers, "Retry-After")
    if value is None or not value.isdigit():
        raise RateLimitError("Retry-After was missing or invalid")
    delay = int(value)
    if delay > MAX_RETRY_AFTER_SECONDS:
        raise RateLimitError("Retry-After exceeded the bounded retry delay")
    return delay


class ArtificialAnalysisHTTPClient:
    """Small strict HTTPS client with bounded paging and retry behavior."""

    def __init__(
        self,
        *,
        api_key: str,
        endpoint: str = MODELS_ENDPOINT,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        max_pages: int = MAX_PAGES,
        max_retries: int = MAX_RETRIES,
        opener: Any | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if not isinstance(api_key, str) or not api_key.strip():
            raise AuthError("Artificial Analysis API key is not configured")
        self.api_key = api_key
        self.endpoint = _validate_url(endpoint, "endpoint")
        if timeout <= 0 or max_pages < 1 or max_pages > MAX_PAGES or max_retries < 0 or max_retries > MAX_RETRIES:
            raise ValueError("Artificial Analysis HTTP bounds are invalid")
        self.timeout = timeout
        self.max_pages = max_pages
        self.max_retries = max_retries
        self.opener = opener or urllib.request.urlopen
        self.sleep = sleep

    def _open(self, request: urllib.request.Request) -> Any:
        if hasattr(self.opener, "open"):
            return self.opener.open(request, timeout=self.timeout)
        if self.opener is urllib.request.urlopen:
            return self.opener(request, timeout=self.timeout, context=ssl.create_default_context())
        return self.opener(request, timeout=self.timeout)

    def _get_page(self, page: int) -> tuple[dict[str, Any], bytes]:
        parsed = urllib.parse.urlparse(self.endpoint)
        query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        query["page"] = [str(page)]
        url = urllib.parse.urlunparse(parsed._replace(query=urllib.parse.urlencode(query, doseq=True)))
        # No query parameter contains credentials; the key is sent only below.
        request = urllib.request.Request(
            url,
            headers={
                "Accept": "application/json",
                "User-Agent": "AMI-V0-off02/1.0",
                "x-api-key": self.api_key,
            },
            method="GET",
        )
        for attempt in range(self.max_retries + 1):
            try:
                response = self._open(request)
                try:
                    final_url = response.geturl() if hasattr(response, "geturl") else url
                    _validate_url(final_url.split("?", 1)[0], "response URL")
                    content_type = _content_type(getattr(response, "headers", None))
                    if content_type != "application/json":
                        raise FetchError("AA response content type was not application/json")
                    body = _bounded_body(response)
                    try:
                        payload = strict_json_loads(body.decode("utf-8"))
                    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
                        raise FetchError("AA response was not strict UTF-8 JSON") from exc
                    return payload, body
                finally:
                    close = getattr(response, "close", None)
                    if callable(close):
                        close()
            except urllib.error.HTTPError as exc:
                status = int(exc.code)
                if status == 401:
                    raise AuthError("Artificial Analysis rejected the API request with HTTP 401") from None
                if status == 403:
                    raise AccessForbiddenError("Artificial Analysis rejected the API request with HTTP 403") from None
                if status == 429:
                    if attempt >= self.max_retries:
                        raise RateLimitError("Artificial Analysis rate limit retries were exhausted") from None
                    delay = _retry_after(getattr(exc, "headers", None))
                    self.sleep(delay)
                    continue
                if status in {500, 502, 503, 504} and attempt < self.max_retries:
                    self.sleep(min(2 ** attempt, MAX_RETRY_AFTER_SECONDS))
                    continue
                raise FetchError(f"Artificial Analysis returned HTTP {status}") from None
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                if attempt < self.max_retries:
                    self.sleep(min(2 ** attempt, MAX_RETRY_AFTER_SECONDS))
                    continue
                raise FetchError(f"Artificial Analysis HTTPS request failed: {type(exc).__name__}") from None
        raise FetchError("Artificial Analysis request exceeded retry bounds")

    def fetch(self, *, fetched_at: str | None = None) -> AAAcquisition:
        timestamp = _ensure_datetime(fetched_at or _now_utc(), "fetched_at")
        pages: list[dict[str, Any]] = []
        raw_bodies: list[bytes] = []
        for page_number in range(1, self.max_pages + 1):
            payload, raw_body = self._get_page(page_number)
            pages.append(payload)
            raw_bodies.append(raw_body)
            checked = validate_page_envelope(payload, expected_page=page_number)
            total_pages = checked["pagination"]["total_pages"]
            if page_number >= total_pages:
                break
        normalized_pages = _validate_pages(pages)
        source_digest = _digest(b"\n".join(raw_bodies))
        return AAAcquisition(
            pages=normalized_pages,
            raw_bodies=tuple(raw_bodies),
            endpoint=self.endpoint,
            tier=normalized_pages[0]["tier"],
            fetched_at=timestamp,
            source_digest=source_digest,
        )


_FIXTURE_MANIFEST_KEYS = frozenset({
    "source_id",
    "endpoint",
    "source_contract_version",
    "adapter_version",
    "tier",
    "fixture_file",
    "fixture_sha256",
    "fixture_subset",
    "fixture_model_count",
    "fixture_page_count",
})


def load_fixture(fixture_dir: Path, *, fetched_at: str | None = None) -> AAAcquisition:
    """Load a strict, committed, bounded JSON fixture without network access."""

    manifest_path = fixture_dir / "fixture_manifest.json"
    try:
        manifest = strict_json_loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise SourceSchemaError(f"cannot read Artificial Analysis fixture manifest: {manifest_path}") from exc
    manifest = _mapping(manifest, "fixture manifest")
    _strict_keys(manifest, _FIXTURE_MANIFEST_KEYS, "fixture manifest", required=_FIXTURE_MANIFEST_KEYS)
    if manifest["source_id"] != SOURCE_ID or manifest["source_contract_version"] != SOURCE_CONTRACT_VERSION:
        raise SourceSchemaError("AA fixture manifest source identity does not match OFF-02")
    if manifest["adapter_version"] != ADAPTER_VERSION:
        raise SourceSchemaError("AA fixture manifest adapter version does not match OFF-02")
    endpoint = _validate_url(manifest["endpoint"], "fixture endpoint")
    tier = _string(manifest["tier"], "fixture tier")
    if tier not in {"free", "pro", "commercial"}:
        raise SourceSchemaError("AA fixture tier is not documented")
    fixture_file = _string(manifest["fixture_file"], "fixture_file")
    if Path(fixture_file).name != fixture_file or not fixture_file.endswith(".json"):
        raise SourceSchemaError("AA fixture_file must be a local JSON filename")
    if manifest["fixture_subset"] is not True:
        raise SourceSchemaError("AA fixture_subset must be true")
    model_count = manifest["fixture_model_count"]
    page_count = manifest["fixture_page_count"]
    if isinstance(model_count, bool) or not isinstance(model_count, int) or model_count < 1:
        raise SourceSchemaError("AA fixture_model_count must be a positive integer")
    if isinstance(page_count, bool) or not isinstance(page_count, int) or page_count < 1 or page_count > MAX_PAGES:
        raise SourceSchemaError("AA fixture_page_count must be a bounded positive integer")
    fixture_path = fixture_dir / fixture_file
    try:
        raw_body = fixture_path.read_bytes()
    except OSError as exc:
        raise SourceSchemaError(f"cannot read Artificial Analysis fixture source: {fixture_path}") from exc
    fixture_sha256 = _string(manifest["fixture_sha256"], "fixture_sha256")
    if not _SHA256_RE.fullmatch(fixture_sha256):
        raise SourceSchemaError("AA fixture_sha256 is invalid")
    if _digest(raw_body) != fixture_sha256:
        raise SourceSchemaError("AA fixture source SHA256 does not match fixture manifest")
    try:
        payload = strict_json_loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise SourceSchemaError("AA fixture source is not strict UTF-8 JSON") from exc
    pages = _validate_pages([payload])
    if len(pages) != page_count or sum(len(page["data"]) for page in pages) != model_count:
        raise SourceSchemaError("AA fixture counts do not match fixture manifest")
    if pages[0]["tier"] != tier:
        raise SourceSchemaError("AA fixture tier does not match fixture manifest")
    return AAAcquisition(
        pages=pages,
        raw_bodies=(raw_body,),
        endpoint=endpoint,
        tier=tier,
        fetched_at=_ensure_datetime(fetched_at or _now_utc(), "fetched_at"),
        source_digest=fixture_sha256,
        fixture_subset=True,
        fixture_sha256=fixture_sha256,
    )


def _contract_fingerprint() -> str:
    material = {
        "adapter": ADAPTER_VERSION,
        "contract": SOURCE_CONTRACT_VERSION,
        "root_keys": sorted(_ROOT_KEYS),
        "pagination_keys": sorted(_PAGINATION_KEYS),
        "model_required_keys": sorted(_MODEL_REQUIRED_KEYS),
        "evaluation_keys": sorted(_EVALUATION_KEYS),
        "cost_keys": sorted(_COST_KEYS),
        "pricing_keys": sorted(_PRICING_KEYS),
        "performance_keys": sorted(_PERFORMANCE_KEYS),
        "bounds": {
            "max_response_bytes": MAX_RESPONSE_BYTES,
            "max_total_models": MAX_TOTAL_MODELS,
            "max_pages": MAX_PAGES,
        },
    }
    return _digest(_stable_json(material).encode("utf-8"))


def _record_id(prefix: str, value: Mapping[str, Any]) -> str:
    return f"{prefix}-{hashlib.sha256(_stable_json(value).encode('utf-8')).hexdigest()[:24]}"


def _rights_state(tier: str) -> str:
    return {
        "free": "INTERNAL_ONLY_WITH_ATTRIBUTION",
        "pro": "RESTRICTED_EXTERNAL_USE",
        "commercial": "REDISTRIBUTION_CONTRACT_REQUIRED",
    }[tier]


def _source_rows(pages: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for page in pages:
        rows.extend(dict(model) for model in page["data"])
    return sorted(rows, key=lambda item: item["id"])


def _model_provenance(
    *,
    model: Mapping[str, Any],
    acquisition: AAAcquisition,
    schema_fingerprint: str,
    binding: IdentityBinding,
) -> dict[str, Any]:
    model_id = model["id"]
    reference = _record_id("prov-aa-model", {"source_id": SOURCE_ID, "model_id": model_id})
    return {
        "schema_version": SCHEMA_VERSION,
        "provenance_ref": reference,
        "source_id": SOURCE_ID,
        "source_tier": SOURCE_TIER,
        "endpoint": acquisition.endpoint,
        "as_of": None,
        "fetched_at": acquisition.fetched_at,
        "acquisition": "INGESTED",
        "source_identity_seen": model_id,
        "resolved_to": binding.model_key,
        "mapping_basis": binding.mapping_basis,
        "attribution": (
            "Artificial Analysis official Data API model catalog; source-native model id="
            f"{model_id}; release_date={model.get('release_date') or UNKNOWN}."
        ),
        "rights_ref": RIGHTS_REF,
        "payload_sha256": acquisition.source_digest,
        "adapter_version": ADAPTER_VERSION,
        "source_schema_fingerprint": schema_fingerprint,
        "source_snapshot_id": acquisition.source_digest,
    }


def _observation_provenance(
    *,
    model: Mapping[str, Any],
    evaluation: str,
    acquisition: AAAcquisition,
    schema_fingerprint: str,
    binding: IdentityBinding | None,
) -> dict[str, Any]:
    source_identity = model["id"]
    reference = _record_id(
        "prov-aa-eval",
        {"source_id": SOURCE_ID, "model_id": source_identity, "evaluation": evaluation},
    )
    return {
        "schema_version": SCHEMA_VERSION,
        "provenance_ref": reference,
        "source_id": SOURCE_ID,
        "source_tier": SOURCE_TIER,
        "endpoint": acquisition.endpoint,
        "as_of": None,
        "fetched_at": acquisition.fetched_at,
        "acquisition": "INGESTED",
        "source_identity_seen": source_identity,
        "resolved_to": binding.model_key if binding is not None else None,
        "mapping_basis": binding.mapping_basis if binding is not None else "exact_id",
        "attribution": (
            "Artificial Analysis official Data API; source-native evaluation field="
            f"{evaluation}; model id={source_identity}; source measurement time={UNKNOWN}."
        ),
        "rights_ref": RIGHTS_REF,
        "payload_sha256": acquisition.source_digest,
        "adapter_version": ADAPTER_VERSION,
        "source_schema_fingerprint": schema_fingerprint,
        "source_snapshot_id": acquisition.source_digest,
    }


def _common_benchmark(evaluation: str, index_version: int | float) -> dict[str, Any]:
    version = f"index-{index_version}" if evaluation == "artificial_analysis_intelligence_index" else UNKNOWN
    return {
        "id": f"artificial-analysis.{evaluation}",
        "version": version,
        "policy_version": None,
        "source_label": f"Artificial Analysis evaluation: {evaluation}",
        "harness": None,
    }


def _common_invocation() -> dict[str, Any]:
    return {
        "reasoning_config": UNKNOWN,
        "harness": UNKNOWN,
        "harness_version": None,
        "effort_label": None,
        "provider_ref": None,
    }


def _common_temporal() -> dict[str, Any]:
    return {
        "aggregate_as_of": None,
        "observed_at": None,
        "window_start": None,
        "window_end": None,
    }


def _model_record(
    *,
    model: Mapping[str, Any],
    binding: IdentityBinding,
    provenance_ref: str,
) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "model_key": binding.model_key,
        "display_name": binding.model_key,
        "vendor": binding.vendor,
        "family": binding.family,
        **({"release": dict(binding.release)} if binding.release else {}),
        "record_state": "DISCOVERED",
        # The adapter never invents an alias from name or slug.  The source id
        # was already present in the explicit IdentityIndex.
        "aliases": [],
        "surfaces": [{
            "schema_version": SCHEMA_VERSION,
            "surface_kind": "first_party_product",
            "surface": "artificial-analysis",
            "surface_id": model["id"],
            "label": model["name"],
            "availability": "unknown",
            "serving_route": None,
            "pricing": None,
            "context_tokens": None,
            "lifecycle": [],
            "provenance_ref": provenance_ref,
            "note": "Source catalog identity only; no callable route or capability was inferred.",
        }],
        "open_weights": binding.open_weights,
        "weight_view": binding.weight_view,
    }


def normalize_acquisition(acquisition: AAAcquisition, identity_index: IdentityIndex) -> IngestionArtifact:
    """Convert one validated acquisition into Layer-1 observations or pending evidence."""

    pages = _validate_pages(acquisition.pages)
    fetched_at = _ensure_datetime(acquisition.fetched_at, "fetched_at")
    schema_fingerprint = _contract_fingerprint()
    rows = _source_rows(pages)
    artifact = IngestionArtifact(
        source_status={SOURCE_ID: "ok"},
        source_metadata={
            SOURCE_ID: {
                "adapter_version": ADAPTER_VERSION,
                "source_contract_version": SOURCE_CONTRACT_VERSION,
                "source_class": SOURCE_CLASS,
                "endpoint": acquisition.endpoint,
                "api_tier": acquisition.tier,
                "rights_state": _rights_state(acquisition.tier),
                "rights_ref": RIGHTS_REF,
                "rights_basis": "Artificial Analysis current Data API docs/terms; external redistribution remains unapproved.",
                "attribution": "Artificial Analysis",
                "publication": False,
                "fixture_subset": acquisition.fixture_subset,
                "fixture_sha256": acquisition.fixture_sha256,
                "source_digest": acquisition.source_digest,
                "payload_digest": acquisition.source_digest,
                "fetched_at": fetched_at,
                "page_count": len(pages),
                "record_count": len(rows),
                "pending_count": 0,
                "source_schema_fingerprint": schema_fingerprint,
                "source_evaluation_fields": sorted(_EVALUATION_KEYS),
                "source_measurement_time_basis": "release_date retained; source measurement/as_of not provided by this endpoint",
                "source_rows": rows,
            }
        },
    )
    seen_unresolved: set[str] = set()
    models_by_key: dict[str, dict[str, Any]] = {}
    for model in rows:
        model_id = model["id"]
        binding = identity_index.resolve(SOURCE_ID, model_id)
        if binding is not None:
            model_provenance = _model_provenance(
                model=model,
                acquisition=acquisition,
                schema_fingerprint=schema_fingerprint,
                binding=binding,
            )
            artifact.provenance.append(model_provenance)
            models_by_key[binding.model_key] = _model_record(
                model=model,
                binding=binding,
                provenance_ref=model_provenance["provenance_ref"],
            )
        elif model_id not in seen_unresolved:
            seen_unresolved.add(model_id)
            artifact.unresolved_identities.append({
                "schema_version": SCHEMA_VERSION,
                "seen_as": model_id,
                "surface": "artificial-analysis",
                "appeared_in": SOURCE_ID,
                "note": (
                    "Artificial Analysis stable id was not present in the exact source-scoped IdentityIndex; "
                    "name/slug joins are prohibited and no ModelRecord was created."
                ),
            })
        for evaluation, value in sorted(model["evaluations"].items()):
            if value is None:
                continue
            provenance = _observation_provenance(
                model=model,
                evaluation=evaluation,
                acquisition=acquisition,
                schema_fingerprint=schema_fingerprint,
                binding=binding,
            )
            artifact.provenance.append(provenance)
            benchmark = _common_benchmark(evaluation, pages[0]["intelligence_index_version"])
            metric = {
                "kind": "source_defined",
                "value": value,
                "unit": "source_value",
                "n": None,
                "stddev": None,
                "source_label": evaluation,
            }
            aggregation = {
                "kind": "benchmark_aggregate",
                "window_size": None,
                "window_unit": None,
                "population_n": None,
            }
            temporal = _common_temporal()
            attribution = provenance["attribution"]
            if binding is None:
                pending_material = {
                    "source_id": model_id,
                    "evaluation": evaluation,
                    "benchmark": benchmark,
                    "metric": metric,
                    "aggregation": aggregation,
                    "temporal": temporal,
                }
                artifact.pending_evidence.append({
                    "schema_version": SCHEMA_VERSION,
                    "pending_id": _record_id("pending-aa", pending_material),
                    "source_identity_label": model["name"],
                    "source_id": model_id,
                    "task_ref": None,
                    "harness_ref": {
                        "harness_id": None,
                        "harness_version": None,
                        "source_label": "Artificial Analysis Data API",
                    },
                    "invocation_profile": _common_invocation(),
                    "benchmark": benchmark,
                    "metric": metric,
                    "aggregation": aggregation,
                    "temporal": temporal,
                    "as_of": None,
                    "fetched_at": fetched_at,
                    "attribution": attribution,
                    "provenance_ref": provenance["provenance_ref"],
                })
            else:
                observation = {
                    "schema_version": SCHEMA_VERSION,
                    "obs_id": "",
                    "subject": {
                        "model_key": binding.model_key,
                        "release": binding.release["tag"] if binding.release else None,
                        "surface_ref": {"surface_kind": "first_party_product", "surface": "artificial-analysis"},
                        "identity_confidence": binding.confidence,
                    },
                    "invocation_profile": _common_invocation(),
                    "harness_ref": {
                        "harness_id": None,
                        "harness_version": None,
                        "source_label": "Artificial Analysis Data API",
                    },
                    "task_ref": None,
                    "source": SOURCE_ID,
                    "benchmark": benchmark,
                    "metric": metric,
                    "aggregation": aggregation,
                    "temporal": temporal,
                    "as_of": None,
                    "fetched_at": fetched_at,
                    "attribution": attribution,
                    "provenance_ref": provenance["provenance_ref"],
                }
                observation["obs_id"] = _record_id(
                    "obs-aa",
                    {key: value for key, value in observation.items() if key not in {"obs_id", "fetched_at"}},
                )
                artifact.observations.append(observation)
    artifact.model_records = sorted(models_by_key.values(), key=lambda item: item["model_key"])
    metadata = artifact.source_metadata[SOURCE_ID]
    metadata["record_count"] = len(rows)
    metadata["observation_count"] = len(artifact.observations)
    metadata["pending_count"] = len(artifact.pending_evidence)
    metadata["evaluation_count"] = sum(
        value is not None for row in rows for value in row["evaluations"].values()
    )
    try:
        encoded_metadata = _stable_json(metadata).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise SourceSchemaError("AA source metadata could not be serialized strictly") from exc
    if len(encoded_metadata) > MAX_SOURCE_METADATA_BYTES:
        raise SourceSchemaError("AA source metadata exceeded the bounded serialization size")
    return artifact.sorted_copy()


def validate_artificial_analysis_artifact(
    artifact: IngestionArtifact,
    validator: LocalSchemaValidator | None = None,
) -> list[str]:
    """Validate generic canonical objects and OFF-02-specific source traceability."""

    from src.ingest.openrouter import validate_artifact

    value = artifact.sorted_copy()
    findings = list(validate_artifact(value, validator or LocalSchemaValidator()))
    metadata = value.source_metadata.get(SOURCE_ID)
    metadata_endpoint: str | None = None
    if not isinstance(metadata, Mapping):
        findings.append("SourceMetadata: AA_SOURCE_METADATA_MISSING")
    else:
        for field in (
            "adapter_version",
            "source_contract_version",
            "rights_ref",
            "attribution",
            "endpoint",
            "api_tier",
            "payload_digest",
            "source_digest",
            "source_schema_fingerprint",
        ):
            if not isinstance(metadata.get(field), str) or not metadata[field]:
                findings.append(f"SourceMetadata[{SOURCE_ID}]: {field} missing")
        metadata_endpoint = metadata.get("endpoint") if isinstance(metadata.get("endpoint"), str) else None
        if metadata_endpoint != MODELS_ENDPOINT:
            findings.append(f"SourceMetadata[{SOURCE_ID}]: endpoint mismatch")
        if metadata.get("api_tier") not in {"free", "pro", "commercial"}:
            findings.append(f"SourceMetadata[{SOURCE_ID}]: api_tier invalid")
        for digest_field in ("payload_digest", "source_digest"):
            if not _SHA256_RE.fullmatch(str(metadata.get(digest_field, ""))):
                findings.append(f"SourceMetadata[{SOURCE_ID}]: {digest_field} invalid")
        if metadata.get("source_digest") != metadata.get("payload_digest"):
            findings.append(f"SourceMetadata[{SOURCE_ID}]: source/payload digest mismatch")
        if metadata.get("source_schema_fingerprint") != _contract_fingerprint():
            findings.append(f"SourceMetadata[{SOURCE_ID}]: source_schema_fingerprint mismatch")
        rows = metadata.get("source_rows")
        record_count = metadata.get("record_count")
        if isinstance(record_count, bool) or not isinstance(record_count, int) or record_count < 0:
            findings.append(f"SourceMetadata[{SOURCE_ID}]: record_count invalid")
        elif not isinstance(rows, list) or len(rows) != record_count:
            findings.append(f"SourceMetadata[{SOURCE_ID}]: source_rows count mismatch")
        elif len(rows) > MAX_TOTAL_MODELS:
            findings.append(f"SourceMetadata[{SOURCE_ID}]: source_rows exceeds adapter bound")
        else:
            for row_index, row in enumerate(rows):
                try:
                    normalized_row = _validate_model(row, row_index)
                except SourceSchemaError as exc:
                    findings.append(f"SourceMetadata[{SOURCE_ID}].source_rows[{row_index}]: {exc}")
                else:
                    if _stable_json(normalized_row) != _stable_json(row):
                        findings.append(f"SourceMetadata[{SOURCE_ID}].source_rows[{row_index}]: source row normalization mismatch")
        evaluation_fields = metadata.get("source_evaluation_fields")
        if evaluation_fields != sorted(_EVALUATION_KEYS):
            findings.append(f"SourceMetadata[{SOURCE_ID}]: source_evaluation_fields mismatch")
        if metadata.get("publication") is not False:
            findings.append(f"SourceMetadata[{SOURCE_ID}]: PUBLICATION_MUST_REMAIN_DISABLED")
    for object_type, objects in (
        ("ModelRecord", value.model_records),
        ("Observation", value.observations),
        ("PendingEvidence", value.pending_evidence),
        ("UnresolvedIdentity", value.unresolved_identities),
        ("Provenance", value.provenance),
    ):
        for index, item in enumerate(objects):
            for finding in lint_prohibited_fields(item):
                findings.append(f"{object_type}[{index}] {finding.format()}")
            if object_type in {"Observation", "PendingEvidence"}:
                for finding in lint_execution_observation(item, pending=object_type == "PendingEvidence"):
                    findings.append(f"{object_type}[{index}] {finding.format()}")
    findings.extend(finding.format() for finding in finite_numeric_findings(value.semantic_value()))
    for provenance in value.provenance:
        if provenance.get("source_id") != SOURCE_ID:
            findings.append("Provenance: AA_SOURCE_ID_MISMATCH")
        if not _SHA256_RE.fullmatch(str(provenance.get("payload_sha256", ""))):
            findings.append(f"Provenance[{provenance.get('provenance_ref')}]: payload_sha256 invalid")
        if metadata_endpoint is not None and provenance.get("endpoint") != metadata_endpoint:
            findings.append(f"Provenance[{provenance.get('provenance_ref')}]: endpoint mismatch")
    return sorted(set(findings))


def _result_from_artifact(artifact: IngestionArtifact, acquisition: AAAcquisition) -> SourceRunResult:
    findings = validate_artificial_analysis_artifact(artifact)
    if findings:
        raise SourceSchemaError("; ".join(findings))
    return SourceRunResult(
        source_id=SOURCE_ID,
        adapter_version=ADAPTER_VERSION,
        status="SUCCESS",
        source_contract_version=SOURCE_CONTRACT_VERSION,
        fetched_at=acquisition.fetched_at,
        provenance=tuple(artifact.provenance),
        source_digest=acquisition.source_digest,
        observation_count=len(artifact.observations),
        pending_evidence_count=len(artifact.pending_evidence),
        rights_state=_rights_state(acquisition.tier),
        artifact=artifact,
    )


def _failed_result(*, status: str, fetched_at: str, error_code: str, rights_state: str = "UNKNOWN", error: str | None = None) -> SourceRunResult:
    return SourceRunResult(
        source_id=SOURCE_ID,
        adapter_version=ADAPTER_VERSION,
        status=status,
        source_contract_version=SOURCE_CONTRACT_VERSION,
        fetched_at=fetched_at,
        error_code=error_code,
        rights_state=rights_state,
        error=error,
    )


def run_artificial_analysis(
    *,
    mode: str = "fixture",
    fixture_dir: Path | None = None,
    identity_index: IdentityIndex | None = None,
    fetched_at: str | None = None,
    client: ArtificialAnalysisHTTPClient | None = None,
) -> SourceRunResult:
    """Run fixture or activation-gated live acquisition and normalization."""

    timestamp = _ensure_datetime(fetched_at or _now_utc(), "fetched_at")
    if mode not in {"fixture", "live"}:
        return _failed_result(status="SOURCE_DRIFT", fetched_at=timestamp, error_code="AA_UNSUPPORTED_MODE")
    index = identity_index or IdentityIndex()
    try:
        if mode == "fixture":
            project_root = Path(__file__).resolve().parents[2]
            acquisition = load_fixture(fixture_dir or project_root / "fixtures" / "artificial-analysis", fetched_at=timestamp)
        else:
            key = os.environ.get(API_KEY_ENV)
            if not isinstance(key, str) or not key.strip():
                return _failed_result(
                    status="BLOCKED_SECRET",
                    fetched_at=timestamp,
                    error_code="BLOCKED_SECRET_NOT_CONFIGURED",
                )
            active_client = client or ArtificialAnalysisHTTPClient(api_key=key)
            acquisition = active_client.fetch(fetched_at=timestamp)
        artifact = normalize_acquisition(acquisition, index)
        return _result_from_artifact(artifact, acquisition)
    except SourceSchemaError as exc:
        return _failed_result(status="SOURCE_DRIFT", fetched_at=timestamp, error_code=exc.code)
    except AuthError as exc:
        return _failed_result(status="FAILED_SOURCE", fetched_at=timestamp, error_code=exc.code)
    except ArtificialAnalysisError as exc:
        return _failed_result(status="FAILED_SOURCE", fetched_at=timestamp, error_code=exc.code)
    except Exception:  # noqa: BLE001 - source failures become an explicit envelope without echoing details
        return _failed_result(status="FAILED_SOURCE", fetched_at=timestamp, error_code="AA_UNEXPECTED_FAILURE")


def run_off02(**kwargs: Any) -> SourceRunResult:
    """Compatibility name used by the OFF-02 CLI and focused tests."""

    return run_artificial_analysis(**kwargs)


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
    "API_KEY_ENV",
    "ArtificialAnalysisError",
    "ArtificialAnalysisHTTPClient",
    "AuthError",
    "FetchError",
    "MODELS_ENDPOINT",
    "RIGHTS_REF",
    "SOURCE_CONTRACT_VERSION",
    "SOURCE_ID",
    "SourceSchemaError",
    "artifact_from_dict",
    "artifact_to_dict",
    "load_fixture",
    "normalize_acquisition",
    "run_artificial_analysis",
    "run_off02",
    "validate_artificial_analysis_artifact",
    "validate_page_envelope",
]
