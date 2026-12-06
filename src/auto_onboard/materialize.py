"""ModelRecord 1.3.0 and Provenance materialization for rights-cleared identities.

Every field is either a Git-bound source-policy constant or the exact official
identifier observed in authoritative upstream evidence. Nothing is inferred:
``family`` and ``open_weights`` are null (NOT ESTABLISHED), availability is
``unknown``, and pricing, context window, lifecycle, release and declared
capabilities are absent.
"""

from __future__ import annotations

import hashlib
from typing import Any, Mapping

from src.auto_onboard.sdk_parser import contract_fingerprint
from src.contract_validation import LocalSchemaValidator

MODEL_RECORD_VERSION = "1.3.0"
PROVENANCE_VERSION = "1.2.0"
SURFACE_VERSION = "1.2.0"
ADAPTER_VERSION = "ami-auto-onboard-1.0.0"
AIDER_SOURCE_ID = "aider-polyglot"
SURFACE_NOTE = (
    "Auto-onboarded from a ratified authoritative SDK enumeration. Only the exact identifier, vendor and "
    "vendor API surface identity are asserted; availability, pricing, context, lifecycle, family and "
    "open-weight status are not established."
)


class MaterializationError(ValueError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def generated_provenance_ref(policy: Mapping[str, Any], official_id: str) -> str:
    material = "|".join(("ao1", policy["source_id"], policy["identity"]["identity_scope"], official_id, "surface"))
    return f"prov-ao1-{policy['source_id']}-" + hashlib.sha256(material.encode("utf-8")).hexdigest()[:24]


def materialize_identity(
    identity: Mapping[str, Any],
    policy: Mapping[str, Any],
    *,
    fetched_at: str,
    aider_labels: tuple[str, ...] = (),
) -> tuple[dict[str, Any], dict[str, Any]]:
    if identity["binding"] != "AUTO_CREATED" or identity["identity_status"] != "ACTIVE" or not identity["model_key"]:
        raise MaterializationError("MATERIALIZE_REQUIRES_ACTIVE_AUTO_IDENTITY")
    if identity["source_id"] != policy["source_id"]:
        raise MaterializationError("MATERIALIZE_POLICY_MISMATCH")
    official_id = identity["official_id"]
    evidence = identity["first_seen"]
    repository = policy["repository"]
    approved = policy["approved_path"]
    ref = generated_provenance_ref(policy, official_id)
    aliases = [{"source": policy["source_id"], "id": official_id, "mapping_basis": "exact_id", "confidence": "HIGH"}]
    aliases.extend(
        {"source": AIDER_SOURCE_ID, "id": label, "mapping_basis": "exact_id", "confidence": "HIGH"}
        for label in sorted(set(aider_labels))
    )
    record = {
        "schema_version": MODEL_RECORD_VERSION,
        "model_key": identity["model_key"],
        "display_name": official_id,
        "vendor": policy["vendor"]["name"],
        "family": None,
        "record_state": "DISCOVERED",
        "aliases": sorted(aliases, key=lambda item: (item["source"], item["id"])),
        "surfaces": [{
            "schema_version": SURFACE_VERSION,
            "surface_kind": policy["identity"]["surface"]["surface_kind"],
            "surface": policy["identity"]["surface"]["surface"],
            "surface_id": official_id,
            "label": None,
            "availability": "unknown",
            "serving_route": None,
            "pricing": None,
            "context_tokens": None,
            "lifecycle": [],
            "provenance_ref": ref,
            "note": SURFACE_NOTE,
        }],
        "open_weights": None,
        "weight_view": None,
    }
    provenance = {
        "schema_version": PROVENANCE_VERSION,
        "provenance_ref": ref,
        "source_id": policy["source_id"],
        "source_tier": 1,
        "endpoint": f"https://github.com/{repository['owner']}/{repository['name']}/blob/{evidence['commit']}/{approved['path']}",
        "as_of": None,
        "fetched_at": fetched_at,
        "acquisition": "INGESTED",
        "source_identity_seen": official_id,
        "resolved_to": identity["model_key"],
        "mapping_basis": "exact_id",
        "attribution": (
            f"Authoritative SDK enumeration {repository['owner']}/{repository['name']} "
            f"(repository_id {repository['repository_id']}), path {approved['path']} "
            f"blob {evidence['path_blob_sha']} at commit {evidence['commit']}; LICENSE blob {evidence['license_blob_sha']} "
            f"({policy['license_policy']['license_id']}); source policy {policy['policy_id']}@{policy['policy_version']}."
        ),
        "rights_ref": policy["rights"]["rights_ref"],
        "payload_sha256": evidence["path_content_sha256"],
        "adapter_version": ADAPTER_VERSION,
        "source_schema_fingerprint": contract_fingerprint(approved["parser_contract"], approved["symbol"]),
        "source_snapshot_id": evidence["commit"],
    }
    validator = LocalSchemaValidator()
    if validator.validate(record, "model_record_v1_3.schema.json"):
        raise MaterializationError("MATERIALIZED_RECORD_INVALID")
    if validator.validate(provenance, "provenance.schema.json"):
        raise MaterializationError("MATERIALIZED_PROVENANCE_INVALID")
    return record, provenance
