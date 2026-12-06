from __future__ import annotations

import hashlib
import json
import unittest
from pathlib import Path

from src.auto_onboard.discovery import discover_source
from src.auto_onboard.identity import run_identity_engine
from src.auto_onboard.materialize import (
    MaterializationError,
    generated_provenance_ref,
    materialize_identity,
)
from src.contract_validation import LocalSchemaValidator
from tests.ao_fixtures import OPENAI_PATH, literal_module, two_vendor_world

PROJECT_ROOT = Path(__file__).resolve().parents[1]
# Blob SHAs of every schema file at the frozen AUTO-ONBOARD baseline (main 1cbc2f3).
LEGACY_SCHEMA_BLOBS = {
    "agent_stack.schema.json": "e719ea6e0ee2d109d4d730be5cce0cf92241efbd",
    "benchmark_semantics.schema.json": "10dae98c7535288d61c3f4fbe309de7960120c6e",
    "capability_evidence.schema.json": "5bf3cab652670be5cabba5ab7b0a263c5dcf31c4",
    "channel_pointer.schema.json": "0eae8594eaec4f5c4b0f4eab229ef68c084cc225",
    "common.schema.json": "63df2e47bb864b2fa4dfc24472cae80c049c7745",
    "conflict.schema.json": "5279db494de52af49ea61ff28d4c79f42c1de2e3",
    "harness_request_v0.schema.json": "ce90d59c669ae55975c19fa8236b0ad8087aed2f",
    "harness_response_v0.schema.json": "9b21dec91cdca90916c6ed610dad0694d19ae8df",
    "mapping_rule.schema.json": "e56c8c98d28715b735df7959af277bfc424b4510",
    "model_record.schema.json": "6b7296dff101a79f060529c7045d552a962fda94",
    "observation.schema.json": "5ce392e9043e0740b7202708fb568ab8c0372a3b",
    "pending_evidence.schema.json": "75ed18a071ba223a7aea9fbd76a65cd6a663dc00",
    "provenance.schema.json": "800a7f7ad88f83ca46133c7b6b340d4ab3c818a1",
    "snapshot_manifest.schema.json": "889de009194270ed10869ff95590e2c454f126be",
    "surface_entry.schema.json": "39ff940f671b4fefa39dbeb2e668989900284e09",
    "unresolved_identity.schema.json": "252761b7868a796469860b353cf8afb5b51ce1f2",
    "weight_record.schema.json": "b9d6b2ebb49916cb5f9591b08844ab7635376a37",
}


def git_blob(path: Path) -> str:
    data = path.read_bytes()
    return hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()


class LegacySchemaFreezeTests(unittest.TestCase):
    def test_every_legacy_schema_is_byte_identical(self) -> None:
        for name, expected in LEGACY_SCHEMA_BLOBS.items():
            with self.subTest(schema=name):
                self.assertEqual(expected, git_blob(PROJECT_ROOT / "schemas" / name))

    def test_model_record_v13_uses_explicit_version_const(self) -> None:
        schema = json.loads((PROJECT_ROOT / "schemas" / "model_record_v1_3.schema.json").read_text(encoding="utf-8"))
        self.assertEqual({"type": "string", "const": "1.3.0"}, schema["properties"]["schema_version"])
        self.assertNotIn("schemaVersion", json.dumps(schema))
        common = json.loads((PROJECT_ROOT / "schemas" / "common.schema.json").read_text(encoding="utf-8"))
        self.assertEqual(["1.1.0", "1.2.0"], common["$defs"]["schemaVersion"]["enum"])


