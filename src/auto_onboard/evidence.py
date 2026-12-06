"""Per-run onboarding evidence (rights-safe; also the recovery witness).

Evidence records immutable upstream object identities (commits, blob SHAs),
verdicts, counts and digests. It never lists unratified identifiers: pending
discoveries appear only as counts and opaque digests via the state.
"""

from __future__ import annotations

from typing import Any, Mapping

from src.auto_onboard.discovery import SourceDiscovery
from src.auto_onboard.onboard import AdvanceResult
from src.auto_onboard.state import EVIDENCE_SCHEMA, StateError
from src.contract_validation import LocalSchemaValidator


def _source_evidence(policy: Mapping[str, Any], state_source: Mapping[str, Any], discovery: SourceDiscovery | None) -> dict[str, Any]:
    units = []
    if discovery is not None:
        for unit in discovery.units:
            units.append({
                "commit": unit.commit,
                "role": unit.role,
                "path_blob_sha": unit.path_blob_sha,
                "license_blob_sha": unit.license_blob_sha,
                "license_verdict": unit.license_verdict,
                "drift_code": unit.drift_code,
                "rights_cleared": unit.rights_cleared,
                "id_count": len(unit.ids),
            })
    return {
        "policy_id": policy["policy_id"],
        "repository_id": policy["repository"]["repository_id"],
        "baseline_commit": policy["baseline"]["repository_commit"],
        "boundary_path_commit": discovery.boundary_path_commit if discovery is not None else None,
        "cursor_path_commit": state_source["cursor_path_commit"],
        "head_commit": state_source["head_commit"],
        "status": state_source["status"],
        "status_code": discovery.status_code if discovery is not None else "SOURCE_NOT_DISCOVERED",
        "units": units,
        "deferred_historical_count": state_source["deferred_historical_count"],
    }


def build_evidence(
    *,
    advance: AdvanceResult,
    policies: Mapping[str, Mapping[str, Any]],
    rights: Mapping[str, Any],
    aider: Mapping[str, Any],
    public: Mapping[str, Any] | None,
) -> dict[str, Any]:
    state = advance.state
    evidence = {
        "schema_version": "1.0.0",
        "evidence_kind": "ami-onboarding-evidence",
        "bootstrap_generation": state["bootstrap_generation"],
        "continuity": state["continuity"],
        "continuity_reason": advance.reason,
        "producer": dict(state["producer"]),
        "inputs": dict(state["inputs"]),
        "sources": {
            source_id: _source_evidence(policies[source_id], state["sources"][source_id], advance.discoveries.get(source_id))
            for source_id in sorted(policies)
        },
        "identity_set_digest": state["identity_set_digest"],
        "state_digest": state["state_digest"],
        "accounting": dict(state["accounting"]),
        "rights": dict(rights),
        "aider": dict(aider),
        "public": dict(public) if public is not None else None,
    }
    findings = LocalSchemaValidator().validate(evidence, EVIDENCE_SCHEMA)
    if findings:
        raise StateError("EVIDENCE_SCHEMA_INVALID")
    return evidence


def empty_rights() -> dict[str, Any]:
    return {"eligible_identity_ids": [], "withheld_dynamic_identity_count": 0, "reverified_commits": []}


def empty_aider() -> dict[str, Any]:
    return {"curated_attach_count": 0, "exact_attach_count": 0, "unresolved_label_count": 0,
            "ambiguous_label_count": 0, "alias_disagreement_count": 0, "source_sha256": None}
