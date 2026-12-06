"""Authoritative SDK model-identifier discovery (Tier A).

Discovery walks the commits that touch the approved path, from a known boundary
(the pinned baseline, or the last processed path commit) to the current
default-branch head. Each processed commit becomes one *unit* of evidence bound
to immutable identities: commit SHA, approved-path blob SHA (recomputed
locally), content digest, LICENSE blob SHA and license verdict. Units never
carry upstream text other than identifiers produced by the strict parser, and
those stay in memory until rights have been evaluated.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

from src.auto_onboard.license_evidence import APPROVED_VERDICTS, license_verdict
from src.auto_onboard.sdk_parser import SdkParseError, parse_model_ids
from src.auto_onboard.upstream import UpstreamClient, UpstreamError, sha256_digest

ROLE_BASELINE = "BASELINE"
ROLE_REOBSERVE = "REOBSERVE"
ROLE_NEW = "NEW"

STATUS_OK = "ok"
STATUS_SUSPENDED = "suspended"
STATUS_FAILED = "failed"

MAX_HISTORY_PAGES = 10


@dataclass(frozen=True)
class UnitEvidence:
    source_id: str
    policy_id: str
    commit: str
    role: str
    path_blob_sha: str | None
    path_content_sha256: str | None
    license_blob_sha: str | None
    license_verdict: str
    ids: tuple[str, ...] = ()
    drift_code: str | None = None

    @property
    def parsed(self) -> bool:
        return self.drift_code is None

    @property
    def rights_cleared(self) -> bool:
        """The identity facts in this unit are covered by the ratified source policy."""

        return self.drift_code is None and self.license_verdict in APPROVED_VERDICTS

    def evidence(self) -> dict[str, Any]:
        return {
            "commit": self.commit,
            "path_blob_sha": self.path_blob_sha,
            "path_content_sha256": self.path_content_sha256,
            "license_blob_sha": self.license_blob_sha,
        }


@dataclass(frozen=True)
class SourceDiscovery:
    source_id: str
    policy_id: str
    status: str
    status_code: str | None
    head: str | None
    boundary_path_commit: str | None
    last_path_commit: str | None
    units: tuple[UnitEvidence, ...] = field(default_factory=tuple)

    @property
    def admissions_allowed(self) -> bool:
        return self.status == STATUS_OK


def _suspended(policy: Mapping[str, Any], code: str, status: str = STATUS_SUSPENDED) -> SourceDiscovery:
    return SourceDiscovery(
        source_id=policy["source_id"], policy_id=policy["policy_id"], status=status, status_code=code,
        head=None, boundary_path_commit=None, last_path_commit=None,
    )


def verify_repository(policy: Mapping[str, Any], client: UpstreamClient) -> str | None:
    """Return None when the upstream repository identity matches policy, else a code."""

    expected = policy["repository"]
    facts = client.repository(int(expected["repository_id"]))
    if facts.repository_id != expected["repository_id"] or facts.node_id != expected["node_id"]:
        return "REPOSITORY_IDENTITY_CHANGED"
    if (facts.owner, facts.name) != (expected["owner"], expected["name"]):
        return "REPOSITORY_IDENTITY_CHANGED"
    if facts.default_branch != expected["default_branch"]:
        return "REPOSITORY_DEFAULT_BRANCH_CHANGED"
    if facts.archived:
        return "REPOSITORY_ARCHIVED"
    if facts.license_spdx != policy["license_policy"]["repository_spdx"]:
        return "REPOSITORY_SPDX_CHANGED"
    return None


def fetch_unit(policy: Mapping[str, Any], client: UpstreamClient, commit: str, role: str) -> UnitEvidence:
    """Fetch and evaluate one commit. Hash mismatches propagate as UpstreamError."""

    repository = policy["repository"]
    owner, name = repository["owner"], repository["name"]
    approved = policy["approved_path"]
    license_path = policy["license_policy"]["license_path"]
    base = {"source_id": policy["source_id"], "policy_id": policy["policy_id"], "commit": commit, "role": role}

    enumeration = client.file_at(owner, name, commit, approved["path"])
    license_object = client.file_at(owner, name, commit, license_path)
    license_blob = license_object.blob_sha if license_object is not None else None
    verdict = (
        license_verdict(license_object.data, license_object.blob_sha, policy["license_policy"])
        if license_object is not None
        else "MISSING"
    )
    if enumeration is None:
        return UnitEvidence(**base, path_blob_sha=None, path_content_sha256=None,
                            license_blob_sha=license_blob, license_verdict=verdict, drift_code="PATH_MISSING")
    try:
        ids = parse_model_ids(
            enumeration.data,
            contract=approved["parser_contract"],
            symbol=approved["symbol"],
            max_bytes=approved["max_bytes"],
            max_ids=approved["max_ids"],
        )
        drift = None
    except SdkParseError as exc:
        ids = ()
        drift = exc.code
    return UnitEvidence(
        **base,
        path_blob_sha=enumeration.blob_sha,
        path_content_sha256=sha256_digest(enumeration.data),
        license_blob_sha=license_blob,
        license_verdict=verdict,
        ids=ids,
        drift_code=drift,
    )


def discover_source(
    policy: Mapping[str, Any],
    client: UpstreamClient,
    *,
    boundary_path_commit: str | None,
    until_path_commit: str | None = None,
    head: str | None = None,
) -> SourceDiscovery:
    """Discover identifiers for one source.

    ``boundary_path_commit=None`` means replay from the pinned baseline (genesis
    or recovery): the first unit is the baseline commit itself. Otherwise the
    first unit re-observes the boundary commit, followed by every later commit
    touching the approved path. ``until_path_commit`` truncates replay (used to
    reproduce a witness exactly). UpstreamError propagates (fail closed).
    """

    if policy["status"] != "ACTIVE":
        return _suspended(policy, f"SOURCE_POLICY_{policy['status']}")
    code = verify_repository(policy, client)
    if code is not None:
        return _suspended(policy, code)

    repository = policy["repository"]
    owner, name = repository["owner"], repository["name"]
    baseline = policy["baseline"]
    current_head = head or client.branch_head(owner, name, repository["default_branch"])

    if boundary_path_commit is None:
        boundary = baseline["last_path_commit"]
        first_commit, first_role = baseline["repository_commit"], ROLE_BASELINE
        if not client.is_ancestor(owner, name, baseline["repository_commit"], current_head):
            return SourceDiscovery(policy["source_id"], policy["policy_id"], STATUS_FAILED,
                                   "BASELINE_NOT_ANCESTOR", current_head, boundary, None)
    else:
        boundary = boundary_path_commit
        first_commit, first_role = boundary_path_commit, ROLE_REOBSERVE

    if not client.is_ancestor(owner, name, boundary, current_head):
        return SourceDiscovery(policy["source_id"], policy["policy_id"], STATUS_FAILED,
                               "UPSTREAM_HISTORY_REWRITE", current_head, boundary, None)
    try:
        newer = list(reversed(client.path_commits(
            owner, name, current_head, policy["approved_path"]["path"],
            stop_at=boundary, max_pages=MAX_HISTORY_PAGES,
        )))
    except UpstreamError as exc:
        if exc.code in {"HISTORY_INCOMPLETE", "HISTORY_MALFORMED"}:
            return SourceDiscovery(policy["source_id"], policy["policy_id"], STATUS_FAILED,
                                   exc.code, current_head, boundary, None)
        raise
    if until_path_commit is not None:
        if until_path_commit == boundary:
            newer = []
        elif until_path_commit in newer:
            newer = newer[: newer.index(until_path_commit) + 1]
        else:
            return SourceDiscovery(policy["source_id"], policy["policy_id"], STATUS_FAILED,
                                   "WITNESS_CURSOR_UNREACHABLE", current_head, boundary, None)

    first = fetch_unit(policy, client, first_commit, first_role)
    if first_role == ROLE_BASELINE and (
        first.path_blob_sha != baseline["approved_path_blob_sha"] or first.license_blob_sha != baseline["license_blob_sha"]
    ):
        return SourceDiscovery(policy["source_id"], policy["policy_id"], STATUS_FAILED,
                               "BASELINE_OBJECT_MISMATCH", current_head, boundary, None)
    units = [first, *(fetch_unit(policy, client, commit, ROLE_NEW) for commit in newer)]
    last = newer[-1] if newer else boundary
    return SourceDiscovery(
        source_id=policy["source_id"],
        policy_id=policy["policy_id"],
        status=STATUS_OK,
        status_code=None,
        head=current_head,
        boundary_path_commit=boundary,
        last_path_commit=last,
        units=tuple(units),
    )
