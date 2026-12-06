"""Bounded AUTO-01 snapshot orchestration.

This module is intentionally a thin coordinator.  Codex Radar owns source
normalization, ``contract_validation`` owns the shared PendingEvidence policy,
Foundation owns canonical snapshot validation and digesting, and
``LocalSnapshotPublisher`` owns the only final publication path.

The runner never writes raw source bodies.  Fixture mode is the safe default;
replay is manual and validation-only; live mode is separately gated by an
exact reviewed replay status and the exact running Git SHA.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Mapping

from src.contract_validation import LocalSchemaValidator
from src.canonical_registry import CanonicalRegistryError, load_canonical_registry
from src.ingest.codex_radar import (
    BENCHMARKS_ENDPOINT,
    CodexRadarSourceClient,
    FetchError as CodexRadarFetchError,
    IdentityBinding,
    IdentityIndex,
    SourceSchemaError as CodexRadarSourceSchemaError,
    normalize_codex_radar_payloads,
    validate_codex_radar_artifact,
    table_endpoint,
)
from src.ingest.openrouter import IngestionArtifact
from src.snapshot_publication import LocalSnapshotPublisher, PublicationError, PublicationResult


SCHEMA_VERSION = "1.2.0"
CONFIG_VERSION = "auto-01-v1"
DEFAULT_FETCHED_AT = "2026-08-12T01:00:00Z"
DEFAULT_MODE = "fixture"
MODES = frozenset({"fixture", "replay", "live"})


class Auto01Error(Exception):
    """A configuration, source, validation, or publication failure."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class Auto01RunResult:
    """Stable result envelope for the CLI and operator-facing tests."""

    status: str
    mode: str
    content_digest: str | None = None
    snapshot_id: str | None = None
    error_code: str | None = None
    error: str | None = None
    publication: PublicationResult | None = field(default=None, repr=False, compare=False)
    artifact: IngestionArtifact | None = field(default=None, repr=False, compare=False)

    def as_dict(self) -> dict[str, Any]:
        value: dict[str, Any] = {
            "status": self.status,
            "mode": self.mode,
            "content_digest": self.content_digest,
            "snapshot_id": self.snapshot_id,
            "error_code": self.error_code,
            "error": self.error,
        }
        if self.publication is not None:
            value["publication"] = {
                "status": self.publication.status,
                "snapshot_id": self.publication.snapshot_id,
                "content_digest": self.publication.content_digest,
                "previous_snapshot_id": self.publication.previous_snapshot_id,
                "previous_content_digest": self.publication.previous_content_digest,
            }
        if self.artifact is not None:
            value["counts"] = self.artifact.counts()
        return value


def _project_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _read_json(path: Path, code: str) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise Auto01Error(code, f"cannot read JSON input: {path}") from exc


