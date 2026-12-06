"""Source-level public rights evaluation for auto-onboarded identities.

Rights are recomputed on every run from (a) the Git-bound, ratified source
policy and (b) immutable upstream evidence re-fetched and re-hashed now. The
dynamic state only points at evidence; nothing it contains can authorize a
right. Seed rights (per-provenance projection grants) are unaffected and are
evaluated by the existing, frozen V2 rights modules.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

from src.auto_onboard.license_evidence import APPROVED_VERDICTS, license_verdict
from src.auto_onboard.sdk_parser import SdkParseError, parse_model_ids
from src.auto_onboard.upstream import UpstreamClient, sha256_digest
from src.public_data_policy import RESTRICTED_SOURCE_IDS, UNRESOLVED_RIGHTS_REFS

ELIGIBLE = "ELIGIBLE"
ALLOWED_DYNAMIC_SURFACE_CLASSES = frozenset({"model-metadata", "model-surface-metadata"})


class RightsDenied(ValueError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass
class RightsResult:
    eligible: dict[str, Mapping[str, Any]] = field(default_factory=dict)  # identity_id -> identity
    withheld: dict[str, str] = field(default_factory=dict)  # identity_id -> reason code
    reverified: list[dict[str, str]] = field(default_factory=list)

    def eligible_by_key(self) -> dict[str, Mapping[str, Any]]:
        return {identity["model_key"]: identity for identity in self.eligible.values()}


def _reverify_commit(policy: Mapping[str, Any], client: UpstreamClient, evidence: Mapping[str, Any], official_id: str) -> str:
    repository = policy["repository"]
    owner, name = repository["owner"], repository["name"]
    approved = policy["approved_path"]
    enumeration = client.file_at(owner, name, evidence["commit"], approved["path"])
    if enumeration is None or enumeration.blob_sha != evidence["path_blob_sha"]:
        return "EVIDENCE_UNVERIFIABLE"
    if evidence.get("path_content_sha256") and sha256_digest(enumeration.data) != evidence["path_content_sha256"]:
        return "EVIDENCE_UNVERIFIABLE"
    try:
        ids = parse_model_ids(enumeration.data, contract=approved["parser_contract"], symbol=approved["symbol"],
                              max_bytes=approved["max_bytes"], max_ids=approved["max_ids"])
    except SdkParseError:
        return "EVIDENCE_PARSER_CONTRACT_MISMATCH"
    if official_id not in ids:
        return "EVIDENCE_IDENTIFIER_ABSENT"
    license_object = client.file_at(owner, name, evidence["commit"], policy["license_policy"]["license_path"])
    if license_object is None or license_object.blob_sha != evidence["license_blob_sha"]:
        return "LICENSE_EVIDENCE_UNVERIFIABLE"
    if license_verdict(license_object.data, license_object.blob_sha, policy["license_policy"]) not in APPROVED_VERDICTS:
        return "LICENSE_UNAPPROVED"
    return ELIGIBLE


def evaluate_rights(
    identities: list[Mapping[str, Any]],
    policies: Mapping[str, Mapping[str, Any]],
    clients: Mapping[str, UpstreamClient],
) -> RightsResult:
    """Evaluate every ACTIVE AUTO_CREATED identity. UpstreamError propagates (fail closed)."""

    result = RightsResult()
    cache: dict[tuple[str, str, str], str] = {}
    for identity in identities:
        if identity["binding"] != "AUTO_CREATED" or identity["identity_status"] != "ACTIVE" or not identity["model_key"]:
            continue
        identity_id = identity["identity_id"]
        policy = policies.get(identity["source_id"])
        if policy is None or policy["source_id"] in RESTRICTED_SOURCE_IDS:
            result.withheld[identity_id] = "SOURCE_NOT_RATIFIED"
            continue
        if policy["status"] == "REVOKED":
            result.withheld[identity_id] = "SOURCE_POLICY_REVOKED"
            continue
        if not policy["rights"]["automatic_new_model_eligibility"]:
            result.withheld[identity_id] = "AUTOMATIC_ELIGIBILITY_DISABLED"
            continue
        if policy["rights"]["rights_ref"] in UNRESOLVED_RIGHTS_REFS or policy["rights"]["classification"] != "PUBLIC_PERMISSIVE":
            result.withheld[identity_id] = "SOURCE_RIGHTS_NOT_PERMISSIVE"
            continue
        evidence = identity["first_seen"]
        key = (policy["source_id"], evidence["commit"], identity["official_id"])
        if key not in cache:
            cache[key] = _reverify_commit(policy, clients[policy["source_id"]], evidence, identity["official_id"])
            result.reverified.append({"source_id": policy["source_id"], "commit": evidence["commit"], "verdict": cache[key]})
        verdict = cache[key]
        if verdict == ELIGIBLE:
            result.eligible[identity_id] = identity
        else:
            result.withheld[identity_id] = verdict
    result.reverified.sort(key=lambda item: (item["source_id"], item["commit"], item["verdict"]))
    deduped = []
    for item in result.reverified:
        if not deduped or deduped[-1] != item:
            deduped.append(item)
    result.reverified = deduped
    return result


def authorize_dynamic_provenance(
    provenance: Mapping[str, Any],
    surface_class: str,
    *,
    policies: Mapping[str, Mapping[str, Any]],
    rights: RightsResult,
) -> str:
    """Authorize one generated provenance record for one public surface class.

    The provenance record is only compared against Git policy and the identity's
    re-verified evidence; its own ``rights_ref`` never grants anything.
    """

    source_id = provenance.get("source_id")
    policy = policies.get(source_id) if isinstance(source_id, str) else None
    if policy is None or source_id in RESTRICTED_SOURCE_IDS:
        raise RightsDenied("DYNAMIC_SOURCE_NOT_RATIFIED")
    if surface_class not in ALLOWED_DYNAMIC_SURFACE_CLASSES or surface_class not in policy["rights"]["allowed_surface_classes"]:
        raise RightsDenied("DYNAMIC_SURFACE_CLASS_NOT_ALLOWED")
    if provenance.get("rights_ref") != policy["rights"]["rights_ref"]:
        raise RightsDenied("DYNAMIC_RIGHTS_REF_MISMATCH")
    if provenance.get("acquisition") != "INGESTED" or provenance.get("source_tier") != 1:
        raise RightsDenied("DYNAMIC_ACQUISITION_MISMATCH")
    identity = rights.eligible_by_key().get(provenance.get("resolved_to"))
    if identity is None or identity["source_id"] != source_id:
        raise RightsDenied("DYNAMIC_IDENTITY_NOT_ELIGIBLE")
    evidence = identity["first_seen"]
    if (
        provenance.get("source_identity_seen") != identity["official_id"]
        or provenance.get("source_snapshot_id") != evidence["commit"]
        or provenance.get("payload_sha256") != evidence["path_content_sha256"]
    ):
        raise RightsDenied("DYNAMIC_EVIDENCE_MISMATCH")
    return policy["rights"]["classification"]
