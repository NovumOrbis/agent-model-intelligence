from __future__ import annotations

import copy
import dataclasses
import json
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from scripts.validate_public_rights_ratification import load_ratification_dossier
from src.auto_onboard.continuity import LoadedArtifact, ScanResult
from src.auto_onboard.producer import ProducerInputs, produce, write_outputs
from src.canonical_registry import load_canonical_registry
from src.contract_validation import LocalSchemaValidator
from src.ingest.aider_polyglot import load_fixture
from src.public_reference_v3 import build_seed_plan, load_v3_policy
from src.public_rights_projection import load_and_validate_projection
from src.reference_export_v3 import ReferenceV3ExportError, validate_models_reference_v3_semantics
from tests.ao_fixtures import OPENAI_PATH, literal_module, synthetic_bundle, two_vendor_world, world_clients

PROJECT_ROOT = Path(__file__).resolve().parents[1]
V3_POLICY = load_v3_policy(PROJECT_ROOT / "public" / "public-reference-v3-policy.json")
SCOPE = V3_POLICY["seed_scope"]
REGISTRY_ROOT = PROJECT_ROOT / SCOPE["model_registry_root"]
PROVENANCE_ROOT = PROJECT_ROOT / SCOPE["canonical_provenance_root"]
REGISTRY = load_canonical_registry(REGISTRY_ROOT, PROVENANCE_ROOT)
GRANTS = load_and_validate_projection(PROJECT_ROOT / SCOPE["projection_manifest"], REGISTRY.provenance, require_nonempty=True)
BLOCKED = load_ratification_dossier(PROJECT_ROOT / SCOPE["ratification_dossier"])["blocked_provenance_refs"]
SEED_PLAN = build_seed_plan(model_records=REGISTRY.model_records, canonical_provenance=REGISTRY.provenance,
                            grants=GRANTS, blocked_refs=BLOCKED, policy=V3_POLICY)
NOW = datetime(2026, 10, 10, tzinfo=timezone.utc)
FETCHED_AT = "2026-10-10T00:00:00Z"
SECRET = "vendor-future-secret-model"


def aider_rows(models):
    source = load_fixture(PROJECT_ROOT / "fixtures" / "aider-polyglot", fetched_at=FETCHED_AT)
    rows = list(source.rows)
    template = rows[0]
    for index, model in enumerate(models):
        row = copy.deepcopy(template)
        row["model"] = model
        row["dirname"] = f"2026-10-09-00-00-{index:02d}--v3"
        rows.append(row)
    return dataclasses.replace(source, rows=tuple(rows))


class _V3Harness(unittest.TestCase):
    def setUp(self) -> None:
        self.world = two_vendor_world()
        self.bundle = synthetic_bundle(self.world, activation={"initial_trust_id": "trust-v3-test"})

    def inputs(self, *, scan=None, aider_models=(), clients=None) -> ProducerInputs:
        return ProducerInputs(
            bundle=self.bundle, seed_registry=REGISTRY,
            seed_model_record_paths=sorted((REGISTRY_ROOT / "model_records").glob("*.json")),
            seed_plan=SEED_PLAN, clients=clients or world_clients(self.world), scan=scan or ScanResult(),
            aider_source=lambda: aider_rows(list(aider_models)), trust_id="trust-v3-test",
            producer={"repository": "NovumOrbis/agent-model-intelligence", "run_id": 7, "run_attempt": 1,
                      "event": "schedule", "head_sha": "a" * 40, "trust_id": "trust-v3-test", "workflow_blob_sha": "b" * 40},
            now=NOW, fetched_at=FETCHED_AT, generated_at=FETCHED_AT,
        )

    def run_producer(self, **kwargs):
        result = produce(self.inputs(**kwargs))
        self.assertEqual(0, result.exit_code, result.reason)
        return result, json.loads(result.texts["public"])