def _require_mapping(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise Auto01Error("AUTO01_CONFIG_INVALID", f"{label} must be an object")
    return value


def _require_string(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise Auto01Error("AUTO01_CONFIG_INVALID", f"{label} must be a non-empty string")
    return value


def _strict_keys(value: Mapping[str, Any], allowed: set[str], label: str) -> None:
    unknown = sorted(set(value) - allowed)
    if unknown:
        raise Auto01Error("AUTO01_CONFIG_INVALID", f"{label} has unsupported fields: {', '.join(unknown)}")


def load_production_config(path: Path) -> dict[str, Any]:
    """Load the bounded production configuration without applying defaults silently."""

    value = _require_mapping(_read_json(path, "AUTO01_CONFIG_INVALID"), "production config")
    _strict_keys(value, {"config_version", "schema_version", "source_id", "fixture", "replay", "live"}, "production config")
    if value.get("config_version") != CONFIG_VERSION:
        raise Auto01Error("AUTO01_CONFIG_INVALID", "unsupported AUTO-01 config version")
    if value.get("schema_version") != SCHEMA_VERSION:
        raise Auto01Error("AUTO01_CONFIG_INVALID", "AUTO-01 config schema version must remain 1.2.0")
    if value.get("source_id") != "codex-radar":
        raise Auto01Error("AUTO01_CONFIG_INVALID", "AUTO-01 source_id must be codex-radar")
    fixture = _require_mapping(value.get("fixture"), "production config.fixture")
    _strict_keys(fixture, {"catalog_path", "table_path", "benchmark_id", "fetched_at"}, "production config.fixture")
    for key in ("catalog_path", "table_path", "benchmark_id", "fetched_at"):
        _require_string(fixture.get(key), f"production config.fixture.{key}")
    replay = _require_mapping(value.get("replay"), "production config.replay")
    _strict_keys(replay, {"benchmark_id", "timeout_seconds", "max_retries", "max_retry_delay_seconds"}, "production config.replay")
    _require_string(replay.get("benchmark_id"), "production config.replay.benchmark_id")
    live = _require_mapping(value.get("live"), "production config.live")
    _strict_keys(live, {"enabled", "status", "required_status", "rights_gate"}, "production config.live")
    if not isinstance(live.get("enabled"), bool):
        raise Auto01Error("AUTO01_CONFIG_INVALID", "production config.live.enabled must be boolean")
    if live.get("required_status") != "PASS":
        raise Auto01Error("AUTO01_CONFIG_INVALID", "production config.live.required_status must be PASS")
    _require_string(live.get("status"), "production config.live.status")
    if live.get("rights_gate") != "DISABLED":
        raise Auto01Error("AUTO01_CONFIG_INVALID", "AUTO-01 rights gate must remain DISABLED")
    return value


def _resolve_project_path(value: str, *, project_root: Path) -> Path:
    path = Path(value)
    return path if path.is_absolute() else (project_root / path).resolve()


def _model_registry_values(path: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Read explicit ModelRecords and their explicit provenance inputs.

    A registry may be a directory containing ``model_records/`` and
    ``provenance/`` collections, or a JSON object with those two collections.
    Provenance is carried alongside the registry because Foundation requires
    every supplied ModelRecord surface to point to a supplied provenance record.
    """

    paths: list[Path]
    registry_provenance: list[Any] = []
    if path.is_dir():
        model_dir = path / "model_records"
        root = model_dir if model_dir.is_dir() else path
        paths = sorted(root.rglob("*.json"))
        if not paths:
            raise Auto01Error("AUTO01_MODEL_REGISTRY_INVALID", f"no ModelRecord JSON files found under {root}")
        values: list[Any] = [_read_json(item, "AUTO01_MODEL_REGISTRY_INVALID") for item in paths]
        provenance_dir = path / "provenance"
        if provenance_dir.is_dir():
            registry_provenance = [
                _read_json(item, "AUTO01_MODEL_REGISTRY_INVALID")
                for item in sorted(provenance_dir.rglob("*.json"))
            ]
    else:
        values = [_read_json(path, "AUTO01_MODEL_REGISTRY_INVALID")]
    if len(values) == 1 and isinstance(values[0], dict) and "model_records" in values[0]:
        registry = values[0]
        values = registry["model_records"]
        registry_provenance = registry.get("provenance", [])
    elif len(values) == 1 and isinstance(values[0], list):
        values = values[0]
    records: list[dict[str, Any]] = []
    validator = LocalSchemaValidator()
    seen: set[str] = set()
    for index, value in enumerate(values):
        if not isinstance(value, dict):
            raise Auto01Error("AUTO01_MODEL_REGISTRY_INVALID", f"ModelRecord[{index}] must be an object")
        findings = validator.validate(value, "model_record.schema.json")
        if findings:
            detail = " | ".join(finding.format() for finding in findings)
            raise Auto01Error("AUTO01_MODEL_REGISTRY_INVALID", f"ModelRecord[{index}] failed schema validation: {detail}")
        model_key = value.get("model_key")
        if not isinstance(model_key, str) or model_key in seen:
            raise Auto01Error("AUTO01_MODEL_REGISTRY_INVALID", f"duplicate or invalid canonical model_key: {model_key}")
        seen.add(model_key)
        records.append(dict(value))
    if not records:
        raise Auto01Error("AUTO01_MODEL_REGISTRY_INVALID", "canonical ModelRecord input is empty")
    provenance: list[dict[str, Any]] = []
    provenance_refs: set[str] = set()
    for index, value in enumerate(registry_provenance):
        if not isinstance(value, dict):
            raise Auto01Error("AUTO01_MODEL_REGISTRY_INVALID", f"registry Provenance[{index}] must be an object")
        findings = validator.validate(value, "provenance.schema.json")
        if findings:
            detail = " | ".join(finding.format() for finding in findings)
            raise Auto01Error("AUTO01_MODEL_REGISTRY_INVALID", f"registry Provenance[{index}] failed schema validation: {detail}")
        provenance_ref = value.get("provenance_ref")
        if not isinstance(provenance_ref, str) or provenance_ref in provenance_refs:
            raise Auto01Error("AUTO01_MODEL_REGISTRY_INVALID", f"duplicate or invalid registry provenance_ref: {provenance_ref}")
        provenance_refs.add(provenance_ref)
        provenance.append(dict(value))
    return sorted(records, key=lambda item: item["model_key"]), sorted(provenance, key=lambda item: item["provenance_ref"])


def load_identity_index(path: Path, model_records: list[dict[str, Any]]) -> IdentityIndex:
    """Load only exact, source-scoped aliases whose target is in the registry."""

    value = _require_mapping(_read_json(path, "AUTO01_IDENTITY_CONFIG_INVALID"), "identity config")
    _strict_keys(value, {"config_version", "source_id", "mappings"}, "identity config")
    if value.get("config_version") != CONFIG_VERSION or value.get("source_id") != "codex-radar":
        raise Auto01Error("AUTO01_IDENTITY_CONFIG_INVALID", "identity config version/source is unsupported")
    mappings = value.get("mappings")
    if not isinstance(mappings, list):
        raise Auto01Error("AUTO01_IDENTITY_CONFIG_INVALID", "identity config.mappings must be an array")
    registry = {record["model_key"]: record for record in model_records}
    index = IdentityIndex()
    seen_aliases: set[str] = set()
    for number, raw in enumerate(mappings):
        mapping = _require_mapping(raw, f"identity config.mappings[{number}]")
        _strict_keys(mapping, {"external_id", "model_key", "mapping_basis", "confidence"}, f"identity config.mappings[{number}]")
        external_id = _require_string(mapping.get("external_id"), f"identity config.mappings[{number}].external_id")
        model_key = _require_string(mapping.get("model_key"), f"identity config.mappings[{number}].model_key")
        if external_id in seen_aliases:
            raise Auto01Error("AUTO01_IDENTITY_CONFIG_INVALID", f"duplicate exact alias: codex-radar:{external_id}")
        seen_aliases.add(external_id)
        if mapping.get("mapping_basis") != "exact_id":
            raise Auto01Error("AUTO01_IDENTITY_CONFIG_INVALID", "AUTO-01 aliases must use exact_id")
        confidence = _require_string(mapping.get("confidence"), f"identity config.mappings[{number}].confidence")
        if confidence not in {"HIGH", "MEDIUM", "LOW", "UNKNOWN"}:
            raise Auto01Error("AUTO01_IDENTITY_CONFIG_INVALID", f"unsupported confidence: {confidence}")
        record = registry.get(model_key)
        if record is None:
            raise Auto01Error("AUTO01_IDENTITY_CONFIG_INVALID", f"alias target is absent from supplied ModelRecords: {model_key}")
        index.add("codex-radar", external_id, IdentityBinding(
            model_key=model_key,
            vendor=record["vendor"],
            family=record["family"],
            mapping_basis="exact_id",
            confidence=confidence,
            release=record.get("release"),
            open_weights=record["open_weights"],
            weight_view=record.get("weight_view"),
        ))
    return index


def _fixture_payloads(config: Mapping[str, Any], *, project_root: Path, fetched_at: str | None, benchmark_id: str | None) -> tuple[dict[str, Any], dict[str, Any], str, str]:
    fixture = config["fixture"]
    catalog_path = _resolve_project_path(fixture["catalog_path"], project_root=project_root)
    table_path = _resolve_project_path(fixture["table_path"], project_root=project_root)
    catalog = _read_json(catalog_path, "AUTO01_SOURCE_FIXTURE_INVALID")
    table = _read_json(table_path, "AUTO01_SOURCE_FIXTURE_INVALID")
    if not isinstance(catalog, dict) or not isinstance(table, dict):
        raise Auto01Error("AUTO01_SOURCE_FIXTURE_INVALID", "Codex Radar fixture envelopes must be objects")
    timestamp = fetched_at or fixture["fetched_at"] or DEFAULT_FETCHED_AT
    return catalog, table, benchmark_id or fixture["benchmark_id"], timestamp


def _normalize_fixture(config: Mapping[str, Any], identity_index: IdentityIndex, *, project_root: Path, fetched_at: str | None, benchmark_id: str | None) -> IngestionArtifact:
    catalog, table, benchmark_id, timestamp = _fixture_payloads(
        config,
        project_root=project_root,
        fetched_at=fetched_at,
        benchmark_id=benchmark_id,
    )
    return normalize_codex_radar_payloads(
        catalog_payload=catalog,
        table_payload=table,
        identity_index=identity_index,
        benchmark_id=benchmark_id,
        fetched_at=timestamp,
        catalog_fetched_at=timestamp,
    )


def _normalize_replay(config: Mapping[str, Any], identity_index: IdentityIndex) -> IngestionArtifact:
    replay = config["replay"]
    client = CodexRadarSourceClient(
        identity_index,
        timeout_seconds=float(replay.get("timeout_seconds", 15.0)),
        max_retries=int(replay.get("max_retries", 2)),
        max_retry_delay_seconds=float(replay.get("max_retry_delay_seconds", 2.0)),
    )
    benchmark_id = replay["benchmark_id"]
    catalog_envelope = client.fetch(BENCHMARKS_ENDPOINT)
    table_envelope = client.fetch(table_endpoint(benchmark_id))
    return normalize_codex_radar_payloads(
        catalog_payload=catalog_envelope.payload,
        table_payload=table_envelope.payload,
        identity_index=identity_index,
        benchmark_id=benchmark_id,
        fetched_at=table_envelope.fetched_at,
        catalog_fetched_at=catalog_envelope.fetched_at,
        catalog_raw_body=catalog_envelope.raw_body,
        table_raw_body=table_envelope.raw_body,
    )


def _git_head(project_root: Path) -> str | None:
    try:
        completed = subprocess.run(
            ["git", "-C", str(project_root), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    value = completed.stdout.strip()
    return value or None


def _blocked(mode: str, code: str, message: str) -> Auto01RunResult:
    return Auto01RunResult(status="BLOCKED", mode=mode, error_code=code, error=message)


def _failed(mode: str, code: str, message: str) -> Auto01RunResult:
    return Auto01RunResult(status="FAILED", mode=mode, error_code=code, error=message)


def _check_live_gate(config: Mapping[str, Any], *, project_root: Path, replay_status: str | None, replay_sha: str | None, running_sha: str | None) -> Auto01RunResult | None:
    live = config["live"]
    if not live["enabled"]:
        return _blocked("live", "LIVE_MODE_DISABLED", "live mode is disabled; current status is ENVIRONMENT_BLOCKED")
    status = replay_status if replay_status is not None else os.environ.get("LIVE_REPLAY", "")
    provided_sha = replay_sha if replay_sha is not None else os.environ.get("LIVE_REPLAY_SHA", "")
    exact_running_sha = running_sha or _git_head(project_root)
    if status != "PASS":
        return _blocked("live", "LIVE_REPLAY_NOT_AUTHORIZED", "LIVE_REPLAY must be exactly PASS")
    if not provided_sha or not exact_running_sha or provided_sha != exact_running_sha:
        return _blocked("live", "LIVE_REPLAY_SHA_MISMATCH", "LIVE_REPLAY_SHA must exactly match the running code SHA")
    return None


def _candidate_validation(artifact: IngestionArtifact) -> str | None:
    findings = validate_codex_radar_artifact(artifact)
    return " | ".join(findings) if findings else None


def _validate_or_publish(
    artifact: IngestionArtifact,
    *,
    output_root: Path | None,
    generated_at: str | None,
    publish: bool,
) -> PublicationResult:
    if publish:
        if output_root is None:
            raise Auto01Error("AUTO01_OUTPUT_REQUIRED", "fixture publication requires --output-root")
        publisher = LocalSnapshotPublisher(output_root)
        return publisher.publish(artifact, generated_at=generated_at)
    # Replay and dry-run still use the complete existing publication validator,
    # but their staging root is disposable and cannot change repository state.
    with tempfile.TemporaryDirectory(prefix="auto01-validation-") as temporary:
        return LocalSnapshotPublisher(Path(temporary)).publish(artifact, generated_at=generated_at)


def run_auto01(
    *,
    mode: str = DEFAULT_MODE,
    model_registry: Path,
    config_path: Path | None = None,
    identity_config_path: Path | None = None,
    output_root: Path | None = None,
    project_root: Path | None = None,
    canonical_provenance_root: Path | None = None,
    benchmark_id: str | None = None,
    fetched_at: str | None = None,
    generated_at: str | None = None,
    dry_run: bool = False,
    live_replay_status: str | None = None,
    live_replay_sha: str | None = None,
    running_sha: str | None = None,
) -> Auto01RunResult:
    """Execute one bounded AUTO-01 run.

    ``model_registry`` is mandatory by design.  The source adapter never
    creates a ModelRecord, and the runner never derives one from a display name
    or source row.
    """

    if mode not in MODES:
        raise Auto01Error("AUTO01_MODE_INVALID", f"unsupported AUTO-01 mode: {mode}")
    root = (project_root or _project_root()).resolve()
    config_path = (config_path or root / "config" / "auto01.production.json").resolve()
    identity_config_path = (identity_config_path or root / "config" / "auto01" / "codex_radar_identity.json").resolve()
    config = load_production_config(config_path)
    if benchmark_id is not None:
        config = dict(config)
        config["replay"] = dict(config["replay"])
        config["replay"]["benchmark_id"] = benchmark_id

    if mode == "live":
        blocked = _check_live_gate(
            config,
            project_root=root,
            replay_status=live_replay_status,
            replay_sha=live_replay_sha,
            running_sha=running_sha,
        )
        if blocked is not None:
            return blocked

    try:
        if canonical_provenance_root is None:
            records, registry_provenance = _model_registry_values(model_registry.resolve())
        else:
            if not model_registry.is_absolute() or not canonical_provenance_root.is_absolute():
                raise Auto01Error(
                    "AUTO01_MODEL_REGISTRY_INVALID",
                    "canonical ModelRecord and Provenance roots must be absolute paths",
                )
            canonical_registry = load_canonical_registry(
                model_registry,
                canonical_provenance_root,
            )
            records = [dict(record) for record in canonical_registry.model_records]
            registry_provenance = [dict(item) for item in canonical_registry.provenance]
    except CanonicalRegistryError as exc:
        raise Auto01Error("AUTO01_MODEL_REGISTRY_INVALID", str(exc)) from exc
    identity_index = load_identity_index(identity_config_path, records)
    try:
        if mode == "fixture":
            artifact = _normalize_fixture(
                config,
                identity_index,
                project_root=root,
                fetched_at=fetched_at,
                benchmark_id=benchmark_id,
            )
        else:
            artifact = _normalize_replay(config, identity_index)
    except (CodexRadarFetchError, CodexRadarSourceSchemaError, Auto01Error) as exc:
        if isinstance(exc, Auto01Error):
            return _failed(mode, exc.code, exc.message)
        code = "AUTO01_FETCH_FAILED" if isinstance(exc, CodexRadarFetchError) else "AUTO01_SOURCE_SCHEMA_FAILED"
        return _failed(mode, code, str(exc))
    except (OSError, ValueError, TypeError) as exc:
        return _failed(mode, "AUTO01_SOURCE_FAILED", str(exc))

    artifact = replace(
        artifact,
        model_records=records,
        provenance=sorted([*artifact.provenance, *registry_provenance], key=lambda item: item["provenance_ref"]),
    )
    finding = _candidate_validation(artifact)
    if finding:
        return _failed(mode, "AUTO01_CANONICAL_VALIDATION_FAILED", finding)

    # Live/replay never promote source output.  Fixture publication is local
    # only, and dry-run always uses a disposable root.
    publish = mode == "fixture" and not dry_run
    try:
        publication = _validate_or_publish(
            artifact,
            output_root=output_root,
            generated_at=generated_at or fetched_at or DEFAULT_FETCHED_AT,
            publish=publish,
        )
    except (PublicationError, Auto01Error) as exc:
        message = exc.message if isinstance(exc, Auto01Error) else str(exc)
        code = exc.code if isinstance(exc, Auto01Error) else "AUTO01_PUBLICATION_FAILED"
        return _failed(mode, code, message)

    if dry_run:
        status = "DRY_RUN"
    elif mode == "replay" or mode == "live":
        status = "VALIDATED"
    else:
        status = publication.status
    return Auto01RunResult(
        status=status,
        mode=mode,
        content_digest=publication.content_digest,
        snapshot_id=publication.snapshot_id,
        publication=publication,
        artifact=artifact,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run bounded AUTO-01 Codex Radar snapshot automation")
    parser.add_argument("--mode", choices=sorted(MODES), default=DEFAULT_MODE, help="fixture is the safe default; replay is manual; live is gated")
    parser.add_argument("--model-registry", required=True, type=Path, help="explicit canonical ModelRecord JSON file or directory")
    parser.add_argument("--canonical-provenance-root", type=Path, default=None, help="explicit canonical Provenance directory bound to --model-registry")
    parser.add_argument("--config", dest="config_path", type=Path, default=None)
    parser.add_argument("--identity-config", dest="identity_config_path", type=Path, default=None)
    parser.add_argument("--output-root", type=Path, default=None, help="local snapshot root; required for non-dry-run fixture mode")
    parser.add_argument("--benchmark-id", default=None)
    parser.add_argument("--fetched-at", default=None)
    parser.add_argument("--generated-at", default=None)
    parser.add_argument("--dry-run", action="store_true", help="validate in disposable local staging only")
    parser.add_argument("--live-replay-status", default=None)
    parser.add_argument("--live-replay-sha", default=None)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = run_auto01(
            mode=args.mode,
            model_registry=args.model_registry,
            canonical_provenance_root=args.canonical_provenance_root,
            config_path=args.config_path,
            identity_config_path=args.identity_config_path,
            output_root=args.output_root,
            benchmark_id=args.benchmark_id,
            fetched_at=args.fetched_at,
            generated_at=args.generated_at,
            dry_run=args.dry_run,
            live_replay_status=args.live_replay_status,
            live_replay_sha=args.live_replay_sha,
        )
    except Auto01Error as exc:
        result = _failed(args.mode, exc.code, exc.message)
    print(json.dumps(result.as_dict(), ensure_ascii=False, sort_keys=True))
    return 0 if result.status in {"PROMOTED", "NO_CHANGE", "VALIDATED", "DRY_RUN"} else 1


if __name__ == "__main__":
    sys.exit(main())
