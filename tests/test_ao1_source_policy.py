from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from src.auto_onboard.guard import (
    ConfidentialityViolation,
    DurableOutputGuard,
    opaque_evidence_digest,
    opaque_identity_digest,
)
from src.auto_onboard.policy import (
    DEFAULT_POLICY_ROOT,
    RATIFICATION_PATH,
    RATIFIED_PATHS,
    PolicyError,
    canonical_sha256,
    load_policy_bundle,
)

CATCHUP = {
    "ami-source-policy-openai-python-sdk": {"gpt-6-astra", "gpt-6-sol", "gpt-6-luna"},
    "ami-source-policy-anthropic-sdk-python": {"claude-opus-5-5", "claude-fable-5-1", "claude-mythos-5-1"},
}


def copy_policy_tree(target: Path) -> Path:
    root = target / "policy"
    shutil.copytree(DEFAULT_POLICY_ROOT, root)
    return root


def rewrite(root: Path, relative: str, mutate) -> None:
    path = root / relative
    value = json.loads(path.read_text(encoding="utf-8"))
    mutate(value)
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def reratify(root: Path) -> None:
    ratification_path = root / RATIFICATION_PATH
    ratification = json.loads(ratification_path.read_text(encoding="utf-8"))
    for entry in ratification["policies"]:
        value = json.loads((root / entry["path"].removeprefix("policy/")).read_text(encoding="utf-8"))
        entry["policy_sha256"] = canonical_sha256(value)
    ratification_path.write_text(json.dumps(ratification, indent=2) + "\n", encoding="utf-8")


class SourcePolicyContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = copy_policy_tree(Path(self.temporary.name))

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def load(self):
        return load_policy_bundle(self.root, allow_temporary_root=True)

    def assert_policy_error(self, code: str) -> None:
        with self.assertRaises(PolicyError) as caught:
            self.load()
        self.assertEqual(code, caught.exception.code, str(caught.exception))

    def test_repository_policy_is_exactly_the_hd1_scope(self) -> None:
        bundle = load_policy_bundle()
        self.assertEqual({"openai-python-sdk", "anthropic-sdk-python"}, set(bundle.sources))
        openai = bundle.sources["openai-python-sdk"]
        anthropic = bundle.sources["anthropic-sdk-python"]
        self.assertEqual(("openai", "openai-python", 307213173), (openai["repository"]["owner"], openai["repository"]["name"], openai["repository"]["repository_id"]))
        self.assertEqual("src/openai/types/shared/chat_model.py", openai["approved_path"]["path"])
        self.assertEqual("Apache-2.0", openai["license_policy"]["license_id"])
        self.assertEqual(("anthropics", "anthropic-sdk-python", 590187800), (anthropic["repository"]["owner"], anthropic["repository"]["name"], anthropic["repository"]["repository_id"]))
        self.assertEqual("src/anthropic/types/model.py", anthropic["approved_path"]["path"])
        self.assertEqual("MIT", anthropic["license_policy"]["license_id"])
        for policy in bundle.sources.values():
            self.assertEqual(["model_id", "vendor_identity", "vendor_api_surface_identity"], policy["extracted_fact_classes"])
            self.assertEqual(["model-metadata", "model-surface-metadata"], policy["rights"]["allowed_surface_classes"])
            self.assertEqual("NONE", policy["identity"]["normalization"])
            self.assertEqual(1, policy["identity"]["stability_observations"])
            for forbidden in ("capabilities", "pricing", "context_window", "release_date", "lifecycle", "family", "open_weights"):
                self.assertIn(forbidden, policy["never_extract"])

    def test_catchup_set_is_exactly_the_frozen_six(self) -> None:
        bundle = load_policy_bundle()
        self.assertEqual("FROZEN", bundle.catchup["status"])
        for policy_id, expected in CATCHUP.items():
            self.assertEqual(expected, set(bundle.catchup_ids(policy_id)))
        self.assertEqual(6, len(bundle.catchup["entries"]))
        for deferred in ("gpt-5.5-2026-04-23", "gpt-audio-mini", "gpt-audio-mini-2025-12-15"):
            self.assertNotIn(deferred, bundle.catchup_ids("ami-source-policy-openai-python-sdk"))
            self.assertIn(deferred, bundle.sources["openai-python-sdk"]["baseline"]["historical_id_set"])

    def test_activation_bootstrap_generation_and_scan_bounds(self) -> None:
        activation = load_policy_bundle().activation
        self.assertEqual("ao1-gen-1", activation["bootstrap_generation"])
        self.assertEqual("ami-public-reference-v3-producer-trust-2026-09-27", activation["initial_trust_id"])
        self.assertEqual((90, 91, 400), (
            activation["state_artifact_retention_days"],
            activation["state_search_window_days"],
            activation["state_run_scan_hard_cap"],
        ))

    def test_every_policy_file_is_ratified_by_digest(self) -> None:
        bundle = load_policy_bundle()
        self.assertEqual(len(RATIFIED_PATHS), len(bundle.ratification["policies"]))
        self.assertIn("HD_1=APPROVED_NARROW_SOURCE_POLICY", bundle.ratification["decisions"])

    def test_unratified_edit_fails_closed(self) -> None:
        rewrite(self.root, "sources/openai-python-sdk.json", lambda value: value["identity"].update(max_new_ids_per_upstream_commit=11))
        self.assert_policy_error("POLICY_DIGEST_MISMATCH")

    def test_fact_scope_cannot_expand(self) -> None:
        rewrite(self.root, "sources/openai-python-sdk.json", lambda value: value["extracted_fact_classes"].append("pricing"))
        reratify(self.root)
        self.assert_policy_error("POLICY_SCHEMA_INVALID")

    def test_surface_scope_cannot_expand(self) -> None:
        rewrite(self.root, "sources/openai-python-sdk.json", lambda value: value["rights"]["allowed_surface_classes"].append("model-pricing-metadata"))
        reratify(self.root)
        self.assert_policy_error("POLICY_SCHEMA_INVALID")

    def test_unresolved_rights_ref_is_rejected(self) -> None:
        rewrite(self.root, "sources/openai-python-sdk.json", lambda value: value["rights"].update(rights_ref="L0"))
        reratify(self.root)
        self.assert_policy_error("POLICY_SCHEMA_INVALID")

    def test_normalization_and_multi_observation_are_not_configurable(self) -> None:
        rewrite(self.root, "sources/openai-python-sdk.json", lambda value: value["identity"].update(normalization="CASEFOLD"))
        reratify(self.root)
        self.assert_policy_error("POLICY_SCHEMA_INVALID")

    def test_license_classification_must_match_repository_spdx(self) -> None:
        rewrite(self.root, "sources/openai-python-sdk.json", lambda value: value["license_policy"].update(repository_spdx="MIT"))
        reratify(self.root)
        self.assert_policy_error("SOURCE_LICENSE_CLASSIFICATION_MISMATCH")

    def test_historical_set_digest_is_bound(self) -> None:
        rewrite(self.root, "sources/anthropic-sdk-python.json", lambda value: value["baseline"]["historical_id_set"].remove("claude-opus-5-5"))
        reratify(self.root)
        self.assert_policy_error("SOURCE_HISTORICAL_SET_DIGEST_MISMATCH")

    def test_catchup_cannot_name_a_non_historical_identifier(self) -> None:
        rewrite(self.root, "catchup-v1.json", lambda value: value["entries"].append({"source_policy_id": "ami-source-policy-openai-python-sdk", "official_id": "gpt-99-future"}))
        reratify(self.root)
        self.assert_policy_error("CATCHUP_ID_NOT_HISTORICAL")

    def test_catchup_must_remain_frozen(self) -> None:
        rewrite(self.root, "catchup-v1.json", lambda value: value.update(status="OPEN"))
        reratify(self.root)
        self.assert_policy_error("POLICY_SCHEMA_INVALID")

    def test_predecessor_chain_is_bounded_to_one(self) -> None:
        entry = {
            "trust_id": "old", "workflow_path": ".github/workflows/public-reference-v3.yml",
            "workflow_blob_sha": "a" * 40, "trusted_objects": [{"path": "src", "type": "tree", "sha": "b" * 40}],
            "accepted_artifacts": ["ami-dynamic-state"],
        }
        rewrite(self.root, "state-predecessors-v1.json", lambda value: value["predecessors"].extend([entry, dict(entry, trust_id="older")]))
        reratify(self.root)
        self.assert_policy_error("POLICY_SCHEMA_INVALID")

    def test_extra_or_missing_policy_file_fails(self) -> None:
        (self.root / "sources" / "google.json").write_text("{}", encoding="utf-8")
        self.assert_policy_error("POLICY_TREE_NOT_EXACT")

    def test_symlinked_policy_file_fails(self) -> None:
        target = self.root / "catchup-v1.json"
        moved = Path(self.temporary.name) / "catchup-real.json"
        target.rename(moved)
        os.symlink(moved, target)
        self.assert_policy_error("POLICY_SYMLINK_FORBIDDEN")

    def test_runtime_location_cannot_supply_policy(self) -> None:
        with self.assertRaises(PolicyError) as caught:
            load_policy_bundle(self.root)
        self.assertEqual("POLICY_ROOT_IS_RUNTIME_LOCATION", caught.exception.code)


