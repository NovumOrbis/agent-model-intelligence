"""State transition: continuity decision, discovery, identity engine, monotonic state.

``advance_state`` is the only place a next dynamic state is produced. It either
returns a publishable transition (STATE_OK / STATE_BOOTSTRAP / STATE_RECOVERED)
or raises :class:`ContinuityBlocked` (STATE_RECOVERY_BLOCKED / STATE_CONFLICT),
in which case the producer publishes nothing and uploads no state.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Mapping

from src.auto_onboard.continuity import (
    STATE_BOOTSTRAP,
    STATE_CONFLICT,
    STATE_OK,
    STATE_RECOVERED,
    STATE_RECOVERY_BLOCKED,
    ContinuityBlocked,
    ScanResult,
    decide_continuity,
)
from src.auto_onboard.discovery import STATUS_OK, SourceDiscovery, discover_source
from src.auto_onboard.identity import EngineResult, IdentityConflict, run_identity_engine
from src.auto_onboard.policy import PolicyBundle
from src.auto_onboard.state import build_state, check_monotonic, identity_set_digest
from src.auto_onboard.upstream import UpstreamClient


@dataclass
class AdvanceResult:
    outcome: str
    reason: str
    state: dict[str, Any]
    engine: EngineResult
    discoveries: dict[str, SourceDiscovery]
    previous_state: Mapping[str, Any] | None
    previous_ref: Mapping[str, Any] | None
    witness_ref: Mapping[str, Any] | None


def _engine(bundle: PolicyBundle, seed_records, discoveries, previous: Mapping[str, Any] | None) -> EngineResult:
    previous = previous or {}
    cursors = {
        source_id: {"last_path_commit": value.get("cursor_path_commit"), "head": value.get("head_commit"),
                    "boundary_path_commit": None}
        for source_id, value in previous.get("sources", {}).items()
    }
    return run_identity_engine(
        policies=bundle.sources,
        catchup_ids={policy["policy_id"]: bundle.catchup_ids(policy["policy_id"]) for policy in bundle.sources.values()},
        exception_for=bundle.exception_for,
        seed_records=seed_records,
        previous_identities=previous.get("identities", ()),
        previous_pending=previous.get("pending_discoveries", ()),
        previous_suspended=previous.get("suspended_identities", ()),
        discoveries=discoveries,
        previous_cursors=cursors,
    )


def _discover_all(bundle: PolicyBundle, clients: Mapping[str, UpstreamClient], boundaries: Mapping[str, str | None],
                  until: Mapping[str, str | None] | None = None) -> dict[str, SourceDiscovery]:
    return {
        source_id: discover_source(policy, clients[source_id], boundary_path_commit=boundaries.get(source_id),
                                   until_path_commit=(until or {}).get(source_id))
        for source_id, policy in sorted(bundle.sources.items())
    }


def _replay_digest(bundle, seed_records, clients, until) -> tuple[str, EngineResult, dict[str, SourceDiscovery]]:
    discoveries = _discover_all(bundle, clients, {source_id: None for source_id in bundle.sources}, until)
    failed = sorted(source_id for source_id, value in discoveries.items() if value.status != STATUS_OK)
    if failed:
        raise ContinuityBlocked(STATE_RECOVERY_BLOCKED, "REPLAY_INCOMPLETE:" + ",".join(
            f"{source_id}={discoveries[source_id].status_code}" for source_id in failed))
    engine = _engine(bundle, seed_records, discoveries, None)
    return identity_set_digest(engine.identities, engine.suspended), engine, discoveries


def advance_state(
    *,
    bundle: PolicyBundle,
    seed_records: list[Mapping[str, Any]],
    clients: Mapping[str, UpstreamClient],
    scan: ScanResult,
    now: datetime,
    trust_id: str,
    producer: Mapping[str, Any],
) -> AdvanceResult:
    decision = decide_continuity(scan, activation=bundle.activation, recovery_policy=bundle.recovery, now=now, trust_id=trust_id)
    if decision.outcome == STATE_RECOVERY_BLOCKED:
        raise ContinuityBlocked(STATE_RECOVERY_BLOCKED, decision.reason)
    generation = bundle.activation["bootstrap_generation"]
    previous: Mapping[str, Any] | None = None
    previous_ref = None
    witness_ref = None
    try:
        if decision.outcome == STATE_OK:
            previous = decision.base_state.payload
            previous_ref = decision.base_state.ref("state_digest")
            boundaries = {source_id: previous.get("sources", {}).get(source_id, {}).get("cursor_path_commit")
                          for source_id in bundle.sources}
            discoveries = _discover_all(bundle, clients, boundaries)
            engine = _engine(bundle, seed_records, discoveries, previous)
        elif decision.outcome == STATE_BOOTSTRAP:
            discoveries = _discover_all(bundle, clients, {source_id: None for source_id in bundle.sources})
            engine = _engine(bundle, seed_records, discoveries, None)
        else:
            if decision.witness is not None:
                witness = decision.witness.payload
                witness_ref = decision.witness.ref("identity_set_digest")
                until = {source_id: witness["sources"].get(source_id, {}).get("cursor_path_commit")
                         for source_id in bundle.sources}
                if any(value is None for value in until.values()):
                    raise ContinuityBlocked(STATE_RECOVERY_BLOCKED, "WITNESS_CURSOR_MISSING")
                digest, replay_engine, replay_discoveries = _replay_digest(bundle, seed_records, clients, until)
                if digest != witness["identity_set_digest"]:
                    raise ContinuityBlocked(STATE_RECOVERY_BLOCKED, "WITNESS_DIGEST_NOT_REPRODUCED")
                replay_state = build_state(
                    engine=replay_engine, policies=bundle.sources, bootstrap_generation=generation,
                    continuity=STATE_RECOVERED, producer=producer, previous_ref=None, witness_ref=witness_ref,
                    policy_digests=bundle.digests,
                )
                previous = replay_state
                discoveries = _discover_all(bundle, clients, until)
                engine = _engine(bundle, seed_records, discoveries, replay_state)
            else:
                digest, engine, discoveries = _replay_digest(bundle, seed_records, clients, None)
                if digest != decision.regenesis_digest:
                    raise ContinuityBlocked(STATE_RECOVERY_BLOCKED, "REGENESIS_DIGEST_NOT_REPRODUCED")
        state = build_state(
            engine=engine, policies=bundle.sources, bootstrap_generation=generation, continuity=decision.outcome,
            producer=producer, previous_ref=previous_ref, witness_ref=witness_ref, policy_digests=bundle.digests,
            previous_sources=(previous or {}).get("sources"),
        )
        check_monotonic(previous, state)
    except IdentityConflict as exc:
        raise ContinuityBlocked(STATE_CONFLICT, exc.reason) from None
    return AdvanceResult(decision.outcome, decision.reason, state, engine, discoveries, previous, previous_ref, witness_ref)
