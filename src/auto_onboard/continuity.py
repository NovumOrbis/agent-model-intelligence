"""Continuity decision for AUTO-ONBOARD dynamic state.

Outcomes::

    STATE_OK               newest valid trusted state (current profile first, then
                           the single migration-only predecessor)
    STATE_BOOTSTRAP        Git-bound genesis only: authorized generation, open window,
                           initial trust id, complete scan and no earlier successful run
    STATE_RECOVERED        no state, but a trusted witness (or a Git-bound re-genesis
                           authorization) whose identity-set digest replay reproduces
    STATE_RECOVERY_BLOCKED completeness cannot be proven: publish nothing
    STATE_CONFLICT         contradictory trusted identity bindings: publish nothing

Absence of run metadata is never proof of a first run: genesis additionally
requires the Git-bound activation window and initial trust id.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Mapping

STATE_OK = "STATE_OK"
STATE_BOOTSTRAP = "STATE_BOOTSTRAP"
STATE_RECOVERED = "STATE_RECOVERED"
STATE_RECOVERY_BLOCKED = "STATE_RECOVERY_BLOCKED"
STATE_CONFLICT = "STATE_CONFLICT"
PUBLISHABLE = frozenset({STATE_OK, STATE_BOOTSTRAP, STATE_RECOVERED})


class ContinuityBlocked(Exception):
    def __init__(self, outcome: str, reason: str):
        super().__init__(f"{outcome}:{reason}")
        self.outcome = outcome
        self.reason = reason


@dataclass(frozen=True)
class LoadedArtifact:
    run_id: int
    head_sha: str
    trust_id: str
    created_at: str
    payload: Mapping[str, Any]
    from_predecessor: bool = False

    def ref(self, digest_field: str) -> dict[str, Any]:
        return {"run_id": self.run_id, "head_sha": self.head_sha, "trust_id": self.trust_id, "digest": self.payload[digest_field]}


@dataclass(frozen=True)
class ScanResult:
    states: tuple[LoadedArtifact, ...] = ()
    witnesses: tuple[LoadedArtifact, ...] = ()
    scan_complete: bool = True
    prior_trusted_success: bool = False
    older_success_exists: bool = False
    notes: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class ContinuityDecision:
    outcome: str
    reason: str
    base_state: LoadedArtifact | None = None
    witness: LoadedArtifact | None = None
    regenesis_digest: str | None = None


def _parse(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def genesis_allowed(activation: Mapping[str, Any], *, now: datetime, trust_id: str, scan: ScanResult) -> tuple[bool, str]:
    if not activation.get("genesis_authorized"):
        return False, "GENESIS_NOT_AUTHORIZED"
    if trust_id != activation.get("initial_trust_id"):
        return False, "GENESIS_TRUST_ID_MISMATCH"
    if not (_parse(activation["genesis_window_not_before"]) <= now <= _parse(activation["genesis_window_not_after"])):
        return False, "GENESIS_WINDOW_CLOSED"
    if not scan.scan_complete:
        return False, "SCAN_INCOMPLETE"
    if scan.prior_trusted_success or scan.older_success_exists:
        return False, "PRIOR_PRODUCTION_EXISTS"
    return True, "GENESIS"


def decide_continuity(
    scan: ScanResult,
    *,
    activation: Mapping[str, Any],
    recovery_policy: Mapping[str, Any],
    now: datetime,
    trust_id: str,
) -> ContinuityDecision:
    current = [item for item in scan.states if not item.from_predecessor]
    predecessor = [item for item in scan.states if item.from_predecessor]
    for candidates, reason in ((current, "CURRENT_PROFILE_STATE"), (predecessor, "PREDECESSOR_MIGRATION_STATE")):
        if candidates:
            newest = max(candidates, key=lambda item: (item.created_at, item.run_id))
            return ContinuityDecision(STATE_OK, reason, base_state=newest)

    if not scan.scan_complete:
        return ContinuityDecision(STATE_RECOVERY_BLOCKED, "SCAN_CAP_REACHED_WITHOUT_VALID_STATE")

    allowed, reason = genesis_allowed(activation, now=now, trust_id=trust_id, scan=scan)
    if allowed:
        return ContinuityDecision(STATE_BOOTSTRAP, "GENESIS_AUTHORIZED")

    if scan.witnesses:
        newest = max(scan.witnesses, key=lambda item: (item.created_at, item.run_id))
        return ContinuityDecision(STATE_RECOVERED, "WITNESS_REPLAY_REQUIRED", witness=newest)

    authorizations = recovery_policy.get("authorizations", [])
    if authorizations:
        entry = authorizations[-1]
        return ContinuityDecision(STATE_RECOVERED, "GIT_REGENESIS_AUTHORIZATION", regenesis_digest=entry["expected_identity_set_digest"])

    return ContinuityDecision(STATE_RECOVERY_BLOCKED, f"NO_STATE_NO_WITNESS:{reason}")
