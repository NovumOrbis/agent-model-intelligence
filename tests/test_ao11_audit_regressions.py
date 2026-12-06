"""Regression tests for the AO-11 independent-audit findings (round 1)."""
from __future__ import annotations

import copy
import json
import subprocess
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from src.auto_onboard.continuity import LoadedArtifact, ScanResult
from src.auto_onboard.producer import guard_forbidden, produce
from src.auto_onboard.state import identity_set_digest, state_digest
from tests.ao_fixtures import OPENAI_PATH, literal_module, license_text
from tests.test_ao4_dynamic_state import NOW as SCAN_NOW, _StateHarness
from tests.test_ao8_public_reference_v3 import REGISTRY, _V3Harness

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def git(*args: str) -> str:
    return subprocess.run(["git", "-C", str(PROJECT_ROOT), *args], check=True, capture_output=True, text=True).stdout.strip()


class P21ClassificationIsRederivedTests(_V3Harness):
    """P2-1: a digest-consistent state cannot promote a deferred identifier."""

    def test_forged_catchup_class_is_withheld(self) -> None:
        first, _ = self.run_producer()
        state = json.loads(first.texts["state"])
        template = next(item for item in state["identities"] if item["official_id"] == "gpt-catch")
        forged = dict(copy.deepcopy(template), identity_id=template["identity_id"].replace("gpt-catch", "gpt-old"),
                      official_id="gpt-old", model_key="openai/gpt-old")
        state["identities"] = sorted([*state["identities"], forged], key=lambda item: item["identity_id"])
        state["accounting"]["cleared_identity_count"] += 1
        state["accounting"]["accepted_identity_total"] += 1
        state["identity_set_digest"] = identity_set_digest(state["identities"], state["suspended_identities"])
        state["state_digest"] = state_digest(state)
        scan = ScanResult(states=(LoadedArtifact(7, "a" * 40, "trust-v3-test", "2026-10-09T00:00:00Z", state),), prior_trusted_success=True)
        result, reference = self.run_producer(scan=scan)
        self.assertNotIn("openai/gpt-old", {model["model_key"] for model in reference["models"]})
        after = {item["official_id"]: item for item in json.loads(result.texts["state"])["identities"]}
        self.assertEqual(("PENDING_IDENTITY", "CLASSIFICATION_MISMATCH", None),
                         (after["gpt-old"]["identity_status"], after["gpt-old"]["status_reason"], after["gpt-old"]["model_key"]))


class P22GuardCannotWedgeTests(_V3Harness):
    """P2-2: coincidental vocabulary collisions cannot wedge production."""

    def test_generic_tokens_do_not_fail_the_run(self) -> None:
        self.world["openai"].commit({OPENAI_PATH: literal_module("ChatModel", ["gpt-old", "gpt-seed", "gpt-catch", "HIGH"])})
        self.world["openai"].commit({"LICENSE": "Proprietary.\n",
                                     OPENAI_PATH: literal_module("ChatModel", ["gpt-old", "gpt-seed", "gpt-catch", "api", "unknown", "percent"])})
        result = produce(self.inputs())
        self.assertEqual(0, result.exit_code, result.reason)
        pending = json.loads(result.texts["state"])["pending_discoveries"]
        self.assertEqual(4, len(pending))
        self.assertTrue(all(item["opaque_identity_digest"].startswith("sha256:") for item in pending))

    def test_distinctive_tokens_remain_guarded(self) -> None:
        kept = guard_forbidden({"vendor-future-secret-model", "HIGH", "api", "gpt-4.1", "diff"}, REGISTRY.model_records, None)
        self.assertEqual({"vendor-future-secret-model"}, kept)


class P23GenesisNeedsNoPriorProductionTests(_StateHarness):
    """P2-3: any successful V3 run blocks genesis, trusted-profile match or not."""

    def test_untrusted_prior_success_blocks_genesis(self) -> None:
        from src.auto_onboard.continuity import ContinuityBlocked

        for index in range(5):
            self.actions.add_run(100 + index, SCAN_NOW - timedelta(days=index + 1), kind="untrusted")
        scan = self.scan()
        self.assertTrue(scan.prior_trusted_success)
        with self.assertRaises(ContinuityBlocked) as caught:
            self.advance(scan, None)
        self.assertIn("PRIOR_PRODUCTION_EXISTS", caught.exception.reason)


class P32DeferredNotPendingTests(_V3Harness):
    """P3-2: historical identifiers under an unapproved license are deferred, not pending."""

    def test_deferred_historical_under_unapproved_license(self) -> None:
        self.world["openai"].commit({"LICENSE": "Proprietary.\n", OPENAI_PATH: literal_module("ChatModel", ["gpt-old", "gpt-seed", "gpt-catch"])})
        result, reference = self.run_producer()
        self.assertEqual([], json.loads(result.texts["state"])["pending_discoveries"])
        self.assertEqual(0, reference["rights"]["withheld_dynamic_identity_count"])
        self.world["openai"].commit({"LICENSE": license_text(2030, "OpenAI"), OPENAI_PATH: literal_module("ChatModel", ["gpt-seed"])})


class P35FailureAlwaysAlertsTests(unittest.TestCase):
    """P3-5: unexpected producer failures still emit a rights-safe exceptions artifact."""

    def test_emit_failure_writes_valid_exceptions(self) -> None:
        from scripts.build_public_reference_v3 import _emit_failure
        from scripts.upsert_exception_issues import validate_exceptions

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            _emit_failure(root, "MaterializationError:MATERIALIZED_RECORD_INVALID <weird text>")
            document = json.loads((root / "exceptions" / "onboarding-exceptions.json").read_text(encoding="utf-8"))
            validate_exceptions(document)
            self.assertEqual("PRODUCER_FAILED", document["continuity"])
            self.assertEqual(["PRODUCER_FAILED"], [item["code"] for item in document["items"]])


if __name__ == "__main__":
    unittest.main()
