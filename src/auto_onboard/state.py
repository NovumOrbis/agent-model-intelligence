"""Rights-safe dynamic canonical state: construction, digests and verification.

State is memory, never authority. It carries rights-cleared identities with
their immutable first-seen evidence, opaque pending discoveries, per-source
cursors and accounting. It never carries rights, policy, parser definitions,
catch-up lists, baselines, aliases, family or open-weight facts; the schema
forbids them (``additionalProperties: false``).
"""

from __future__ import annotations

import copy
import hashlib
from typing import Any, Iterable, Mapping

from src.auto_onboard.identity import EngineResult, IdentityConflict
from src.contract_validation import LocalSchemaValidator, strict_json_dumps

STATE_SCHEMA = "dynamic_state.schema.json"
EVIDENCE_SCHEMA = "onboarding_evidence.schema.json"
STATE_KIND = "ami-dynamic-canonical-state"


class StateError(ValueError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _digest(value: Any) -> str:
    encoded = strict_json_dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def identity_set_digest(identities: Iterable[Mapping[str, Any]], suspended: Iterable[Mapping[str, Any]]) -> str:
    """Membership plus immutable first-seen evidence; independent of status and run metadata."""

    members = sorted(
        (
            {
                "identity_id": item["identity_id"],
                "commit": item["first_seen"]["commit"],
                "path_blob_sha": item["first_seen"]["path_blob_sha"],
                "license_blob_sha": item["first_seen"]["license_blob_sha"],
            }
            for item in identities
        ),
        key=lambda item: item["identity_id"],
    )
    return _digest({"identities": members, "suspended": sorted(item["opaque_identity_digest"] for item in suspended)})


def state_digest(state: Mapping[str, Any]) -> str:
    material = {key: value for key, value in state.items() if key not in {"producer", "inputs", "continuity", "state_digest"}}
    return _digest(material)


def build_state(
    *,
    engine: EngineResult,
    policies: Mapping[str, Mapping[str, Any]],
    bootstrap_generation: str,
    continuity: str,
    producer: Mapping[str, Any],
    previous_ref: Mapping[str, Any] | None,
    witness_ref: Mapping[str, Any] | None,
    policy_digests: Mapping[str, str],
    previous_sources: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    sources: dict[str, Any] = {}
    for source_id, policy in sorted(policies.items()):
        cursor = engine.cursors.get(source_id, {})
        prior = (previous_sources or {}).get(source_id, {})
        sources[source_id] = {
            "policy_id": policy["policy_id"],
            "policy_version": policy["policy_version"],
            "repository_id": policy["repository"]["repository_id"],
            "baseline_commit": policy["baseline"]["repository_commit"],
            "cursor_path_commit": cursor.get("last_path_commit", prior.get("cursor_path_commit")),
            "head_commit": cursor.get("head", prior.get("head_commit")),
            "status": engine.source_status.get(source_id, "failed"),
            "deferred_historical_count": engine.deferred_counts.get(source_id, prior.get("deferred_historical_count", 0)),
        }
    identities = [copy.deepcopy(item) for item in engine.identities]
    pending = [copy.deepcopy(item) for item in engine.pending]
    suspended = [copy.deepcopy(item) for item in engine.suspended]
    state: dict[str, Any] = {
        "schema_version": "1.0.0",
        "state_kind": STATE_KIND,
        "bootstrap_generation": bootstrap_generation,
        "continuity": continuity,
        "producer": dict(producer),
        "inputs": {
            "previous_state": dict(previous_ref) if previous_ref else None,
            "witness": dict(witness_ref) if witness_ref else None,
            "policy_digests": dict(sorted(policy_digests.items())),
        },
        "sources": sources,
        "identities": identities,
        "pending_discoveries": pending,
        "suspended_identities": suspended,
        "accounting": {
            "cleared_identity_count": len(identities),
            "pending_discovery_count": len(pending),
            "suspended_identity_count": len(suspended),
            "accepted_identity_total": len(identities) + len(suspended),
        },
        "identity_set_digest": identity_set_digest(identities, suspended),
    }
    state["state_digest"] = state_digest(state)
    validate_state(state)
    return state


def validate_state(state: Mapping[str, Any]) -> None:
    findings = LocalSchemaValidator().validate(state, STATE_SCHEMA)
    if findings:
        raise StateError("STATE_SCHEMA_INVALID")
    if state["identity_set_digest"] != identity_set_digest(state["identities"], state["suspended_identities"]):
        raise StateError("STATE_IDENTITY_DIGEST_MISMATCH")
    if state["state_digest"] != state_digest(state):
        raise StateError("STATE_DIGEST_MISMATCH")
    ids = [item["identity_id"] for item in state["identities"]]
    if len(ids) != len(set(ids)):
        raise StateError("STATE_DUPLICATE_IDENTITY")
    accounting = state["accounting"]
    if (
        accounting["cleared_identity_count"] != len(state["identities"])
        or accounting["pending_discovery_count"] != len(state["pending_discoveries"])
        or accounting["suspended_identity_count"] != len(state["suspended_identities"])
        or accounting["accepted_identity_total"] != len(state["identities"]) + len(state["suspended_identities"])
    ):
        raise StateError("STATE_ACCOUNTING_MISMATCH")
    for item in state["identities"]:
        if item["identity_id"] != f"{item['source_id']}:{item['identity_id'].split(':')[1]}:{item['official_id']}":
            raise StateError("STATE_IDENTITY_ID_MALFORMED")
        if item["identity_status"] == "ACTIVE" and not item["model_key"]:
            raise StateError("STATE_ACTIVE_WITHOUT_KEY")


def verify_loaded_state(
    state: Any,
    *,
    run_id: int,
    head_sha: str,
    bootstrap_generation: str,
) -> dict[str, Any]:
    """Verify a previous state payload read from a trust-verified run artifact."""

    if not isinstance(state, dict):
        raise StateError("STATE_NOT_OBJECT")
    validate_state(state)
    producer = state["producer"]
    if producer["run_id"] != run_id or producer["head_sha"] != head_sha:
        raise StateError("STATE_PRODUCER_MISMATCH")
    if state["bootstrap_generation"] != bootstrap_generation:
        raise StateError("STATE_GENERATION_MISMATCH")
    return state


def verify_loaded_evidence(
    evidence: Any,
    *,
    run_id: int,
    head_sha: str,
    bootstrap_generation: str,
) -> dict[str, Any]:
    if not isinstance(evidence, dict):
        raise StateError("EVIDENCE_NOT_OBJECT")
    if LocalSchemaValidator().validate(evidence, EVIDENCE_SCHEMA):
        raise StateError("EVIDENCE_SCHEMA_INVALID")
    producer = evidence["producer"]
    if producer["run_id"] != run_id or producer["head_sha"] != head_sha:
        raise StateError("EVIDENCE_PRODUCER_MISMATCH")
    if evidence["bootstrap_generation"] != bootstrap_generation:
        raise StateError("EVIDENCE_GENERATION_MISMATCH")
    return evidence


def check_monotonic(previous: Mapping[str, Any] | None, following: Mapping[str, Any]) -> None:
    """A successful transition may never lose an accepted identity."""

    if previous is None:
        return
    next_ids = {item["identity_id"] for item in following["identities"]}
    next_suspended = {item["opaque_identity_digest"] for item in following["suspended_identities"]}
    previous_suspended = {item["opaque_identity_digest"] for item in previous["suspended_identities"]}
    if not previous_suspended <= next_suspended:
        raise IdentityConflict("MONOTONICITY_SUSPENDED_LOST")
    from src.auto_onboard.guard import opaque_identity_digest

    for item in previous["identities"]:
        if item["identity_id"] in next_ids:
            continue
        if opaque_identity_digest(item["source_policy_id"], item["official_id"]) in next_suspended:
            continue
        raise IdentityConflict("MONOTONICITY_IDENTITY_LOST")
    if following["accounting"]["accepted_identity_total"] < previous["accounting"]["accepted_identity_total"]:
        raise IdentityConflict("MONOTONICITY_TOTAL_DECREASED")
    for item in previous["identities"]:
        if item["identity_status"] != "ACTIVE" or not item["model_key"]:
            continue
        match = next((candidate for candidate in following["identities"] if candidate["identity_id"] == item["identity_id"]), None)
        if match is not None and match["model_key"] not in (None, item["model_key"]):
            raise IdentityConflict("MONOTONICITY_KEY_CHANGED")
