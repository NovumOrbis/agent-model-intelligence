from __future__ import annotations

import copy
import hashlib
import unittest
from pathlib import Path

from src.auto_onboard.discovery import discover_source
from src.auto_onboard.identity import run_identity_engine
from src.auto_onboard.materialize import materialize_identity
from src.auto_onboard.rights import RightsDenied, authorize_dynamic_provenance, evaluate_rights
from src.auto_onboard.upstream import UpstreamError
from tests.ao_fixtures import OPENAI_PATH, literal_module, two_vendor_world

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def blob(path: Path) -> str:
    data = path.read_bytes()
    return hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()


class SourceRightsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.world = two_vendor_world()
        self.world["openai"].commit({OPENAI_PATH: literal_module("ChatModel", ["gpt-old", "gpt-seed", "gpt-catch", "gpt-future"])})
        self.policy = self.world["openai_policy"]
        self.policies = {"openai-python-sdk": self.policy}
        discoveries = {"openai-python-sdk": discover_source(self.policy, self.world["openai"].client(), boundary_path_commit=None)}
        engine = run_identity_engine(policies=self.policies, catchup_ids={self.policy["policy_id"]: frozenset({"gpt-catch"})},
                                     exception_for=lambda *args: None, seed_records=[], discoveries=discoveries)
        self.identities = engine.identities

    def evaluate(self, policies=None, client=None):
        return evaluate_rights(self.identities, policies or self.policies, {"openai-python-sdk": client or self.world["openai"].client()})

    def test_ratified_unchanged_source_is_eligible_after_reverification(self) -> None:
        result = self.evaluate()
        self.assertEqual({"openai/gpt-catch", "openai/gpt-future"}, set(result.eligible_by_key()))
        self.assertTrue(all(item["verdict"] == "ELIGIBLE" for item in result.reverified))

    def test_license_no_longer_approved_withholds(self) -> None:
        changed = copy.deepcopy(self.policy)
        changed["license_policy"]["approved_license_blob_shas"] = ["0" * 40]
        changed["license_policy"]["equivalence"]["normalized_text_sha256"] = "sha256:" + "0" * 64
        result = self.evaluate({"openai-python-sdk": changed})
        self.assertEqual({}, result.eligible)
        self.assertEqual({"LICENSE_UNAPPROVED"}, set(result.withheld.values()))

    def test_unverifiable_evidence_withholds_and_hash_mismatch_fails_closed(self) -> None:
        forged = copy.deepcopy(self.identities)
        for identity in forged:
            identity["first_seen"] = dict(identity["first_seen"], path_blob_sha="9" * 40)
        self.identities = forged
        self.assertEqual({"EVIDENCE_UNVERIFIABLE"}, set(self.evaluate().withheld.values()))
        commit = self.world["openai_policy"]["baseline"]["repository_commit"]
        with self.assertRaises(UpstreamError):
            self.evaluate(client=self.world["openai"].client(tamper=[f"{commit}:{OPENAI_PATH}"]))

    def test_switches_and_revocation(self) -> None:
        for mutate, reason in (
            (lambda policy: policy["rights"].update(automatic_new_model_eligibility=False), "AUTOMATIC_ELIGIBILITY_DISABLED"),
            (lambda policy: policy.update(status="REVOKED"), "SOURCE_POLICY_REVOKED"),
        ):
            changed = copy.deepcopy(self.policy)
            mutate(changed)
            self.assertEqual({reason}, set(self.evaluate({"openai-python-sdk": changed}).withheld.values()))

    def test_generated_provenance_cannot_authorize_itself(self) -> None:
        rights = self.evaluate()
        identity = next(item for item in self.identities if item["official_id"] == "gpt-future")
        _, provenance = materialize_identity(identity, self.policy, fetched_at="2026-10-01T00:00:00Z")
        self.assertEqual("PUBLIC_PERMISSIVE", authorize_dynamic_provenance(provenance, "model-metadata", policies=self.policies, rights=rights))
        cases = (
            (dict(provenance, rights_ref="L0"), "model-metadata", "DYNAMIC_RIGHTS_REF_MISMATCH"),
            (provenance, "model-pricing-metadata", "DYNAMIC_SURFACE_CLASS_NOT_ALLOWED"),
            (dict(provenance, source_id="artificial-analysis-language"), "model-metadata", "DYNAMIC_SOURCE_NOT_RATIFIED"),
            (dict(provenance, resolved_to="openai/gpt-not-eligible"), "model-metadata", "DYNAMIC_IDENTITY_NOT_ELIGIBLE"),
            (dict(provenance, source_snapshot_id="a" * 40), "model-metadata", "DYNAMIC_EVIDENCE_MISMATCH"),
            (dict(provenance, acquisition="CURATED"), "model-metadata", "DYNAMIC_ACQUISITION_MISMATCH"),
        )
        for forged, surface_class, code in cases:
            with self.subTest(code=code):
                with self.assertRaises(RightsDenied) as caught:
                    authorize_dynamic_provenance(forged, surface_class, policies=self.policies, rights=rights)
                self.assertEqual(code, caught.exception.code)

    def test_withheld_identity_provenance_is_denied(self) -> None:
        changed = copy.deepcopy(self.policy)
        changed["rights"]["automatic_new_model_eligibility"] = False
        rights = self.evaluate({"openai-python-sdk": changed})
        identity = next(item for item in self.identities if item["official_id"] == "gpt-future")
        _, provenance = materialize_identity(identity, self.policy, fetched_at="2026-10-01T00:00:00Z")
        with self.assertRaises(RightsDenied):
            authorize_dynamic_provenance(provenance, "model-metadata", policies=self.policies, rights=rights)


if __name__ == "__main__":
    unittest.main()
