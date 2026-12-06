from __future__ import annotations

import copy
import json
import unittest
from datetime import datetime, timedelta, timezone

from src.auto_onboard.continuity import (
    STATE_BOOTSTRAP,
    STATE_CONFLICT,
    STATE_OK,
    STATE_RECOVERED,
    STATE_RECOVERY_BLOCKED,
    ContinuityBlocked,
    ScanResult,
)
from src.auto_onboard.evidence import build_evidence, empty_aider, empty_rights
from src.auto_onboard.github_state import (
    EVIDENCE_ARTIFACT,
    EVIDENCE_FILENAME,
    STATE_ARTIFACT,
    STATE_FILENAME,
    FakeActionsClient,
    artifact_record,
    scan_previous_state,
    zip_single,
)
from src.auto_onboard.identity import IdentityConflict
from src.auto_onboard.onboard import advance_state
from src.auto_onboard.state import StateError, check_monotonic, validate_state, verify_loaded_state
from tests.ao_fixtures import OPENAI_PATH, literal_module, synthetic_bundle, two_vendor_world, world_clients

REPOSITORY = "NovumOrbis/agent-model-intelligence"
WORKFLOW = ".github/workflows/public-reference-v3.yml"
NOW = datetime(2026, 10, 10, tzinfo=timezone.utc)
SEED = [{
    "schema_version": "1.2.0", "model_key": "openai/gpt-seed-model", "display_name": "gpt-seed", "vendor": "OpenAI",
    "family": "seed", "record_state": "DISCOVERED", "aliases": [],
    "surfaces": [{"schema_version": "1.2.0", "surface_kind": "vendor_api", "surface": "api", "surface_id": "gpt-seed",
                  "label": None, "availability": "unknown", "serving_route": None, "pricing": None,
                  "context_tokens": None, "lifecycle": [], "provenance_ref": "prov-seed"}],
    "open_weights": False, "weight_view": None,
}]
MANIFEST = {
    "schema_version": "1.0.0", "trust_id": "trust-v3-test", "repository": REPOSITORY, "workflow_path": WORKFLOW,
    "branch": "main",
    "trusted_objects": [{"path": "src", "type": "tree", "sha": "1" * 40}, {"path": "policy", "type": "tree", "sha": "2" * 40}],
    "workflow_profiles": [{"profile_id": "prod", "workflow_blob_sha": "3" * 40, "allowed_events": ["schedule", "workflow_dispatch"]}],
}
PREDECESSOR = {
    "trust_id": "trust-v3-previous", "workflow_path": WORKFLOW, "workflow_blob_sha": "4" * 40,
    "trusted_objects": [{"path": "src", "type": "tree", "sha": "5" * 40}, {"path": "policy", "type": "tree", "sha": "2" * 40}],
    "accepted_artifacts": ["ami-dynamic-state", "ami-onboarding-evidence"],
}


def iso(value: datetime) -> str:
    return value.strftime("%Y-%m-%dT%H:%M:%SZ")


