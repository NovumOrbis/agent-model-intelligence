"""AMI Public Reference V3 producer orchestration (AUTO-ONBOARD-1).

One run: Git-bound policy → trust-verified continuity → authoritative discovery →
deterministic identity → rights re-verification → Aider exact attachment →
ModelRecord 1.3 materialization → Public Reference V3 → rights-safe evidence,
state and exceptions. Every durable or external output is serialized through
the durable-output guard before anything is written; a violation writes nothing.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Mapping

from src.auto_onboard.aider_attach import build_attachment_index
from src.auto_onboard.continuity import PUBLISHABLE, ContinuityBlocked, ScanResult
from src.auto_onboard.evidence import build_evidence
from src.auto_onboard.exceptions import build_exceptions, render_summary
from src.auto_onboard.guard import ConfidentialityViolation, DurableOutputGuard
from src.auto_onboard.materialize import materialize_identity
from src.auto_onboard.onboard import advance_state
from src.auto_onboard.policy import PolicyBundle
from src.auto_onboard.rights import evaluate_rights
from src.auto_onboard.upstream import UpstreamClient, UpstreamError
from src.canonical_registry import CanonicalRegistry
from src.ingest.aider_polyglot import PinnedSource, normalize_rows, validate_aider_polyglot_artifact
from src.public_reference_v3 import SeedPlan, project_v3
from src.reference_export_v3 import build_models_reference_v3

PUBLIC_FILENAME = "models-reference.json"
STATE_FILENAME = "dynamic-state.json"
EVIDENCE_FILENAME = "onboarding-evidence.json"
EXCEPTIONS_FILENAME = "onboarding-exceptions.json"
OUTPUT_LAYOUT = {
    "public": PUBLIC_FILENAME,
    "state": STATE_FILENAME,
    "evidence": EVIDENCE_FILENAME,
    "exceptions": EXCEPTIONS_FILENAME,
}


class ProducerError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass
class ProducerInputs:
    bundle: PolicyBundle
    seed_registry: CanonicalRegistry
    seed_model_record_paths: list[Path]
    seed_plan: SeedPlan
    clients: Mapping[str, UpstreamClient]
    scan: ScanResult
    aider_source: Callable[[], PinnedSource]
    trust_id: str
    producer: Mapping[str, Any]
    now: datetime
    fetched_at: str
    generated_at: str


@dataclass
class ProducerResult:
    exit_code: int
    continuity: str
    reason: str
    texts: dict[str, str] = field(default_factory=dict)
    summary: str = ""
    forbidden_count: int = 0


def seed_public_strings(records) -> set[str]:
    """Strings already present in the Git seed registry (not a new disclosure)."""

    values: set[str] = set()
    for record in records:
        values.add(record["model_key"])
        values.add(record.get("display_name", ""))
        for alias in record.get("aliases", []):
            values.add(alias.get("id", ""))
        for surface in record.get("surfaces", []):
            if isinstance(surface.get("surface_id"), str):
                values.add(surface["surface_id"])
    values.discard("")
    return values


def schema_vocabulary() -> set[str]:
    """Every enum/const string and property name in the Git-bound schemas."""

    from src.contract_validation import SCHEMA_ROOT, strict_json_loads

    words: set[str] = set()

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for key, child in node.items():
                if key == "properties" and isinstance(child, dict):
                    words.update(child)
                if key in {"enum", "const"}:
                    values = child if isinstance(child, list) else [child]
                    words.update(value for value in values if isinstance(value, str))
                walk(child)
        elif isinstance(node, list):
            for child in node:
                walk(child)

    for resource in SCHEMA_ROOT.iterdir():
        if resource.name.endswith(".schema.json"):
            walk(strict_json_loads(resource.read_text(encoding="utf-8")))
    return words


def guard_forbidden(engine_forbidden: set[str], seed_records, aider_source: PinnedSource | None) -> set[str]:
    """Scope the defense-in-depth guard to tokens that could disclose an unratified fact.

    Unratified identifiers never enter outputs structurally (they are stored only as
    opaque digests). The guard additionally fails the run if one appears anyway. Tokens
    that cannot disclose the vendor fact because they already occur independently in
    Git-bound or Aider-published material, or are plain words, are exempt so a
    coincidental collision cannot wedge production.
    """

    exempt = seed_public_strings(seed_records) | schema_vocabulary()
    if aider_source is not None:
        for row in aider_source.rows:
            for value in row.values():
                if isinstance(value, (str, int, float)) and not isinstance(value, bool):
                    exempt.add(str(value))
    return {token for token in engine_forbidden if token not in exempt and not token.isalpha()}


def _run_meta(producer: Mapping[str, Any]) -> dict[str, Any]:
    return {"run_id": int(producer["run_id"]), "head_sha": producer["head_sha"], "event": producer["event"]}


def _empty_digest() -> dict[str, int]:
    return {"unresolved_aider_label_count": 0, "pending_discovery_count": 0,
            "withheld_dynamic_identity_count": 0, "deferred_historical_count": 0}


def _failure(inputs: ProducerInputs, outcome: str, reason: str, exit_code: int) -> ProducerResult:
    guard = DurableOutputGuard()
    document = build_exceptions(run=_run_meta(inputs.producer), continuity=outcome, continuity_reason=reason,
                                digest=_empty_digest())
    summary = render_summary(document, public=None)
    guard.check_text(summary)
    return ProducerResult(exit_code=exit_code, continuity=outcome, reason=reason,
                          texts={"exceptions": guard.dumps(document, indent=2) + "\n"}, summary=summary)


def produce(inputs: ProducerInputs) -> ProducerResult:
    bundle = inputs.bundle
    try:
        advance = advance_state(
            bundle=bundle, seed_records=list(inputs.seed_registry.model_records), clients=inputs.clients,
            scan=inputs.scan, now=inputs.now, trust_id=inputs.trust_id, producer=inputs.producer,
        )
    except ContinuityBlocked as exc:
        return _failure(inputs, exc.outcome, exc.reason, 3)
    except UpstreamError as exc:
        return _failure(inputs, "PRODUCER_FAILED", f"UPSTREAM:{exc.code}", 2)
    if advance.outcome not in PUBLISHABLE:
        return _failure(inputs, "PRODUCER_FAILED", "NON_PUBLISHABLE_OUTCOME", 2)

    state = advance.state
    try:
        rights = evaluate_rights(state["identities"], bundle.sources, inputs.clients)
        source = inputs.aider_source()
    except UpstreamError as exc:
        return _failure(inputs, "PRODUCER_FAILED", f"UPSTREAM:{exc.code}", 2)
    except Exception as exc:  # Aider acquisition errors carry upstream text; never echo it.
        return _failure(inputs, "PRODUCER_FAILED", f"AIDER_ACQUISITION:{type(exc).__name__}", 2)

    active_exact: dict[str, set[str]] = {}
    vendor_by_key: dict[str, str] = {}
    for identity in state["identities"]:
        if identity["identity_status"] == "ACTIVE" and identity["model_key"]:
            active_exact.setdefault(identity["official_id"], set()).add(identity["model_key"])
            vendor_by_key[identity["model_key"]] = identity["vendor"]
    index, report = build_attachment_index(
        seed_model_record_paths=inputs.seed_model_record_paths,
        labels=[row["model"] for row in source.rows],
        active_exact_ids=active_exact,
        identity_vendor=vendor_by_key,
    )
    aider = normalize_rows(source, index)
    if validate_aider_polyglot_artifact(aider):
        return _failure(inputs, "PRODUCER_FAILED", "AIDER_ARTIFACT_INVALID", 2)

    labels_for_key = report.labels_for_key()
    records: list[dict[str, Any]] = []
    provenance: list[dict[str, Any]] = []
    for identity in sorted(rights.eligible.values(), key=lambda item: item["identity_id"]):
        record, item = materialize_identity(identity, bundle.sources[identity["source_id"]], fetched_at=inputs.fetched_at,
                                            aider_labels=labels_for_key.get(identity["model_key"], ()))
        records.append(record)
        provenance.append(item)

    pending_rights = sum(1 for item in state["pending_discoveries"] if item["reason_code"] == "PENDING_RIGHTS")
    withheld = len(rights.withheld) + pending_rights + len(state["suspended_identities"])
    sdk_status = {source_id: value["status"] for source_id, value in state["sources"].items()}
    try:
        projected, rights_summary = project_v3(
            seed=inputs.seed_plan, aider=aider, dynamic_records=records, dynamic_provenance=provenance,
            policies=bundle.sources, rights=rights, withheld_dynamic_identity_count=withheld, source_status=sdk_status,
        )
        reference = build_models_reference_v3(projected, inputs.fetched_at, inputs.generated_at, rights_summary)
    except ValueError as exc:
        code = getattr(exc, "code", type(exc).__name__)
        return _failure(inputs, "PRODUCER_FAILED", f"PUBLIC_V3:{code}", 2)

    forbidden = guard_forbidden(advance.engine.forbidden_raw, inputs.seed_registry.model_records, source)
    guard = DurableOutputGuard(forbidden)
    try:
        public_text = guard.dumps(reference) + "\n"
        public_summary = {
            "reference_version": reference["reference_version"],
            "candidate_content_digest": reference["candidate_content_digest"],
            "models_reference_sha256": "sha256:" + hashlib.sha256(public_text.encode("utf-8")).hexdigest(),
            "included_model_count": rights_summary["included_model_count"],
            "dynamic_included_model_count": rights_summary["dynamic_included_model_count"],
            "observation_count": rights_summary["included_observation_count"],
        }
        evidence = build_evidence(
            advance=advance, policies=bundle.sources,
            rights={"eligible_identity_ids": sorted(rights.eligible), "withheld_dynamic_identity_count": withheld,
                    "reverified_commits": rights.reverified},
            aider={**report.summary(), "source_sha256": source.source_sha256},
            public=public_summary,
        )
        digest = {
            "unresolved_aider_label_count": len(report.unresolved),
            "pending_discovery_count": len(state["pending_discoveries"]),
            "withheld_dynamic_identity_count": withheld,
            "deferred_historical_count": sum(value["deferred_historical_count"] for value in state["sources"].values()),
        }
        exceptions = build_exceptions(
            run=_run_meta(inputs.producer), continuity=advance.outcome, continuity_reason=advance.reason,
            engine_items=[item.to_dict() for item in advance.engine.exceptions],
            aider_disagreements=report.disagreements, aider_ambiguous=report.ambiguous, digest=digest,
        )
        texts = {
            "public": public_text,
            "state": guard.dumps(state, indent=2) + "\n",
            "evidence": guard.dumps(evidence, indent=2) + "\n",
            "exceptions": guard.dumps(exceptions, indent=2) + "\n",
        }
        summary = render_summary(exceptions, public=public_summary)
        guard.check_text(summary)
    except ConfidentialityViolation:
        return _failure(inputs, "PRODUCER_FAILED", "CONFIDENTIALITY_VIOLATION", 2)
    return ProducerResult(exit_code=0, continuity=advance.outcome, reason=advance.reason, texts=texts,
                          summary=summary, forbidden_count=guard.forbidden_count)


def write_outputs(result: ProducerResult, output_root: Path, *, step_summary: Path | None = None) -> None:
    """Write only the outputs a result carries; each into its own dedicated directory."""

    output_root.mkdir(parents=True, exist_ok=True)
    for kind, text in result.texts.items():
        directory = output_root / kind
        directory.mkdir(parents=True, exist_ok=True)
        leftovers = [path.name for path in directory.iterdir()]
        if leftovers:
            raise ProducerError("OUTPUT_DIRECTORY_NOT_EMPTY")
        (directory / OUTPUT_LAYOUT[kind]).write_text(text, encoding="utf-8", newline="\n")
    if step_summary is not None and result.summary:
        with step_summary.open("a", encoding="utf-8") as handle:
            handle.write(result.summary)


def git_object(project_root: Path, path: str) -> tuple[str, str] | None:
    try:
        sha = subprocess.run(["git", "-C", str(project_root), "rev-parse", f"HEAD:{path}"], check=True,
                             capture_output=True, text=True).stdout.strip()
        kind = subprocess.run(["git", "-C", str(project_root), "cat-file", "-t", sha], check=True,
                              capture_output=True, text=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None
    return kind, sha


def self_trust_check(project_root: Path, manifest: Mapping[str, Any]) -> str:
    """Production only: the running checkout must be exactly the pinned producer."""

    for item in manifest["trusted_objects"]:
        if git_object(project_root, item["path"]) != (item["type"], item["sha"]):
            raise ProducerError("PRODUCER_TRUST_SELF_CHECK_FAILED")
    workflow = git_object(project_root, manifest["workflow_path"])
    if workflow is None or workflow[0] != "blob" or workflow[1] not in {p["workflow_blob_sha"] for p in manifest["workflow_profiles"]}:
        raise ProducerError("PRODUCER_WORKFLOW_SELF_CHECK_FAILED")
    return workflow[1]


def load_trust_manifest(path: Path) -> dict[str, Any]:
    if path.is_symlink() or not path.is_file():
        raise ProducerError("TRUST_MANIFEST_MISSING")
    value = json.loads(path.read_text(encoding="utf-8"))
    expected = {"schema_version", "trust_id", "repository", "workflow_path", "branch", "trusted_objects", "workflow_profiles"}
    if not isinstance(value, dict) or set(value) != expected or value["schema_version"] != "1.0.0":
        raise ProducerError("TRUST_MANIFEST_INVALID")
    return value