class DurableOutputGuardTests(unittest.TestCase):
    TOKEN = "vendor/future-secret-model"

    def test_exact_and_embedded_tokens_are_rejected_without_echo(self) -> None:
        guard = DurableOutputGuard([self.TOKEN, "gpt-7"])
        for value in (
            {"a": self.TOKEN},
            {"nested": [{"note": f"saw {self.TOKEN} today"}]},
            {self.TOKEN: 1},
            ["gpt-7"],
            "summary: gpt-7.",
        ):
            with self.subTest(value=repr(value)[:20]):
                with self.assertRaises(ConfidentialityViolation) as caught:
                    guard.check(value)
                self.assertNotIn(self.TOKEN, str(caught.exception))
                self.assertNotIn("gpt-7", str(caught.exception))

    def test_identifier_boundaries_avoid_false_positives(self) -> None:
        guard = DurableOutputGuard(["gpt-7"])
        guard.check({"cleared": ["gpt-7-mini", "xgpt-7", "gpt-70", "gpt-7.5"]})
        with self.assertRaises(ConfidentialityViolation):
            guard.check("openai/gpt-7")

    def test_write_fails_before_any_file_is_created(self) -> None:
        guard = DurableOutputGuard([self.TOKEN])
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "state.json"
            with self.assertRaises(ConfidentialityViolation):
                guard.write_json(path, {"id": self.TOKEN})
            self.assertFalse(path.exists())

    def test_opaque_digests_are_stable_and_domain_separated(self) -> None:
        first = opaque_identity_digest("ami-source-policy-openai-python-sdk", "gpt-7")
        self.assertEqual(first, opaque_identity_digest("ami-source-policy-openai-python-sdk", "gpt-7"))
        self.assertNotEqual(first, opaque_identity_digest("ami-source-policy-anthropic-sdk-python", "gpt-7"))
        self.assertNotIn("gpt-7", first)
        evidence = opaque_evidence_digest("ami-source-policy-openai-python-sdk", "a" * 40, "b" * 40, "c" * 40)
        self.assertTrue(evidence.startswith("sha256:"))
        self.assertNotEqual(first, evidence)


if __name__ == "__main__":
    unittest.main()