class ActionsWorld:
    """A fake Actions API whose commit trees match (or do not match) the manifest."""

    def __init__(self) -> None:
        self.runs: list[dict] = []
        self.artifacts: dict[int, list[dict]] = {}
        self.blobs: dict[int, bytes] = {}
        self.commits: dict[str, str] = {}
        self.trees: dict[str, list[dict]] = {
            "g" * 40: [{"path": "workflows", "type": "tree", "sha": "w" * 40}],
            "w" * 40: [{"path": "public-reference-v3.yml", "type": "blob", "sha": "3" * 40}],
            "x" * 40: [{"path": "workflows", "type": "tree", "sha": "y" * 40}],
            "y" * 40: [{"path": "public-reference-v3.yml", "type": "blob", "sha": "4" * 40}],
        }
        self._artifact_id = 1000
        self.older_success = 0

    def _root(self, kind: str) -> str:
        roots = {
            "trusted": ("r" * 40, "1" * 40, "g" * 40),
            "untrusted": ("u" * 40, "0" * 40, "g" * 40),
            "predecessor": ("p" * 40, "5" * 40, "x" * 40),
        }
        root, src, github = roots[kind]
        self.trees[root] = [
            {"path": "src", "type": "tree", "sha": src},
            {"path": "policy", "type": "tree", "sha": "2" * 40},
            {"path": ".github", "type": "tree", "sha": github},
        ]
        return root

    def add_run(self, run_id: int, created: datetime, *, kind: str = "trusted", **overrides) -> dict:
        head = f"{run_id:040x}"
        self.commits[head] = self._root(kind)
        run = {
            "id": run_id, "head_sha": head, "head_branch": "main", "event": "schedule", "status": "completed",
            "conclusion": "success", "head_repository": {"full_name": REPOSITORY}, "path": WORKFLOW,
            "created_at": iso(created), **overrides,
        }
        self.runs.append(run)
        self.artifacts.setdefault(run_id, [])
        return run

    def upload(self, run_id: int, name: str, filename: str, payload, *, expired: bool = False) -> None:
        self._artifact_id += 1
        data = zip_single(filename, json.dumps(payload))
        self.blobs[self._artifact_id] = data
        self.artifacts[run_id].append(artifact_record(self._artifact_id, name, data, expired=expired))

    def client(self) -> FakeActionsClient:
        return FakeActionsClient(runs=self.runs, artifacts=self.artifacts, blobs=self.blobs, trees=self.trees,
                                 commits=self.commits, older_success=self.older_success)


class _StateHarness(unittest.TestCase):
    def setUp(self) -> None:
        self.world = two_vendor_world()
        self.bundle = synthetic_bundle(self.world)
        self.actions = ActionsWorld()

    def producer(self, run: dict | None, trust_id: str = "trust-v3-test") -> dict:
        if run is None:
            return {"repository": REPOSITORY, "run_id": 0, "run_attempt": 1, "event": "schedule",
                    "head_sha": "local", "trust_id": trust_id, "workflow_blob_sha": "local"}
        return {"repository": REPOSITORY, "run_id": run["id"], "run_attempt": 1, "event": run["event"],
                "head_sha": run["head_sha"], "trust_id": trust_id, "workflow_blob_sha": "3" * 40}

    def scan(self, now: datetime = NOW, bundle=None, predecessors=None, current: dict | None = None) -> ScanResult:
        bundle = bundle or self.bundle
        return scan_previous_state(
            self.actions.client(), manifest=MANIFEST, predecessors=predecessors or bundle.predecessors,
            activation=bundle.activation, repository=REPOSITORY, workflow_file="public-reference-v3.yml", now=now,
            current_run_id=current["id"] if current else None,
        )

    def advance(self, scan: ScanResult, run: dict | None, *, bundle=None, now: datetime = NOW, clients=None):
        bundle = bundle or self.bundle
        return advance_state(
            bundle=bundle, seed_records=SEED, clients=clients or world_clients(self.world), scan=scan,
            now=now, trust_id="trust-v3-test", producer=self.producer(run),
        )

    def publish(self, run: dict, result, *, state=True, evidence=True) -> dict:
        document = build_evidence(advance=result, policies=self.bundle.sources, rights=empty_rights(),
                                  aider=empty_aider(), public=None)
        if state:
            self.actions.upload(run["id"], STATE_ARTIFACT, STATE_FILENAME, result.state)
        if evidence:
            self.actions.upload(run["id"], EVIDENCE_ARTIFACT, EVIDENCE_FILENAME, document)
        return document

    def bootstrap(self) -> tuple[dict, object]:
        run = self.actions.add_run(1, NOW - timedelta(days=2))
        result = self.advance(ScanResult(), run)
        self.assertEqual(STATE_BOOTSTRAP, result.outcome)
        self.publish(run, result)
        return run, result

    def next_id(self, value: str) -> None:
        self.world["openai"].commit({OPENAI_PATH: literal_module("ChatModel", ["gpt-old", "gpt-seed", "gpt-catch", value])})


