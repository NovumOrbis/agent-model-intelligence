"""Deterministic identity engine for authoritative SDK discoveries.

Classification (HD-4, content-based, never timestamp-based)::

    seed vendor_api surface_id exact, same vendor   -> SEED_IDENTITY (SEED_BOUND)
    in historical_id_set and in frozen catch-up     -> REVIEWED_CATCHUP_IDENTITY
    in historical_id_set, not in catch-up           -> DEFERRED_HISTORICAL (count only)
    not in historical_id_set                        -> FUTURE_POST_BASELINE_IDENTITY

Identity is exact: no normalization, no display-name, prefix, suffix, family or
fuzzy logic. Seed records always win. Keys are ``namespace/official_id`` and are
never renamed. Identifiers whose facts are not rights-cleared never become raw
identities: they are recorded only as opaque pending discoveries.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping

from src.auto_onboard.discovery import ROLE_NEW, STATUS_OK, SourceDiscovery, UnitEvidence
from src.auto_onboard.guard import opaque_evidence_digest, opaque_identity_digest
from src.auto_onboard.sdk_parser import id_grammar_ok

CLASS_SEED = "SEED_IDENTITY"
CLASS_CATCHUP = "REVIEWED_CATCHUP_IDENTITY"
CLASS_FUTURE = "FUTURE_POST_BASELINE_IDENTITY"

BINDING_SEED = "SEED_BOUND"
BINDING_AUTO = "AUTO_CREATED"
BINDING_EXCEPTION = "EXCEPTION_BOUND"

STATUS_ACTIVE = "ACTIVE"
STATUS_PENDING = "PENDING_IDENTITY"
STATUS_REJECTED = "REJECTED"


class IdentityConflict(Exception):
    """Contradictory identity bindings: continuity outcome STATE_CONFLICT."""

    code = "STATE_CONFLICT"

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass
class EngineException:
    code: str
    source_id: str
    subject_kind: str  # RAW_CLEARED | OPAQUE | NONE
    subject: str | None

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "source_id": self.source_id, "subject_kind": self.subject_kind, "subject": self.subject}


@dataclass
class EngineResult:
    identities: list[dict[str, Any]]
    pending: list[dict[str, Any]]
    suspended: list[dict[str, Any]]
    deferred_counts: dict[str, int]
    exceptions: list[EngineException]
    forbidden_raw: set[str]
    cursors: dict[str, dict[str, Any]]
    source_status: dict[str, str]
    human_recovery_digests: list[str] = field(default_factory=list)

    def active_exact_ids(self) -> dict[str, set[str]]:
        """official_id -> model keys of every ACTIVE rights-cleared authoritative identity."""

        mapping: dict[str, set[str]] = {}
        for identity in self.identities:
            if identity["identity_status"] == STATUS_ACTIVE and identity["model_key"]:
                mapping.setdefault(identity["official_id"], set()).add(identity["model_key"])
        return mapping


def seed_surface_index(seed_records: Iterable[Mapping[str, Any]]) -> dict[str, dict[str, set[str]]]:
    """vendor -> vendor_api surface_id -> seed model keys (exact strings only)."""

    index: dict[str, dict[str, set[str]]] = {}
    for record in seed_records:
        for surface in record.get("surfaces", []):
            if surface.get("surface_kind") == "vendor_api" and isinstance(surface.get("surface_id"), str):
                index.setdefault(record["vendor"], {}).setdefault(surface["surface_id"], set()).add(record["model_key"])
    return index


def identity_id(policy: Mapping[str, Any], official_id: str) -> str:
    return f"{policy['source_id']}:{policy['identity']['identity_scope']}:{official_id}"


def _pending_entry(policy: Mapping[str, Any], raw_id: str, reason_code: str, detail: str, unit: UnitEvidence) -> dict[str, Any]:
    return {
        "source_id": policy["source_id"],
        "source_policy_id": policy["policy_id"],
        "opaque_identity_digest": opaque_identity_digest(policy["policy_id"], raw_id),
        "reason_code": reason_code,
        "reason_detail": detail,
        "evidence_digest": opaque_evidence_digest(
            policy["policy_id"], unit.commit, unit.path_blob_sha or "0" * 40, unit.license_blob_sha or "0" * 40
        ),
    }


def _seen(unit: UnitEvidence) -> dict[str, Any]:
    return {
        "commit": unit.commit,
        "path_blob_sha": unit.path_blob_sha,
        "path_content_sha256": unit.path_content_sha256,
        "license_blob_sha": unit.license_blob_sha,
    }


class _Decider:
    def __init__(self, policy, seed_index, seed_keys, catchup_ids, exception_for):
        self.policy = policy
        self.vendor_index = seed_index.get(policy["vendor"]["name"], {})
        self.seed_keys = seed_keys
        self.catchup_ids = catchup_ids
        self.historical = frozenset(policy["baseline"]["historical_id_set"])
        self.exception_for = exception_for

    def classify(self, official_id: str) -> str | None:
        """Return the class, or None for DEFERRED_HISTORICAL."""

        if len(self.vendor_index.get(official_id, ())) >= 1:
            return CLASS_SEED
        if official_id in self.historical:
            return CLASS_CATCHUP if official_id in self.catchup_ids else None
        return CLASS_FUTURE

    def decide(self, official_id: str, klass: str, *, burst: bool) -> tuple[str, str, str | None, str | None]:
        """Return (binding, identity_status, model_key, status_reason)."""

        if klass == CLASS_SEED:
            keys = self.vendor_index.get(official_id, set())
            if len(keys) == 1:
                return BINDING_SEED, STATUS_ACTIVE, next(iter(keys)), None
            return BINDING_SEED, STATUS_PENDING, None, "AMBIGUOUS_SEED"
        exception = self.exception_for(self.policy["policy_id"], official_id)
        if exception is not None and exception["action"] == "REJECT":
            return BINDING_AUTO, STATUS_REJECTED, None, "EXCEPTION_REJECT"
        if exception is not None and exception["action"] == "BIND_TO_EXISTING_KEY":
            return BINDING_EXCEPTION, STATUS_ACTIVE, exception["target_model_key"], None
        if burst and not (exception is not None and exception["action"] == "ACCEPT_BURST"):
            return BINDING_AUTO, STATUS_PENDING, None, "BURST_LIMIT"
        key = f"{self.policy['vendor']['key_namespace']}/{official_id}"
        if key in self.seed_keys:
            return BINDING_AUTO, STATUS_PENDING, None, "KEY_COLLISION"
        return BINDING_AUTO, STATUS_ACTIVE, key, None


def run_identity_engine(
    *,
    policies: Mapping[str, Mapping[str, Any]],
    catchup_ids: Mapping[str, frozenset[str]],
    exception_for,
    seed_records: Iterable[Mapping[str, Any]],
    previous_identities: Iterable[Mapping[str, Any]] = (),
    previous_pending: Iterable[Mapping[str, Any]] = (),
    previous_suspended: Iterable[Mapping[str, Any]] = (),
    discoveries: Mapping[str, SourceDiscovery],
    previous_cursors: Mapping[str, Mapping[str, Any]] | None = None,
) -> EngineResult:
    seed_list = list(seed_records)
    seed_index = seed_surface_index(seed_list)
    seed_keys = frozenset(record["model_key"] for record in seed_list)
    identities: dict[str, dict[str, Any]] = {item["identity_id"]: dict(item) for item in previous_identities}
    suspended: dict[str, dict[str, Any]] = {item["opaque_identity_digest"]: dict(item) for item in previous_suspended}
    prev_pending = [dict(item) for item in previous_pending]
    pending: dict[str, dict[str, Any]] = {}
    exceptions: list[EngineException] = []
    forbidden_by_digest: dict[str, set[str]] = {}
    revoked_forbidden: set[str] = set()
    deferred_counts: dict[str, int] = {}
    cursors: dict[str, dict[str, Any]] = {key: dict(value) for key, value in (previous_cursors or {}).items()}
    source_status: dict[str, str] = {}
    cleared_digests: set[str] = set()

    for source_id in sorted(policies):
        policy = policies[source_id]
        decider = _Decider(policy, seed_index, seed_keys, catchup_ids.get(policy["policy_id"], frozenset()), exception_for)
        source_identities = [item for item in identities.values() if item["source_id"] == source_id]

        if policy["status"] == "REVOKED":
            for item in source_identities:
                digest = opaque_identity_digest(policy["policy_id"], item["official_id"])
                suspended[digest] = {"source_id": source_id, "source_policy_id": policy["policy_id"],
                                     "opaque_identity_digest": digest, "reason_code": "POLICY_REVOKED"}
                revoked_forbidden.add(item["official_id"])
                if item.get("model_key"):
                    revoked_forbidden.add(item["model_key"])
                del identities[item["identity_id"]]
            source_status[source_id] = "failed"
            exceptions.append(EngineException("RIGHTS_POLICY_INVALIDATED", source_id, "NONE", None))
            for item in prev_pending:
                if item["source_id"] == source_id:
                    pending[item["opaque_identity_digest"]] = item
            continue

        discovery = discoveries.get(source_id)
        if discovery is None or discovery.status != STATUS_OK:
            code = discovery.status_code if discovery is not None else "SOURCE_NOT_DISCOVERED"
            source_status[source_id] = "failed" if discovery is None or discovery.status != "suspended" else "partial"
            exceptions.append(EngineException(
                "SOURCE_SUSPENDED" if discovery is not None and discovery.status == "suspended" else "AUTHORITATIVE_SOURCE_FAILURE",
                source_id, "NONE", code,
            ))
            for item in prev_pending:
                if item["source_id"] == source_id:
                    pending[item["opaque_identity_digest"]] = item
            continue

        source_status[source_id] = "ok"
        deferred: set[str] = set()
        previous_unit_ids: set[str] | None = None
        latest_parsed: UnitEvidence | None = None
        drift_codes: set[str] = set()
        license_codes: set[str] = set()
        for unit in discovery.units:
            if not unit.parsed:
                drift_codes.add(unit.drift_code or "SOURCE_SCHEMA_DRIFT")
                continue
            latest_parsed = unit
            if not unit.rights_cleared:
                license_codes.add("LICENSE_MISSING" if unit.license_verdict == "MISSING" else "LICENSE_UNAPPROVED")
            new_candidates: set[str] = set()
            if unit.role == ROLE_NEW and previous_unit_ids is not None:
                for value in set(unit.ids) - previous_unit_ids:
                    if identity_id(policy, value) in identities:
                        continue
                    if id_grammar_ok(value) and decider.classify(value) in {CLASS_CATCHUP, CLASS_FUTURE}:
                        new_candidates.add(value)
            burst = len(new_candidates) > policy["identity"]["max_new_ids_per_upstream_commit"]
            for value in unit.ids:
                key_id = identity_id(policy, value)
                if not unit.rights_cleared:
                    if key_id in identities:
                        continue  # already cleared under earlier approved evidence
                    if id_grammar_ok(value) and value in decider.historical and value not in decider.catchup_ids \
                            and not decider.vendor_index.get(value):
                        # Pinned historical identifiers were rights-cleared at the baseline;
                        # they stay DEFERRED_HISTORICAL (count only), never pending.
                        deferred.add(value)
                        continue
                    detail = "LICENSE_MISSING" if unit.license_verdict == "MISSING" else "LICENSE_UNAPPROVED"
                    entry = _pending_entry(policy, value, "PENDING_RIGHTS", detail, unit)
                    pending[entry["opaque_identity_digest"]] = entry
                    forbidden_by_digest.setdefault(entry["opaque_identity_digest"], set()).update(
                        {value, f"{policy['vendor']['key_namespace']}/{value}"}
                    )
                    continue
                if not id_grammar_ok(value):
                    entry = _pending_entry(policy, value, "INVALID_IDENTIFIER", "ID_GRAMMAR", unit)
                    pending[entry["opaque_identity_digest"]] = entry
                    forbidden_by_digest.setdefault(entry["opaque_identity_digest"], set()).add(value)
                    continue
                cleared_digests.add(opaque_identity_digest(policy["policy_id"], value))
                if key_id in identities:
                    identities[key_id]["latest_seen"] = {k: v for k, v in _seen(unit).items() if k != "path_content_sha256"}
                    continue
                klass = decider.classify(value)
                if klass is None:
                    deferred.add(value)
                    continue
                binding, status, model_key, reason = decider.decide(value, klass, burst=burst and value in new_candidates)
                identities[key_id] = {
                    "identity_id": key_id,
                    "source_id": source_id,
                    "source_policy_id": policy["policy_id"],
                    "official_id": value,
                    "vendor": policy["vendor"]["name"],
                    "class": klass,
                    "binding": binding,
                    "identity_status": status,
                    "status_reason": reason,
                    "model_key": model_key,
                    "first_seen": _seen(unit),
                    "latest_seen": {k: v for k, v in _seen(unit).items() if k != "path_content_sha256"},
                    "listed_at_cursor": True,
                }
            previous_unit_ids = set(unit.ids)

        # Re-evaluate every identity of this source against current Git policy and seed.
        for key_id, item in list(identities.items()):
            if item["source_id"] != source_id or item["binding"] == BINDING_SEED:
                continue
            burst_flag = item.get("status_reason") == "BURST_LIMIT"
            # Classification is always re-derived from Git-bound policy and seed; state
            # is memory only. A mismatch (e.g. a tampered or stale class) is withheld.
            derived = decider.classify(item["official_id"]) if id_grammar_ok(item["official_id"]) else None
            if derived != item["class"]:
                item.update(identity_status=STATUS_PENDING, model_key=None, status_reason="CLASSIFICATION_MISMATCH")
                continue
            binding, status, model_key, reason = decider.decide(item["official_id"], item["class"], burst=burst_flag)
            if item.get("model_key") and item["identity_status"] == STATUS_ACTIVE and model_key and model_key != item["model_key"]:
                raise IdentityConflict("ACTIVE_KEY_WOULD_CHANGE")
            item.update(binding=binding, identity_status=status, model_key=model_key, status_reason=reason)

        if latest_parsed is not None:
            listed = set(latest_parsed.ids)
            for item in identities.values():
                if item["source_id"] == source_id:
                    item["listed_at_cursor"] = item["official_id"] in listed
        deferred_counts[source_id] = len(deferred)
        cursors[source_id] = {
            "boundary_path_commit": discovery.boundary_path_commit,
            "last_path_commit": discovery.last_path_commit,
            "head": discovery.head,
        }
        for code in sorted(drift_codes):
            exceptions.append(EngineException("SOURCE_SCHEMA_DRIFT", source_id, "NONE", code))
        for code in sorted(license_codes):
            exceptions.append(EngineException("RIGHTS_POLICY_INVALIDATED", source_id, "NONE", code))

    # An identifier cleared anywhere in this run (or earlier) is no longer pending.
    for digest in cleared_digests:
        pending.pop(digest, None)
        forbidden_by_digest.pop(digest, None)
    cleared_raw = {item["official_id"] for item in identities.values()} | {
        item["model_key"] for item in identities.values() if item.get("model_key")
    }
    forbidden = {value for values in forbidden_by_digest.values() for value in values} | revoked_forbidden

    # Key uniqueness across all identities (different identity ids may not share a key
    # unless they are exception/seed bound to the same existing key on purpose).
    owners: dict[str, str] = {}
    for item in identities.values():
        key = item.get("model_key")
        if not key or item["binding"] != BINDING_AUTO or item["identity_status"] != STATUS_ACTIVE:
            continue
        if key in owners and owners[key] != item["identity_id"]:
            raise IdentityConflict("DUPLICATE_AUTO_KEY")
        owners[key] = item["identity_id"]

    for item in identities.values():
        if item["identity_status"] == STATUS_PENDING:
            exceptions.append(EngineException(
                {"KEY_COLLISION": "KEY_COLLISION", "AMBIGUOUS_SEED": "AMBIGUOUS_IDENTITY",
                 "BURST_LIMIT": "BURST_LIMIT", "CLASSIFICATION_MISMATCH": "IDENTITY_EXCEPTION"}.get(item["status_reason"] or "", "IDENTITY_EXCEPTION"),
                item["source_id"], "RAW_CLEARED", item["official_id"],
            ))
    for entry in pending.values():
        exceptions.append(EngineException(entry["reason_code"], entry["source_id"], "OPAQUE", entry["opaque_identity_digest"]))

    human_recovery = sorted(
        item["opaque_identity_digest"]
        for item in prev_pending
        if item["opaque_identity_digest"] not in pending and item["opaque_identity_digest"] not in cleared_digests
        and source_status.get(item["source_id"]) == "ok"
    )
    for digest in human_recovery:
        source = next(item["source_id"] for item in prev_pending if item["opaque_identity_digest"] == digest)
        exceptions.append(EngineException("HUMAN_RECOVERY_REQUIRED", source, "OPAQUE", digest))

    return EngineResult(
        identities=sorted(identities.values(), key=lambda item: item["identity_id"]),
        pending=sorted(pending.values(), key=lambda item: (item["source_id"], item["opaque_identity_digest"])),
        suspended=sorted(suspended.values(), key=lambda item: (item["source_id"], item["opaque_identity_digest"])),
        deferred_counts=deferred_counts,
        exceptions=exceptions,
        forbidden_raw=forbidden - cleared_raw if not revoked_forbidden else forbidden,
        cursors=cursors,
        source_status=source_status,
        human_recovery_digests=human_recovery,
    )
