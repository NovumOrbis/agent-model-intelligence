"""Local P2 ingestion helpers.

The source adapters share one deliberately small result envelope.  The envelope
is operational state only; it is not a benchmark score and it never turns a
blocked or failed source into an empty successful source.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


SOURCE_RUN_STATUSES = frozenset({
    "SUCCESS",
    "NO_CHANGE",
    "FAILED_SOURCE",
    "BLOCKED_SECRET",
    "BLOCKED_RIGHTS",
    "SOURCE_DRIFT",
})


@dataclass(frozen=True)
class SourceRunResult:
    """Source-neutral outcome returned by each independent adapter run."""

    source_id: str
    adapter_version: str
    status: str
    source_contract_version: str
    fetched_at: str
    provenance: tuple[dict[str, Any], ...] = field(default_factory=tuple)
    source_digest: str | None = None
    observation_count: int = 0
    pending_evidence_count: int = 0
    error_code: str | None = None
    rights_state: str = "UNKNOWN"
    artifact: Any | None = field(default=None, repr=False, compare=False)
    error: str | None = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not self.source_id or not self.adapter_version or not self.source_contract_version or not self.fetched_at:
            raise ValueError("SourceRunResult identity and fetched_at are required")
        if self.status not in SOURCE_RUN_STATUSES:
            raise ValueError(f"unsupported source run status: {self.status}")
        for field_name in ("observation_count", "pending_evidence_count"):
            value = getattr(self, field_name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{field_name} must be a non-negative integer")
        if self.source_digest is not None and (
            not isinstance(self.source_digest, str)
            or not self.source_digest.startswith("sha256:")
            or len(self.source_digest) != len("sha256:") + 64
            or any(character not in "0123456789abcdef" for character in self.source_digest.removeprefix("sha256:"))
        ):
            raise ValueError("source_digest must be sha256:<64 lowercase hex> or null")

    def to_dict(self) -> dict[str, Any]:
        """Return a bounded JSON-safe envelope without the in-memory artifact."""

        return {
            "source_id": self.source_id,
            "adapter_version": self.adapter_version,
            "status": self.status,
            "source_contract_version": self.source_contract_version,
            "fetched_at": self.fetched_at,
            "provenance": [dict(item) for item in self.provenance],
            "source_digest": self.source_digest,
            "observation_count": self.observation_count,
            "pending_evidence_count": self.pending_evidence_count,
            "error_code": self.error_code,
            "rights_state": self.rights_state,
            "error": self.error,
        }

    @property
    def successful(self) -> bool:
        return self.status in {"SUCCESS", "NO_CHANGE"}

from .openrouter import (
    BENCHMARKS_ENDPOINT,
    MODELS_ENDPOINT,
    AtomicPromoter,
    FetchError,
    IdentityBinding,
    IdentityIndex,
    IngestionArtifact,
    IngestionRun,
    OpenRouterBenchmarksAdapter,
    OpenRouterModelsAdapter,
    OpenRouterSourceClient,
    PromotionResult,
    SourceSchemaError,
    SourceEnvelope,
    normalize_openrouter_payloads,
    validate_artifact,
)
from .codex_radar import (
    ADAPTER_VERSION as CODEX_RADAR_ADAPTER_VERSION,
    API_HOST as CODEX_RADAR_API_HOST,
    BENCHMARKS_ENDPOINT as CODEX_RADAR_BENCHMARKS_ENDPOINT,
    BENCHMARK_CATALOG_ENDPOINT,
    TABLE_ENDPOINT as CODEX_RADAR_TABLE_ENDPOINT,
    CodexRadarAdapter,
    CodexRadarBenchmarkAdapter,
    CodexRadarCatalog,
    CodexRadarCatalogAdapter,
    CodexRadarHTTPClient,
    CodexRadarPromoter,
    CodexRadarSourceClient,
    CodexRadarTableAdapter,
    FetchError as CodexRadarFetchError,
    SourceSchemaError as CodexRadarSourceSchemaError,
    normalize_codex_radar_payloads,
    table_endpoint,
    validate_codex_radar_artifact,
)
from .artificial_analysis import (
    ADAPTER_VERSION as ARTIFICIAL_ANALYSIS_ADAPTER_VERSION,
    API_KEY_ENV as ARTIFICIAL_ANALYSIS_API_KEY_ENV,
    MODELS_ENDPOINT as ARTIFICIAL_ANALYSIS_MODELS_ENDPOINT,
    ArtificialAnalysisHTTPClient,
    FetchError as ArtificialAnalysisFetchError,
    SourceSchemaError as ArtificialAnalysisSourceSchemaError,
    artifact_from_dict as artificial_analysis_artifact_from_dict,
    artifact_to_dict as artificial_analysis_artifact_to_dict,
    load_fixture as load_artificial_analysis_fixture,
    normalize_acquisition as normalize_artificial_analysis_acquisition,
    run_artificial_analysis,
    run_off02,
    validate_artificial_analysis_artifact,
)
from .swe_bench import (
    ADAPTER_VERSION as SWE_BENCH_ADAPTER_VERSION,
    RIGHTS_REVIEW_ENV as SWE_BENCH_RIGHTS_REVIEW_ENV,
    SOURCE_CONTRACT_VERSION as SWE_BENCH_SOURCE_CONTRACT_VERSION,
    SOURCE_ID as SWE_BENCH_SOURCE_ID,
    SweBenchHTTPClient,
    FetchError as SweBenchFetchError,
    SourceSchemaError as SweBenchSourceSchemaError,
    artifact_from_dict as swe_bench_artifact_from_dict,
    artifact_to_dict as swe_bench_artifact_to_dict,
    load_fixture as load_swe_bench_fixture,
    normalize_acquisition as normalize_swe_bench_acquisition,
    run_off03,
    run_swe_bench,
    validate_leaderboards,
    validate_swe_bench_artifact,
)

__all__ = [
    "BENCHMARKS_ENDPOINT",
    "MODELS_ENDPOINT",
    "AtomicPromoter",
    "FetchError",
    "IdentityBinding",
    "IdentityIndex",
    "IngestionArtifact",
    "IngestionRun",
    "OpenRouterBenchmarksAdapter",
    "OpenRouterModelsAdapter",
    "OpenRouterSourceClient",
    "PromotionResult",
    "SourceSchemaError",
    "SourceEnvelope",
    "normalize_openrouter_payloads",
    "validate_artifact",
    "CODEX_RADAR_ADAPTER_VERSION",
    "CODEX_RADAR_API_HOST",
    "CODEX_RADAR_BENCHMARKS_ENDPOINT",
    "BENCHMARK_CATALOG_ENDPOINT",
    "CODEX_RADAR_TABLE_ENDPOINT",
    "CodexRadarAdapter",
    "CodexRadarBenchmarkAdapter",
    "CodexRadarCatalog",
    "CodexRadarCatalogAdapter",
    "CodexRadarHTTPClient",
    "CodexRadarPromoter",
    "CodexRadarSourceClient",
    "CodexRadarTableAdapter",
    "CodexRadarFetchError",
    "CodexRadarSourceSchemaError",
    "normalize_codex_radar_payloads",
    "table_endpoint",
    "validate_codex_radar_artifact",
    "SOURCE_RUN_STATUSES",
    "SourceRunResult",
    "ARTIFICIAL_ANALYSIS_ADAPTER_VERSION",
    "ARTIFICIAL_ANALYSIS_API_KEY_ENV",
    "ARTIFICIAL_ANALYSIS_MODELS_ENDPOINT",
    "ArtificialAnalysisHTTPClient",
    "ArtificialAnalysisFetchError",
    "ArtificialAnalysisSourceSchemaError",
    "artificial_analysis_artifact_from_dict",
    "artificial_analysis_artifact_to_dict",
    "load_artificial_analysis_fixture",
    "normalize_artificial_analysis_acquisition",
    "run_artificial_analysis",
    "run_off02",
    "validate_artificial_analysis_artifact",
    "SWE_BENCH_ADAPTER_VERSION",
    "SWE_BENCH_RIGHTS_REVIEW_ENV",
    "SWE_BENCH_SOURCE_CONTRACT_VERSION",
    "SWE_BENCH_SOURCE_ID",
    "SweBenchHTTPClient",
    "SweBenchFetchError",
    "SweBenchSourceSchemaError",
    "swe_bench_artifact_from_dict",
    "swe_bench_artifact_to_dict",
    "load_swe_bench_fixture",
    "normalize_swe_bench_acquisition",
    "run_off03",
    "run_swe_bench",
    "validate_leaderboards",
    "validate_swe_bench_artifact",
]