class DynamicStateContinuityTests(_StateHarness):
    # --- bootstrap gate ---------------------------------------------------------------

    def test_bootstrap_requires_git_bound_window_and_initial_trust_id(self) -> None:
        run, result = self.bootstrap()
        identities = {item["official_id"]: item for item in result.state["identities"]}
        self.assertEqual({"gpt-seed", "gpt-catch", "claude-catch"}, set(identities))
        for when, bundle in (
            (datetime(2027, 1, 5, tzinfo=timezone.utc), self.bundle),
            (NOW, synthetic_bundle(self.world, activation={"genesis_authorized": False})),
            (NOW, synthetic_bundle(self.world, activation={"initial_trust_id": "some-other-trust"})),
        ):
            with self.subTest(when=when.isoformat()):
                with self.assertRaises(ContinuityBlocked) as caught:
                    self.advance(ScanResult(), None, bundle=bundle, now=when)
                self.assertEqual(STATE_RECOVERY_BLOCKED, caught.exception.outcome)

    def test_absent_run_metadata_is_not_proof_of_first_run(self) -> None:
        self.actions.older_success = 1  # a successful run exists before the search window
        with self.assertRaises(ContinuityBlocked) as caught:
            self.advance(self.scan(), None)
        self.assertEqual(STATE_RECOVERY_BLOCKED, caught.exception.outcome)
        self.assertIn("PRIOR_PRODUCTION_EXISTS", caught.exception.reason)

    # --- carry forward -----------------------------------------------------------------

    def test_trusted_previous_state_carries_forward_monotonically(self) -> None:
        _, first = self.bootstrap()
        self.next_id("gpt-new")
        run = self.actions.add_run(2, NOW - timedelta(days=1))
        second = self.advance(self.scan(current=run), run)
        self.assertEqual(STATE_OK, second.outcome)
        self.assertEqual(first.state["state_digest"], second.state["inputs"]["previous_state"]["digest"])
        ids = {item["official_id"] for item in second.state["identities"]}
        self.assertTrue({"gpt-seed", "gpt-catch", "claude-catch", "gpt-new"} <= ids)
        check_monotonic(first.state, second.state)

    def test_upstream_removal_never_deletes_identity(self) -> None:
        self.bootstrap()
        self.next_id("gpt-temporary")
        run2 = self.actions.add_run(2, NOW - timedelta(days=1))
        second = self.advance(self.scan(current=run2), run2)
        self.publish(run2, second)
        self.world["openai"].commit({OPENAI_PATH: literal_module("ChatModel", ["gpt-seed"])})
        run3 = self.actions.add_run(3, NOW - timedelta(hours=1))
        third = self.advance(self.scan(current=run3), run3)
        found = {item["official_id"]: item for item in third.state["identities"]}
        self.assertIn("gpt-temporary", found)
        self.assertFalse(found["gpt-temporary"]["listed_at_cursor"])
        self.assertGreaterEqual(third.state["accounting"]["accepted_identity_total"], second.state["accounting"]["accepted_identity_total"])

    # --- scan window -------------------------------------------------------------------

    def test_state_near_retention_boundary_and_beyond_thirty_runs_is_found(self) -> None:
        self.bundle = synthetic_bundle(self.world, activation={"genesis_window_not_before": "2026-06-01T00:00:00Z"})
        run = self.actions.add_run(1, NOW - timedelta(days=89))
        result = self.advance(ScanResult(), run, now=NOW - timedelta(days=89))
        self.publish(run, result)
        for index in range(150):
            self.actions.add_run(10_000 + index, NOW - timedelta(days=88) + timedelta(minutes=index), kind="untrusted")
        scan = self.scan()
        self.assertEqual(1, len(scan.states))
        self.assertEqual(1, scan.states[0].run_id)
        self.assertEqual(STATE_OK, self.advance(scan, None).outcome)

    def test_hard_cap_without_valid_state_blocks(self) -> None:
        for index in range(450):
            self.actions.add_run(20_000 + index, NOW - timedelta(days=30) + timedelta(minutes=index), kind="untrusted")
        scan = self.scan()
        self.assertFalse(scan.scan_complete)
        with self.assertRaises(ContinuityBlocked) as caught:
            self.advance(scan, None)
        self.assertEqual(STATE_RECOVERY_BLOCKED, caught.exception.outcome)
        self.assertIn("SCAN_CAP", caught.exception.reason)

    def test_wrong_branch_event_repository_or_producer_is_ignored(self) -> None:
        run, result = self.bootstrap()
        for run_id, overrides, kind in (
            (5, {"head_branch": "auto-onboard/v3"}, "trusted"),
            (6, {"event": "push"}, "trusted"),
            (7, {"head_repository": {"full_name": "attacker/fork"}}, "trusted"),
            (8, {}, "untrusted"),
            (9, {"path": ".github/workflows/other.yml"}, "trusted"),
        ):
            injected = self.actions.add_run(run_id, NOW - timedelta(hours=run_id), kind=kind, **overrides)
            tampered = copy.deepcopy(result.state)
            self.actions.upload(injected["id"], STATE_ARTIFACT, STATE_FILENAME, tampered)
        scan = self.scan()
        self.assertEqual(1, scan.states[0].run_id)

    # --- rollback / tamper -------------------------------------------------------------

    def test_state_copied_into_another_run_is_rejected(self) -> None:
        _, first = self.bootstrap()
        run2 = self.actions.add_run(2, NOW - timedelta(days=1))
        self.actions.upload(run2["id"], STATE_ARTIFACT, STATE_FILENAME, first.state)
        scan = self.scan()
        self.assertEqual((), scan.states)
        self.assertTrue(any("STATE_PRODUCER_MISMATCH" in note for note in scan.notes))

    def test_tampered_or_self_authorizing_state_is_rejected(self) -> None:
        _, first = self.bootstrap()
        for mutate in (
            lambda state: state["identities"].append(dict(state["identities"][0], identity_id="openai-python-sdk:openai-api-model-id:gpt-evil", official_id="gpt-evil")),
            lambda state: state.update(rights={"grant": "all"}),
            lambda state: state["sources"]["openai-python-sdk"].update(baseline_commit="f" * 40),
            lambda state: state.update(catchup=["gpt-evil"]),
            lambda state: state["identities"][0].update(rights_ref="L0"),
        ):
            tampered = copy.deepcopy(first.state)
            mutate(tampered)
            with self.assertRaises(StateError):
                verify_loaded_state(tampered, run_id=1, head_sha=first.state["producer"]["head_sha"], bootstrap_generation="ao1-gen-1")

    def test_older_state_cannot_delete_newer_identity(self) -> None:
        _, first = self.bootstrap()
        self.next_id("gpt-newer")
        run2 = self.actions.add_run(2, NOW - timedelta(days=1))
        second = self.advance(self.scan(current=run2), run2)
        with self.assertRaises(IdentityConflict):
            check_monotonic(second.state, first.state)

    def test_newest_trusted_run_without_state_does_not_fall_back_to_older_state(self) -> None:
        self.bootstrap()
        self.actions.add_run(2, NOW - timedelta(days=1))  # trusted, but no artifacts at all
        with self.assertRaises(ContinuityBlocked) as caught:
            self.advance(self.scan(), None)
        self.assertEqual(STATE_RECOVERY_BLOCKED, caught.exception.outcome)

    # --- recovery ----------------------------------------------------------------------

    def test_missing_state_with_witness_and_complete_replay_recovers(self) -> None:
        self.bootstrap()
        self.next_id("gpt-new")
        run2 = self.actions.add_run(2, NOW - timedelta(days=1))
        second = self.advance(self.scan(current=run2), run2)
        self.publish(run2, second, state=False)  # state lost, witness retained
        run3 = self.actions.add_run(3, NOW - timedelta(hours=1))
        third = self.advance(self.scan(current=run3), run3)
        self.assertEqual(STATE_RECOVERED, third.outcome)
        self.assertEqual(second.state["identity_set_digest"], third.state["inputs"]["witness"]["digest"])
        self.assertGreaterEqual(third.state["accounting"]["accepted_identity_total"], second.state["accounting"]["accepted_identity_total"])

    def test_missing_state_and_incomplete_replay_blocks(self) -> None:
        self.bootstrap()
        self.next_id("gpt-new")
        run2 = self.actions.add_run(2, NOW - timedelta(days=1))
        second = self.advance(self.scan(current=run2), run2)
        self.publish(run2, second, state=False)
        # Upstream rewrites history so the witness cursor is no longer reachable.
        baseline = self.world["openai_policy"]["baseline"]["repository_commit"]
        rewritten = self.world["openai"].commit({OPENAI_PATH: literal_module("ChatModel", ["gpt-seed"])}, parent=baseline)
        clients = world_clients(self.world, openai={"head": rewritten})
        with self.assertRaises(ContinuityBlocked) as caught:
            self.advance(self.scan(), None, clients=clients)
        self.assertEqual(STATE_RECOVERY_BLOCKED, caught.exception.outcome)

    def test_witness_digest_mismatch_blocks(self) -> None:
        self.bootstrap()
        run2 = self.actions.add_run(2, NOW - timedelta(days=1))
        second = self.advance(self.scan(current=run2), run2)
        evidence = build_evidence(advance=second, policies=self.bundle.sources, rights=empty_rights(), aider=empty_aider(), public=None)
        evidence["identity_set_digest"] = "sha256:" + "0" * 64
        self.actions.upload(run2["id"], EVIDENCE_ARTIFACT, EVIDENCE_FILENAME, evidence)
        with self.assertRaises(ContinuityBlocked) as caught:
            self.advance(self.scan(), None)
        self.assertEqual("WITNESS_DIGEST_NOT_REPRODUCED", caught.exception.reason)

    def test_no_state_no_witness_after_window_blocks_even_with_history(self) -> None:
        self.bootstrap()
        self.actions.artifacts[1] = []
        with self.assertRaises(ContinuityBlocked) as caught:
            self.advance(self.scan(), None)
        self.assertEqual(STATE_RECOVERY_BLOCKED, caught.exception.outcome)

    def test_git_regenesis_authorization_requires_exact_digest(self) -> None:
        _, first = self.bootstrap()
        self.actions.artifacts[1] = []
        good = synthetic_bundle(self.world, recovery=[{"authorization_id": "r1", "action": "REGENESIS_WITH_EXPECTED_DIGEST",
                                                       "expected_identity_set_digest": first.state["identity_set_digest"], "reason": "drill"}])
        self.assertEqual(STATE_RECOVERED, self.advance(self.scan(bundle=good), None, bundle=good).outcome)
        bad = synthetic_bundle(self.world, recovery=[{"authorization_id": "r1", "action": "REGENESIS_WITH_EXPECTED_DIGEST",
                                                      "expected_identity_set_digest": "sha256:" + "1" * 64, "reason": "drill"}])
        with self.assertRaises(ContinuityBlocked):
            self.advance(self.scan(bundle=bad), None, bundle=bad)

    # --- conflict ----------------------------------------------------------------------

    def test_conflicting_binding_is_state_conflict(self) -> None:
        self.bootstrap()
        rebind = synthetic_bundle(self.world, exceptions=[{
            "source_policy_id": "ami-source-policy-openai-python-sdk", "official_id": "gpt-catch",
            "action": "BIND_TO_EXISTING_KEY", "target_model_key": "openai/gpt-seed-model", "reason": "test"}])
        with self.assertRaises(ContinuityBlocked) as caught:
            self.advance(self.scan(bundle=rebind), None, bundle=rebind)
        self.assertEqual(STATE_CONFLICT, caught.exception.outcome)

    # --- predecessor -------------------------------------------------------------------

    def test_predecessor_state_is_migration_only(self) -> None:
        run = self.actions.add_run(1, NOW - timedelta(days=3), kind="predecessor")
        result = self.advance(ScanResult(), run)
        self.actions.upload(run["id"], STATE_ARTIFACT, STATE_FILENAME, result.state)
        without = self.scan()
        self.assertEqual((), without.states)
        bundle = synthetic_bundle(self.world, predecessors=[PREDECESSOR])
        scan = self.scan(bundle=bundle)
        self.assertTrue(scan.states[0].from_predecessor)
        self.assertEqual(STATE_OK, self.advance(scan, None, bundle=bundle).outcome)
        current = self.actions.add_run(2, NOW - timedelta(days=1))
        current_state = self.advance(self.scan(bundle=bundle, current=current), current, bundle=bundle)
        self.actions.upload(current["id"], STATE_ARTIFACT, STATE_FILENAME, current_state.state)
        after = self.scan(bundle=bundle)
        self.assertFalse(after.states[0].from_predecessor)

    def test_state_schema_is_valid_and_contains_no_policy_or_rights(self) -> None:
        _, result = self.bootstrap()
        validate_state(result.state)
        text = json.dumps(result.state)
        for forbidden in ('"rights"', '"catchup"', '"family"', '"open_weights"', '"rights_ref"', '"license_policy"'):
            self.assertNotIn(forbidden, text)


