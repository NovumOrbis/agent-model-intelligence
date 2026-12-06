from __future__ import annotations

import copy
import unittest

from src.auto_onboard.discovery import discover_source
from src.auto_onboard.guard import opaque_identity_digest
from src.auto_onboard.identity import (
    BINDING_AUTO,
    BINDING_EXCEPTION,
    BINDING_SEED,
    CLASS_CATCHUP,
    CLASS_FUTURE,
    CLASS_SEED,
    STATUS_ACTIVE,
    STATUS_PENDING,
    STATUS_REJECTED,
    IdentityConflict,
    run_identity_engine,
)
from tests.ao_fixtures import ANTHROPIC_PATH, OPENAI_PATH, license_text, literal_module, two_vendor_world, union_module


def seed_record(model_key: str, vendor: str, surface_id: str, display_name: str | None = None) -> dict:
    return {
        "schema_version": "1.2.0", "model_key": model_key, "display_name": display_name or surface_id,
        "vendor": vendor, "family": "seed", "record_state": "DISCOVERED", "aliases": [],
        "surfaces": [{"schema_version": "1.2.0", "surface_kind": "vendor_api", "surface": "api", "surface_id": surface_id,
                      "label": None, "availability": "unknown", "serving_route": None, "pricing": None,
                      "context_tokens": None, "lifecycle": [], "provenance_ref": "prov-seed"}],
        "open_weights": False, "weight_view": None,
    }


SEED = [
    seed_record("openai/gpt-seed-model", "OpenAI", "gpt-seed"),
    seed_record("anthropic/claude-seed", "Anthropic", "claude-seed"),
    seed_record("openai/gpt-4.1", "OpenAI", "gpt-4.1"),
]
CATCHUP = {
    "ami-source-policy-openai-python-sdk": frozenset({"gpt-catch"}),
    "ami-source-policy-anthropic-sdk-python": frozenset({"claude-catch"}),
}


def no_exceptions(policy_id: str, official_id: str):
    return None


class IdentityEngineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.world = two_vendor_world()
        self.policies = {"openai-python-sdk": self.world["openai_policy"], "anthropic-sdk-python": self.world["anthropic_policy"]}

    def discoveries(self, boundaries=None):
        boundaries = boundaries or {}
        return {
            "openai-python-sdk": discover_source(self.world["openai_policy"], self.world["openai"].client(), boundary_path_commit=boundaries.get("openai-python-sdk")),
            "anthropic-sdk-python": discover_source(self.world["anthropic_policy"], self.world["anthropic"].client(), boundary_path_commit=boundaries.get("anthropic-sdk-python")),
        }

    def run_engine(self, *, seed=SEED, exception_for=no_exceptions, previous=None, boundaries=None, catchup=CATCHUP):
        previous = previous or {}
        return run_identity_engine(
            policies=self.policies, catchup_ids=catchup, exception_for=exception_for, seed_records=seed,
            previous_identities=previous.get("identities", ()), previous_pending=previous.get("pending", ()),
            previous_suspended=previous.get("suspended", ()), discoveries=self.discoveries(boundaries),
            previous_cursors=previous.get("cursors"),
        )

    @staticmethod
    def by_official(result):
        return {(item["source_id"], item["official_id"]): item for item in result.identities}

    def advance(self, vendor: str, ids, **extra_files):
        path = OPENAI_PATH if vendor == "openai" else ANTHROPIC_PATH
        module = literal_module("ChatModel", ids) if vendor == "openai" else union_module("Model", ids)
        return self.world[vendor].commit({path: module, **extra_files})

    def test_genesis_classifies_seed_catchup_and_deferred(self) -> None:
        result = self.run_engine()
        found = self.by_official(result)
        seed = found[("openai-python-sdk", "gpt-seed")]
        self.assertEqual((CLASS_SEED, BINDING_SEED, STATUS_ACTIVE, "openai/gpt-seed-model"),
                         (seed["class"], seed["binding"], seed["identity_status"], seed["model_key"]))
        catch = found[("openai-python-sdk", "gpt-catch")]
        self.assertEqual((CLASS_CATCHUP, BINDING_AUTO, STATUS_ACTIVE, "openai/gpt-catch"),
                         (catch["class"], catch["binding"], catch["identity_status"], catch["model_key"]))
        self.assertEqual(self.world["openai_policy"]["baseline"]["repository_commit"], catch["first_seen"]["commit"])
        self.assertNotIn(("openai-python-sdk", "gpt-old"), found)
        self.assertEqual({"openai-python-sdk": 1, "anthropic-sdk-python": 1}, result.deferred_counts)
        self.assertEqual(set(), result.forbidden_raw)

    def test_future_post_baseline_identity_is_fully_automatic(self) -> None:
        self.advance("openai", ["gpt-old", "gpt-seed", "gpt-catch", "gpt-next"])
        found = self.by_official(self.run_engine())
        future = found[("openai-python-sdk", "gpt-next")]
        self.assertEqual((CLASS_FUTURE, STATUS_ACTIVE, "openai/gpt-next"), (future["class"], future["identity_status"], future["model_key"]))

    def test_pre_baseline_removed_then_readded_stays_deferred(self) -> None:
        self.advance("openai", ["gpt-old", "gpt-seed", "gpt-catch", "gpt-removed-before-baseline"])
        result = self.run_engine()
        self.assertNotIn(("openai-python-sdk", "gpt-removed-before-baseline"), self.by_official(result))
        self.assertEqual(2, result.deferred_counts["openai-python-sdk"])

    def test_seed_binding_is_exact_and_same_vendor_only(self) -> None:
        seed = [*SEED, seed_record("anthropic/misfiled", "Anthropic", "gpt-next"), seed_record("openai/display", "OpenAI", "other", display_name="gpt-next")]
        self.advance("openai", ["gpt-old", "gpt-seed", "gpt-catch", "gpt-next", "gpt-4-1", "gpt-4.1"])
        found = self.by_official(self.run_engine(seed=seed))
        self.assertEqual("openai/gpt-next", found[("openai-python-sdk", "gpt-next")]["model_key"])
        self.assertEqual(BINDING_AUTO, found[("openai-python-sdk", "gpt-next")]["binding"])
        self.assertEqual("openai/gpt-4-1", found[("openai-python-sdk", "gpt-4-1")]["model_key"])
        self.assertEqual("openai/gpt-4.1", found[("openai-python-sdk", "gpt-4.1")]["model_key"])
        self.assertEqual(BINDING_SEED, found[("openai-python-sdk", "gpt-4.1")]["binding"])

    def test_case_homoglyph_and_whitespace_never_merge(self) -> None:
        variants = ["GPT-SEED", "gpt‐seed", " gpt-seed", "gpt-seed "]
        self.advance("openai", ["gpt-old", "gpt-seed", "gpt-catch", *variants])
        result = self.run_engine()
        found = self.by_official(result)
        for variant in variants:
            self.assertNotIn(("openai-python-sdk", variant), found)
            self.assertIn(variant, result.forbidden_raw)
        self.assertEqual({"INVALID_IDENTIFIER"}, {entry["reason_code"] for entry in result.pending})

    def test_duplicate_official_id_across_scopes_creates_distinct_keys(self) -> None:
        self.advance("openai", ["gpt-old", "gpt-seed", "gpt-catch", "shared-model"])
        self.advance("anthropic", ["claude-old", "claude-seed", "claude-catch", "shared-model"])
        found = self.by_official(self.run_engine())
        self.assertEqual("openai/shared-model", found[("openai-python-sdk", "shared-model")]["model_key"])
        self.assertEqual("anthropic/shared-model", found[("anthropic-sdk-python", "shared-model")]["model_key"])

    def test_key_collision_with_seed_is_quarantined(self) -> None:
        seed = [*SEED, seed_record("openai/gpt-pointer", "OpenAI", "gpt-pointer-2026-01-01")]
        self.advance("openai", ["gpt-old", "gpt-seed", "gpt-catch", "gpt-pointer"])
        result = self.run_engine(seed=seed)
        item = self.by_official(result)[("openai-python-sdk", "gpt-pointer")]
        self.assertEqual((STATUS_PENDING, "KEY_COLLISION", None), (item["identity_status"], item["status_reason"], item["model_key"]))
        self.assertIn(("KEY_COLLISION", "gpt-pointer"), {(item.code, item.subject) for item in result.exceptions})

    def test_ambiguous_seed_is_quarantined(self) -> None:
        seed = [*SEED, seed_record("openai/twin-a", "OpenAI", "gpt-twin"), seed_record("openai/twin-b", "OpenAI", "gpt-twin")]
        self.advance("openai", ["gpt-old", "gpt-seed", "gpt-catch", "gpt-twin"])
        item = self.by_official(self.run_engine(seed=seed))[("openai-python-sdk", "gpt-twin")]
        self.assertEqual((STATUS_PENDING, "AMBIGUOUS_SEED"), (item["identity_status"], item["status_reason"]))

    def test_burst_limit_and_explicit_acceptance(self) -> None:
        burst = [f"gpt-burst-{index}" for index in range(11)]
        self.advance("openai", ["gpt-old", "gpt-seed", "gpt-catch", *burst])
        found = self.by_official(self.run_engine())
        self.assertTrue(all(found[("openai-python-sdk", value)]["status_reason"] == "BURST_LIMIT" for value in burst))

        def accept(policy_id, official_id):
            return {"action": "ACCEPT_BURST"} if official_id.startswith("gpt-burst-") else None

        found = self.by_official(self.run_engine(exception_for=accept))
        self.assertTrue(all(found[("openai-python-sdk", value)]["identity_status"] == STATUS_ACTIVE for value in burst))

    def test_git_exception_binds_or_rejects_but_cannot_rename(self) -> None:
        self.advance("openai", ["gpt-old", "gpt-seed", "gpt-catch", "gpt-bind", "gpt-reject"])

        def exceptions(policy_id, official_id):
            return {
                "gpt-bind": {"action": "BIND_TO_EXISTING_KEY", "target_model_key": "openai/gpt-seed-model"},
                "gpt-reject": {"action": "REJECT"},
            }.get(official_id)

        result = self.run_engine(exception_for=exceptions)
        found = self.by_official(result)
        self.assertEqual((BINDING_EXCEPTION, "openai/gpt-seed-model"), (found[("openai-python-sdk", "gpt-bind")]["binding"], found[("openai-python-sdk", "gpt-bind")]["model_key"]))
        self.assertEqual(STATUS_REJECTED, found[("openai-python-sdk", "gpt-reject")]["identity_status"])

        previous = {"identities": result.identities}

        def rebind(policy_id, official_id):
            return {"action": "BIND_TO_EXISTING_KEY", "target_model_key": "anthropic/claude-seed"} if official_id == "gpt-catch" else None

        with self.assertRaises(IdentityConflict):
            self.run_engine(exception_for=rebind, previous=previous)

    def test_unratified_identifier_is_opaque_and_later_clears(self) -> None:
        self.advance("openai", ["gpt-old", "gpt-seed", "gpt-catch", "vendor-future-secret-model"], LICENSE="Proprietary.\n")
        result = self.run_engine()
        self.assertNotIn(("openai-python-sdk", "vendor-future-secret-model"), self.by_official(result))
        digest = opaque_identity_digest("ami-source-policy-openai-python-sdk", "vendor-future-secret-model")
        self.assertEqual([digest], [entry["opaque_identity_digest"] for entry in result.pending])
        self.assertEqual({"vendor-future-secret-model", "openai/vendor-future-secret-model"}, result.forbidden_raw)
        self.assertNotIn("vendor-future-secret-model", repr(result.pending))

        self.advance("openai", ["gpt-old", "gpt-seed", "gpt-catch", "vendor-future-secret-model"], LICENSE=license_text(2030, "OpenAI"))
        cleared = self.run_engine(previous={"pending": result.pending})
        item = self.by_official(cleared)[("openai-python-sdk", "vendor-future-secret-model")]
        self.assertEqual(STATUS_ACTIVE, item["identity_status"])
        self.assertEqual([], cleared.pending)
        self.assertEqual(set(), cleared.forbidden_raw)
        self.assertEqual([], cleared.human_recovery_digests)

    def test_pending_that_disappears_upstream_requires_human_recovery(self) -> None:
        self.advance("openai", ["gpt-old", "gpt-seed", "gpt-catch", "gpt-secret"], LICENSE="Proprietary.\n")
        first = self.run_engine()
        self.advance("openai", ["gpt-old", "gpt-seed", "gpt-catch"], LICENSE=license_text(2030, "OpenAI"))

        def cursors(result):
            return {source: value["last_path_commit"] for source, value in result.cursors.items()}

        second = self.run_engine(previous={"pending": first.pending, "cursors": first.cursors}, boundaries=cursors(first))
        third = self.run_engine(previous={"pending": second.pending, "cursors": second.cursors}, boundaries=cursors(second))
        self.assertEqual([first.pending[0]["opaque_identity_digest"]], third.human_recovery_digests)
        self.assertIn("HUMAN_RECOVERY_REQUIRED", {item.code for item in third.exceptions})
        self.assertEqual([], third.pending)

    def test_upstream_removal_or_rename_keeps_identity_without_inferred_relation(self) -> None:
        self.advance("openai", ["gpt-old", "gpt-seed", "gpt-catch", "gpt-before"])
        first = self.run_engine()
        self.advance("openai", ["gpt-old", "gpt-seed", "gpt-catch", "gpt-after"])
        second = self.run_engine(previous={"identities": first.identities})
        found = self.by_official(second)
        self.assertFalse(found[("openai-python-sdk", "gpt-before")]["listed_at_cursor"])
        self.assertTrue(found[("openai-python-sdk", "gpt-after")]["listed_at_cursor"])
        self.assertEqual("openai/gpt-before", found[("openai-python-sdk", "gpt-before")]["model_key"])
        self.assertEqual("openai/gpt-after", found[("openai-python-sdk", "gpt-after")]["model_key"])
        self.assertGreaterEqual(len(second.identities), len(first.identities))

    def test_seed_records_are_never_mutated(self) -> None:
        seed = copy.deepcopy(SEED)
        self.advance("openai", ["gpt-old", "gpt-seed", "gpt-catch", "gpt-4.1", "gpt-new"])
        self.run_engine(seed=seed)
        self.assertEqual(SEED, seed)

    def test_suspended_source_preserves_previous_identities(self) -> None:
        first = self.run_engine()
        self.policies["openai-python-sdk"] = dict(self.world["openai_policy"], status="SUSPENDED")
        self.world["openai_policy"] = self.policies["openai-python-sdk"]
        second = self.run_engine(previous={"identities": first.identities})
        self.assertEqual({item["identity_id"] for item in first.identities}, {item["identity_id"] for item in second.identities})
        self.assertIn("SOURCE_SUSPENDED", {item.code for item in second.exceptions})


if __name__ == "__main__":
    unittest.main()
