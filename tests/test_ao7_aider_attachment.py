from __future__ import annotations

import copy
import dataclasses
import unittest
from pathlib import Path

from src.auto_onboard.aider_attach import build_attachment_index
from src.auto_onboard.materialize import materialize_identity
from src.ingest.aider_polyglot import load_fixture, normalize_rows
from src.ingest.openrouter import IdentityIndex

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SEED_ROOT = PROJECT_ROOT / "data/public-registry/model_records"
FETCHED_AT = "2026-10-01T00:00:00Z"


def seed_paths() -> list[Path]:
    return sorted(SEED_ROOT.glob("*.json"))


def fixture_with_models(models: list[str]):
    source = load_fixture(PROJECT_ROOT / "fixtures" / "aider-polyglot", fetched_at=FETCHED_AT)
    template = source.rows[0]
    rows = []
    for index, model in enumerate(models):
        row = copy.deepcopy(template)
        row["model"] = model
        row["dirname"] = f"2026-10-01-00-00-{index:02d}--synthetic"
        rows.append(row)
    return dataclasses.replace(source, rows=tuple(rows))


def observed_keys(artifact) -> dict[str, str]:
    return {item["provenance_ref"]: item["subject"]["model_key"] for item in artifact.observations}


class AiderAttachmentTests(unittest.TestCase):
    def attach(self, labels, active, vendors=None):
        return build_attachment_index(
            seed_model_record_paths=seed_paths(), labels=labels, active_exact_ids=active,
            identity_vendor=vendors or {key: "OpenAI" for keys in active.values() for key in keys},
        )

    def test_curated_seed_aliases_attach_identically_to_v2(self) -> None:
        source = load_fixture(PROJECT_ROOT / "fixtures" / "aider-polyglot", fetched_at=FETCHED_AT)
        v2 = normalize_rows(source, IdentityIndex.from_model_records(seed_paths()))
        index, report = self.attach({row["model"] for row in source.rows}, {"gpt-6-astra": {"openai/gpt-6-astra"}})
        v3 = normalize_rows(source, index)
        self.assertEqual(v2.semantic_value(), v3.semantic_value())
        self.assertEqual(1, report.summary()["curated_attach_count"])

    def test_all_12_curated_aliases_resolve_to_the_same_seed_keys(self) -> None:
        curated = IdentityIndex.from_model_records(seed_paths())
        import json

        labels = {alias["id"]: record["model_key"] for path in seed_paths()
                  for record in [json.loads(path.read_text(encoding="utf-8"))]
                  for alias in record["aliases"] if alias["source"] == "aider-polyglot"}
        self.assertEqual(12, len(labels))
        index, report = self.attach(labels, {})
        for label, key in labels.items():
            self.assertEqual(key, index.resolve("aider-polyglot", label).model_key)
            self.assertEqual(key, curated.resolve("aider-polyglot", label).model_key)
        self.assertEqual(12, len(report.curated))

    def test_case_a_exact_unique_authoritative_match_attaches(self) -> None:
        source = fixture_with_models(["gpt-6-astra"])
        index, report = self.attach(["gpt-6-astra"], {"gpt-6-astra": {"openai/gpt-6-astra"}})
        artifact = normalize_rows(source, index)
        self.assertEqual(["openai/gpt-6-astra"], [item["subject"]["model_key"] for item in artifact.observations])
        self.assertEqual({"gpt-6-astra": "openai/gpt-6-astra"}, report.exact)

    def test_case_b_prime_keeps_curated_and_flags_disagreement(self) -> None:
        index, report = self.attach(["gpt-4.1"], {"gpt-4.1": {"openai/gpt-4.1-other"}})
        self.assertEqual("openai/gpt-4.1", index.resolve("aider-polyglot", "gpt-4.1").model_key)
        self.assertEqual(["gpt-4.1"], report.disagreements)

    def test_case_c_display_and_heuristic_lookalikes_stay_unresolved(self) -> None:
        labels = ["GPT-6-ASTRA", "openai/gpt-6-astra", "gpt-6-astra (high)", "GPT 6 Astra", "gpt-6-astra ", "gpt_6_astra"]
        source = fixture_with_models(labels)
        index, report = self.attach(labels, {"gpt-6-astra": {"openai/gpt-6-astra"}})
        artifact = normalize_rows(source, index)
        self.assertEqual([], artifact.observations)
        self.assertEqual(len(labels), len(artifact.pending_evidence))
        self.assertEqual(sorted(labels), report.unresolved)

    def test_case_d_multiple_identities_are_quarantined(self) -> None:
        source = fixture_with_models(["shared-model"])
        index, report = self.attach(["shared-model"], {"shared-model": {"openai/shared-model", "anthropic/shared-model"}})
        artifact = normalize_rows(source, index)
        self.assertEqual([], artifact.observations)
        self.assertEqual(["shared-model"], report.ambiguous)

    def test_unresolved_row_does_not_affect_known_models(self) -> None:
        source = fixture_with_models(["gpt-4o-mini-2024-07-18", "totally unknown label", "gpt-6-astra"])
        index, _ = self.attach(["gpt-4o-mini-2024-07-18", "totally unknown label", "gpt-6-astra"], {"gpt-6-astra": {"openai/gpt-6-astra"}})
        artifact = normalize_rows(source, index)
        self.assertEqual({"openai/gpt-4o-mini-2024-07-18", "openai/gpt-6-astra"}, {item["subject"]["model_key"] for item in artifact.observations})
        self.assertEqual(1, len(artifact.pending_evidence))

    def test_attachment_never_changes_record_state(self) -> None:
        from tests.ao_fixtures import OPENAI_PATH, literal_module, two_vendor_world
        from src.auto_onboard.discovery import discover_source
        from src.auto_onboard.identity import run_identity_engine

        world = two_vendor_world()
        world["openai"].commit({OPENAI_PATH: literal_module("ChatModel", ["gpt-old", "gpt-seed", "gpt-catch", "gpt-future"])})
        policy = world["openai_policy"]
        engine = run_identity_engine(policies={"openai-python-sdk": policy}, catchup_ids={policy["policy_id"]: frozenset()},
                                     exception_for=lambda *a: None, seed_records=[],
                                     discoveries={"openai-python-sdk": discover_source(policy, world["openai"].client(), boundary_path_commit=None)})
        identity = next(item for item in engine.identities if item["official_id"] == "gpt-future")
        record, _ = materialize_identity(identity, policy, fetched_at=FETCHED_AT, aider_labels=("gpt-future",))
        self.assertEqual("DISCOVERED", record["record_state"])


if __name__ == "__main__":
    unittest.main()