if __name__ == "__main__":
    unittest.main()


class PendingConfidentialityTests(_StateHarness):
    SECRET = "vendor-future-secret-model"

    def test_pending_raw_identifier_never_reaches_state_or_evidence(self) -> None:
        from src.auto_onboard.guard import DurableOutputGuard, opaque_identity_digest

        self.bootstrap()
        self.world["openai"].commit({
            "LICENSE": "Proprietary. All rights reserved.\n",
            OPENAI_PATH: literal_module("ChatModel", ["gpt-old", "gpt-seed", "gpt-catch", self.SECRET]),
        })
        run2 = self.actions.add_run(2, NOW - timedelta(days=1))
        second = self.advance(self.scan(current=run2), run2)
        evidence = build_evidence(advance=second, policies=self.bundle.sources, rights=empty_rights(), aider=empty_aider(), public=None)
        self.assertIn(self.SECRET, second.engine.forbidden_raw)
        self.assertIn(f"openai/{self.SECRET}", second.engine.forbidden_raw)
        guard = DurableOutputGuard(second.engine.forbidden_raw)
        for document in (second.state, evidence):
            text = guard.dumps(document, indent=2)
            self.assertNotIn(self.SECRET, text)
            self.assertNotIn(self.SECRET.encode(), text.encode("utf-8"))
        digest = opaque_identity_digest("ami-source-policy-openai-python-sdk", self.SECRET)
        self.assertEqual([digest], [item["opaque_identity_digest"] for item in second.state["pending_discoveries"]])
        self.assertEqual(1, second.state["accounting"]["pending_discovery_count"])

    def test_opaque_digest_in_state_cannot_create_identity(self) -> None:
        from src.auto_onboard.guard import opaque_identity_digest

        _, first = self.bootstrap()
        forged = copy.deepcopy(first.state)
        forged["pending_discoveries"].append({
            "source_id": "openai-python-sdk", "source_policy_id": "ami-source-policy-openai-python-sdk",
            "opaque_identity_digest": opaque_identity_digest("ami-source-policy-openai-python-sdk", "gpt-never-listed"),
            "reason_code": "PENDING_RIGHTS", "reason_detail": "LICENSE_UNAPPROVED", "evidence_digest": "sha256:" + "0" * 64,
        })
        from src.auto_onboard.state import state_digest

        forged["accounting"]["pending_discovery_count"] += 1
        forged["state_digest"] = state_digest(forged)
        self.actions.artifacts[1] = []
        self.actions.upload(1, STATE_ARTIFACT, STATE_FILENAME, forged)
        run2 = self.actions.add_run(2, NOW - timedelta(days=1))
        second = self.advance(self.scan(current=run2), run2)
        self.assertNotIn("gpt-never-listed", {item["official_id"] for item in second.state["identities"]})
        self.assertIn("HUMAN_RECOVERY_REQUIRED", {item.code for item in second.engine.exceptions})