class PublicReferenceV3Tests(_V3Harness):
    def test_genesis_publishes_seed_scope_and_reviewed_catchup_with_zero_observations(self) -> None:
        result, reference = self.run_producer()
        self.assertEqual("STATE_BOOTSTRAP", result.continuity)
        self.assertEqual([], LocalSchemaValidator().validate(reference, "models_reference_v3.schema.json"))
        validate_models_reference_v3_semantics(reference)
        keys = {model["model_key"] for model in reference["models"]}
        dynamic = {model["model_key"]: model for model in reference["models"] if model["schema_version"] == "1.3.0"}
        self.assertEqual({"openai/gpt-catch", "anthropic/claude-catch"}, set(dynamic))
        self.assertNotIn("openai/gpt-old", keys)  # deferred historical
        observed = {item["subject"]["model_key"] for item in reference["observations"]}
        self.assertFalse(set(dynamic) & observed)  # public with zero observations
        for model in dynamic.values():
            self.assertEqual(("DISCOVERED", None, None), (model["record_state"], model["family"], model["open_weights"]))
        self.assertEqual(SEED_PLAN.included_keys, keys - set(dynamic))
        self.assertEqual(3, reference["source_status"].__len__())

    def test_future_model_is_public_then_aider_attaches_without_state_change(self) -> None:
        first, _ = self.run_producer()
        state = json.loads(first.texts["state"])
        self.world["openai"].commit({OPENAI_PATH: literal_module("ChatModel", ["gpt-old", "gpt-seed", "gpt-catch", "gpt-future"])})
        scan = ScanResult(states=(LoadedArtifact(7, "a" * 40, "trust-v3-test", "2026-10-09T00:00:00Z", state),), prior_trusted_success=True)
        second, reference = self.run_producer(scan=scan)
        model = next(item for item in reference["models"] if item["model_key"] == "openai/gpt-future")
        self.assertEqual("DISCOVERED", model["record_state"])
        self.assertFalse(any(item["subject"]["model_key"] == "openai/gpt-future" for item in reference["observations"]))
        third, attached = self.run_producer(scan=scan, aider_models=["gpt-future"])
        model = next(item for item in attached["models"] if item["model_key"] == "openai/gpt-future")
        self.assertEqual("DISCOVERED", model["record_state"])
        self.assertIn({"source": "aider-polyglot", "id": "gpt-future", "mapping_basis": "exact_id", "confidence": "HIGH"}, model["aliases"])
        self.assertEqual(1, sum(1 for item in attached["observations"] if item["subject"]["model_key"] == "openai/gpt-future"))

    def test_pending_rights_identity_is_withheld_and_never_serialized(self) -> None:
        self.world["openai"].commit({
            "LICENSE": "Proprietary. All rights reserved.\n",
            OPENAI_PATH: literal_module("ChatModel", ["gpt-old", "gpt-seed", "gpt-catch", SECRET]),
        })
        result, reference = self.run_producer(aider_models=[SECRET])
        self.assertGreaterEqual(reference["rights"]["withheld_dynamic_identity_count"], 1)
        self.assertGreater(result.forbidden_count, 0)
        everything = "".join(result.texts.values()) + result.summary
        self.assertNotIn(SECRET, everything)
        self.assertNotIn(f"openai/{SECRET}", everything)
        exceptions = json.loads(result.texts["exceptions"])
        pending = [item for item in exceptions["items"] if item["code"] == "PENDING_RIGHTS"]
        self.assertEqual(1, len(pending))
        self.assertEqual("OPAQUE", pending[0]["subject_kind"])
        with tempfile.TemporaryDirectory() as temporary:
            write_outputs(result, Path(temporary))
            for path in Path(temporary).rglob("*"):
                if path.is_file():
                    self.assertNotIn(SECRET.encode(), path.read_bytes(), path.name)

    def test_blocked_continuity_publishes_nothing(self) -> None:
        bundle = synthetic_bundle(self.world, activation={"initial_trust_id": "some-other-trust"})
        self.bundle = bundle
        result = produce(self.inputs())
        self.assertEqual(3, result.exit_code)
        self.assertEqual({"exceptions"}, set(result.texts))
        self.assertEqual("STATE_RECOVERY_BLOCKED", json.loads(result.texts["exceptions"])["continuity"])

    def test_upstream_hash_mismatch_fails_closed(self) -> None:
        commit = self.world["openai_policy"]["baseline"]["repository_commit"]
        clients = world_clients(self.world, openai={"tamper": [f"{commit}:{OPENAI_PATH}"]})
        result = produce(self.inputs(clients=clients))
        self.assertEqual(2, result.exit_code)
        self.assertEqual({"exceptions"}, set(result.texts))
        self.assertIn("UPSTREAM_HASH_MISMATCH", result.reason)

    def test_routine_future_model_changes_zero_repository_objects(self) -> None:
        before = subprocess.run(["git", "-C", str(PROJECT_ROOT), "status", "--porcelain"], capture_output=True, text=True, check=True).stdout
        head_tree = subprocess.run(["git", "-C", str(PROJECT_ROOT), "rev-parse", "HEAD^{tree}"], capture_output=True, text=True, check=True).stdout
        self.world["openai"].commit({OPENAI_PATH: literal_module("ChatModel", ["gpt-old", "gpt-seed", "gpt-catch", "gpt-routine"])})
        result, reference = self.run_producer()
        self.assertIn("openai/gpt-routine", {model["model_key"] for model in reference["models"]})
        with tempfile.TemporaryDirectory() as temporary:
            write_outputs(result, Path(temporary) / "out")
        after = subprocess.run(["git", "-C", str(PROJECT_ROOT), "status", "--porcelain"], capture_output=True, text=True, check=True).stdout
        self.assertEqual(before, after)
        self.assertEqual(head_tree, subprocess.run(["git", "-C", str(PROJECT_ROOT), "rev-parse", "HEAD^{tree}"], capture_output=True, text=True, check=True).stdout)

    def test_semantic_validator_rejects_broken_accounting(self) -> None:
        _, reference = self.run_producer()
        for mutate in (
            lambda ref: ref["rights"].update(included_model_count=ref["rights"]["included_model_count"] + 1),
            lambda ref: ref["rights"].update(dynamic_included_model_count=0),
            lambda ref: ref["observations"].append(dict(ref["observations"][0], subject=dict(ref["observations"][0]["subject"], model_key="x/unknown"))),
            lambda ref: next(model for model in ref["models"] if model["schema_version"] == "1.3.0").update(record_state="INTELLIGENCE_SUPPORTED"),
        ):
            broken = copy.deepcopy(reference)
            mutate(broken)
            with self.assertRaises(ReferenceV3ExportError):
                validate_models_reference_v3_semantics(broken)

    def test_output_writer_requires_dedicated_directories(self) -> None:
        result, _ = self.run_producer()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            write_outputs(result, root)
            self.assertEqual({"public", "state", "evidence", "exceptions"}, {path.name for path in root.iterdir()})
            for kind in ("public", "state", "evidence", "exceptions"):
                self.assertEqual(1, len(list((root / kind).iterdir())))


if __name__ == "__main__":
    unittest.main()