class MaterializationTests(unittest.TestCase):
    def setUp(self) -> None:
        world = two_vendor_world()
        world["openai"].commit({OPENAI_PATH: literal_module("ChatModel", ["gpt-old", "gpt-seed", "gpt-catch", "gpt-future"])})
        self.policy = world["openai_policy"]
        discoveries = {"openai-python-sdk": discover_source(self.policy, world["openai"].client(), boundary_path_commit=None)}
        engine = run_identity_engine(
            policies={"openai-python-sdk": self.policy},
            catchup_ids={self.policy["policy_id"]: frozenset({"gpt-catch"})},
            exception_for=lambda *args: None, seed_records=[], discoveries=discoveries,
        )
        self.identities = {item["official_id"]: item for item in engine.identities}
        self.validator = LocalSchemaValidator()

    def test_every_field_is_sourced_and_nothing_is_fabricated(self) -> None:
        record, provenance = materialize_identity(self.identities["gpt-future"], self.policy, fetched_at="2026-10-01T00:00:00Z")
        self.assertEqual("1.3.0", record["schema_version"])
        self.assertEqual("openai/gpt-future", record["model_key"])
        self.assertEqual("gpt-future", record["display_name"])
        self.assertEqual("OpenAI", record["vendor"])
        self.assertIsNone(record["family"])
        self.assertIsNone(record["open_weights"])
        self.assertIsNone(record["weight_view"])
        self.assertEqual("DISCOVERED", record["record_state"])
        self.assertNotIn("declared", record)
        self.assertNotIn("release", record)
        surface = record["surfaces"][0]
        self.assertEqual(("vendor_api", "api", "gpt-future", "unknown"), (surface["surface_kind"], surface["surface"], surface["surface_id"], surface["availability"]))
        self.assertEqual((None, None, None, []), (surface["pricing"], surface["context_tokens"], surface["serving_route"], surface["lifecycle"]))
        self.assertEqual([{"source": "openai-python-sdk", "id": "gpt-future", "mapping_basis": "exact_id", "confidence": "HIGH"}], record["aliases"])
        self.assertEqual([], self.validator.validate(record, "model_record_v1_3.schema.json"))
        self.assertEqual([], self.validator.validate(provenance, "provenance.schema.json"))

    def test_provenance_binds_immutable_evidence_and_policy(self) -> None:
        identity = self.identities["gpt-future"]
        _, provenance = materialize_identity(identity, self.policy, fetched_at="2026-10-01T00:00:00Z")
        evidence = identity["first_seen"]
        self.assertEqual(evidence["commit"], provenance["source_snapshot_id"])
        self.assertIn(evidence["commit"], provenance["endpoint"])
        self.assertEqual(evidence["path_content_sha256"], provenance["payload_sha256"])
        for value in (evidence["path_blob_sha"], evidence["license_blob_sha"], self.policy["policy_id"],
                      self.policy["policy_version"], str(self.policy["repository"]["repository_id"]),
                      self.policy["approved_path"]["path"]):
            self.assertIn(value, provenance["attribution"])
        self.assertEqual(self.policy["rights"]["rights_ref"], provenance["rights_ref"])
        self.assertEqual(("gpt-future", "openai/gpt-future", 1, "INGESTED"),
                         (provenance["source_identity_seen"], provenance["resolved_to"], provenance["source_tier"], provenance["acquisition"]))

    def test_provenance_ref_is_stable_and_display_independent(self) -> None:
        first = materialize_identity(self.identities["gpt-future"], self.policy, fetched_at="2026-10-01T00:00:00Z")[1]
        second = materialize_identity(self.identities["gpt-future"], self.policy, fetched_at="2027-01-01T00:00:00Z")[1]
        self.assertEqual(first["provenance_ref"], second["provenance_ref"])
        self.assertEqual(generated_provenance_ref(self.policy, "gpt-future"), first["provenance_ref"])
        self.assertNotEqual(first["provenance_ref"], generated_provenance_ref(self.policy, "gpt-catch"))

    def test_bridged_aider_alias_is_exact_and_source_scoped(self) -> None:
        record, _ = materialize_identity(self.identities["gpt-future"], self.policy, fetched_at="2026-10-01T00:00:00Z", aider_labels=("gpt-future",))
        self.assertIn({"source": "aider-polyglot", "id": "gpt-future", "mapping_basis": "exact_id", "confidence": "HIGH"}, record["aliases"])

    def test_version_disjoint_validation(self) -> None:
        record, _ = materialize_identity(self.identities["gpt-future"], self.policy, fetched_at="2026-10-01T00:00:00Z")
        self.assertTrue(self.validator.validate(record, "model_record.schema.json"))
        seed = json.loads(next((PROJECT_ROOT / "data/public-registry/model_records").glob("*.json")).read_text(encoding="utf-8"))
        self.assertEqual([], self.validator.validate(seed, "model_record.schema.json"))
        self.assertTrue(self.validator.validate(seed, "model_record_v1_3.schema.json"))

    def test_only_active_auto_identities_materialize(self) -> None:
        seed_like = dict(self.identities["gpt-future"], binding="SEED_BOUND")
        pending = dict(self.identities["gpt-future"], identity_status="PENDING_IDENTITY", model_key=None)
        for identity in (seed_like, pending):
            with self.assertRaises(MaterializationError):
                materialize_identity(identity, self.policy, fetched_at="2026-10-01T00:00:00Z")


if __name__ == "__main__":
    unittest.main()
