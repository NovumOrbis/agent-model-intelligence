from __future__ import annotations

import copy
import json
import shutil
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from src.canonical_registry import load_canonical_registry
from src.foundation import FoundationSnapshot, _stable_json
from src.public_data_policy import (
    PRIVATE_ALIAS_SOURCE_IDS,
    SURFACE_MODEL_SURFACE,
    PublicDataPolicyError,
    authorize_public_provenance,
)
from src.public_rights_projection import PublicRightsProjectionError, load_and_validate_projection
from scripts.build_public_snapshot import PublicSnapshotError, build_public_snapshot

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATA = PROJECT_ROOT / "data"
REGISTRY = DATA / "public-registry"
PUBLIC_MODELS = {
    "alibaba/qwen2.5-coder-32b-instruct", "alibaba/qwen3-32b", "alibaba/qwq-32b", "google/gemini-exp-1206",
    "openai/gpt-4.1", "openai/gpt-4.1-mini", "openai/gpt-4.1-nano", "openai/gpt-4.5-preview",
    "openai/gpt-4o-2024-08-06", "openai/gpt-4o-2024-11-20", "openai/gpt-4o-mini-2024-07-18",
    "openhands/openhands-lm-32b-v0.1",
}


class PublicDataTests(unittest.TestCase):
    def setUp(self) -> None:
        self.registry = load_canonical_registry(REGISTRY.resolve(), (REGISTRY / "provenance").resolve())
        self.grants = load_and_validate_projection(REGISTRY / "public-rights-projection.json", self.registry.provenance)

    def test_registry_is_exactly_the_reviewed_public_scope(self) -> None:
        self.assertEqual(PUBLIC_MODELS, {record["model_key"] for record in self.registry.model_records})
        self.assertEqual({item["provenance_ref"] for item in self.registry.provenance}, set(self.grants))

    def test_every_registry_provenance_passes_the_public_rights_policy(self) -> None:
        for item in self.registry.provenance:
            with self.subTest(ref=item["provenance_ref"]):
                authorize_public_provenance(item, SURFACE_MODEL_SURFACE, self.grants)

    def test_unprovenanced_curated_labels_are_disclosed_on_every_record(self) -> None:
        for record in self.registry.model_records:
            with self.subTest(model=record["model_key"]):
                self.assertIn("no provenance record", record["editorial_note"])
                for surface in record["surfaces"]:
                    self.assertIsNone(surface["context_tokens"])
                    self.assertIsNone(surface["pricing"])
                    self.assertIsNone(surface["serving_route"])

    def test_committed_snapshot_loads_through_the_canonical_pointer(self) -> None:
        snapshot = FoundationSnapshot.resolve(snapshot_root=DATA / "foundation")
        data = json.loads((snapshot.root / "data.json").read_text(encoding="utf-8"))
        self.assertEqual(PUBLIC_MODELS, {record["model_key"] for record in data["model_records"]})
        self.assertTrue(data["observations"])
        self.assertTrue(all(item["subject"]["model_key"] in PUBLIC_MODELS for item in data["observations"]))
        self.assertTrue(all(item["source"] == "aider-polyglot" for item in data["observations"]))
        self.assertEqual([], data["pending_evidence"])
        self.assertEqual([], data["unresolved_identities"])
        refs = {item["provenance_ref"] for item in data["provenance"]}
        self.assertTrue({item["provenance_ref"] for item in data["observations"]} <= refs)

    def test_ungranted_provenance_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "registry"
            shutil.copytree(REGISTRY, root)
            manifest = json.loads((root / "public-rights-projection.json").read_text(encoding="utf-8"))
            manifest["grants"] = manifest["grants"][1:]
            (root / "public-rights-projection.json").write_text(json.dumps(manifest), encoding="utf-8")
            registry = load_canonical_registry(root.resolve(), (root / "provenance").resolve())
            with self.assertRaises(Exception):
                grants = load_and_validate_projection(root / "public-rights-projection.json", registry.provenance)
                for item in registry.provenance:
                    authorize_public_provenance(item, SURFACE_MODEL_SURFACE, grants)

    def test_builder_refuses_a_field_class_without_a_grant(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "registry"
            shutil.copytree(REGISTRY, root)
            path = sorted((root / "model_records").glob("*.json"))[0]
            record = json.loads(path.read_text(encoding="utf-8"))
            surface = record["surfaces"][0]
            surface["pricing"] = {
                "input_per_mtok": 1.0, "output_per_mtok": 2.0, "currency": "USD", "scope": "list",
                "as_of": "2026-11-15T00:00:00Z", "provenance_ref": surface["provenance_ref"],
            }
            path.write_text(json.dumps(record), encoding="utf-8")
            with self.assertRaisesRegex(PublicRightsProjectionError, "PUBLIC_PROJECTION_COVERAGE"):
                build_public_snapshot(
                    source_output_dir=Path(temporary) / "no-source-needed",
                    model_registry_root=root,
                    provenance_root=root / "provenance",
                    projection_manifest=root / "public-rights-projection.json",
                    output_root=Path(temporary) / "out",
                    generated_at="2026-11-15T22:55:39Z",
                )
            self.assertFalse((Path(temporary) / "out").exists())


    def test_committed_snapshot_files_are_canonical_lf_bytes(self) -> None:
        snapshot = FoundationSnapshot.resolve(snapshot_root=DATA / "foundation")
        paths = [snapshot.root / "manifest.json", snapshot.root / "data.json", DATA / "foundation/channels/latest.json"]
        for path in paths:
            with self.subTest(file=path.name):
                raw = path.read_bytes()
                self.assertNotIn(b"\r", raw)
                self.assertEqual((_stable_json(json.loads(raw)) + "\n").encode("utf-8"), raw)

    def _build_with_extra_alias(self, temporary: str, alias_source: str | None) -> tuple[FoundationSnapshot, Path]:
        def add_alias(root: Path, _artifact: types.SimpleNamespace) -> None:
            path = sorted((root / "model_records").glob("*.json"))[0]
            record = json.loads(path.read_text(encoding="utf-8"))
            record["aliases"].append(
                {"source": alias_source, "id": "NOT-A-PUBLIC-ALIAS", "mapping_basis": "exact_id", "confidence": "HIGH"}
            )
            path.write_text(json.dumps(record), encoding="utf-8")

        return self._build(temporary, add_alias if alias_source is not None else None)

    def _build(self, temporary: str, change=None) -> tuple[FoundationSnapshot, Path]:
        """Run the builder on a copy of the registry; the Aider result is the committed one.

        ``change(registry_root, aider_artifact)`` may alter either before the build.
        """

        committed = FoundationSnapshot.resolve(snapshot_root=DATA / "foundation")
        manifest_source = next(item for item in committed.manifest["sources"] if item["source_id"] == "aider-polyglot")
        aider_provenance = [item for item in committed.objects["provenance"] if item["source_id"] == "aider-polyglot"]
        artifact = types.SimpleNamespace(
            observations=copy.deepcopy(committed.objects["observations"]),
            provenance=copy.deepcopy(aider_provenance),
            pending_evidence=[],
            unresolved_identities=[],
            source_status={"aider-polyglot": "ok"},
            source_metadata={"aider-polyglot": {"rights_ref": manifest_source["rights_ref"]}},
        )
        result = types.SimpleNamespace(fetched_at="2026-11-15T22:55:39Z", source_digest=None)
        root = Path(temporary).resolve() / "registry"
        shutil.copytree(REGISTRY, root)
        if change is not None:
            change(root, artifact)
        output = Path(temporary).resolve() / "out"
        with mock.patch("scripts.build_public_snapshot._aider_artifact", return_value=(result, artifact)):
            snapshot, _ = build_public_snapshot(
                source_output_dir=Path(temporary) / "unused",
                model_registry_root=root,
                provenance_root=root / "provenance",
                projection_manifest=root / "public-rights-projection.json",
                output_root=output,
                generated_at="2026-11-15T22:55:39Z",
            )
        return snapshot, output

    def test_builder_output_for_the_committed_registry_is_unchanged(self) -> None:
        committed = FoundationSnapshot.resolve(snapshot_root=DATA / "foundation")
        with tempfile.TemporaryDirectory() as temporary:
            rebuilt, _ = self._build_with_extra_alias(temporary, None)
            self.assertEqual(committed.content_digest, rebuilt.content_digest)
            self.assertEqual((committed.root / "data.json").read_bytes(), (rebuilt.root / "data.json").read_bytes())

    def test_builder_leaves_out_an_alias_from_a_private_source(self) -> None:
        committed = FoundationSnapshot.resolve(snapshot_root=DATA / "foundation")
        for alias_source in sorted(PRIVATE_ALIAS_SOURCE_IDS):
            with self.subTest(alias_source=alias_source), tempfile.TemporaryDirectory() as temporary:
                rebuilt, _ = self._build_with_extra_alias(temporary, alias_source)
                self.assertNotIn("NOT-A-PUBLIC-ALIAS", (rebuilt.root / "data.json").read_text(encoding="utf-8"))
                self.assertEqual(committed.content_digest, rebuilt.content_digest)

    def test_builder_refuses_an_alias_from_a_restricted_or_unknown_source(self) -> None:
        for alias_source, code in (
            ("openrouter-models", "PUBLIC_RESTRICTED_SOURCE"),
            ("a-source-nobody-reviewed", "PUBLIC_UNKNOWN_SOURCE"),
        ):
            with self.subTest(alias_source=alias_source), tempfile.TemporaryDirectory() as temporary:
                with self.assertRaisesRegex(PublicDataPolicyError, code):
                    self._build_with_extra_alias(temporary, alias_source)
                self.assertFalse((Path(temporary).resolve() / "out").exists())


    def _refused(self, change, error: type[Exception], code: str) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaisesRegex(error, code):
                self._build(temporary, change)
            self.assertFalse((Path(temporary).resolve() / "out").exists())

    @staticmethod
    def _record_path(root: Path, wanted) -> Path:
        return next(
            path for path in sorted((root / "model_records").glob("*.json"))
            if wanted(json.loads(path.read_text(encoding="utf-8")))
        )

    def test_builder_refuses_a_model_the_rights_coverage_check_did_not_see(self) -> None:
        # The coverage check looks only at models with an Aider alias. A model
        # without one could cite a granted provenance record that names no
        # single model and carry a price and a declared size nobody granted.
        def add_uncovered_model(root: Path, _artifact: types.SimpleNamespace) -> None:
            path = self._record_path(root, lambda record: True)
            base = json.loads(path.read_text(encoding="utf-8"))
            ref = base["surfaces"][0]["provenance_ref"]
            provenance_path = next(
                item for item in (root / "provenance").glob("*.json")
                if json.loads(item.read_text(encoding="utf-8"))["provenance_ref"] == ref
            )
            provenance = json.loads(provenance_path.read_text(encoding="utf-8"))
            provenance["resolved_to"] = None
            provenance_path.write_text(json.dumps(provenance), encoding="utf-8")
            extra = copy.deepcopy(base)
            extra["model_key"] = base["model_key"].split("/")[0] + "/not-in-the-projection"
            extra["aliases"] = [
                {"source": sorted(PRIVATE_ALIAS_SOURCE_IDS)[0], "id": "x", "mapping_basis": "exact_id", "confidence": "HIGH"}
            ]
            extra["surfaces"][0]["surface_id"] = "not-in-the-projection"
            extra["surfaces"][0]["pricing"] = {
                "input_per_mtok": 1.0, "output_per_mtok": 2.0, "currency": "USD", "scope": "list",
                "as_of": "2026-11-15T00:00:00Z", "provenance_ref": ref,
            }
            extra["declared"] = {"context_tokens": {"value": 123456, "provenance_ref": ref}}
            (root / "model_records" / "zzz_not-in-the-projection.json").write_text(json.dumps(extra), encoding="utf-8")

        self._refused(add_uncovered_model, PublicSnapshotError, "PUBLIC_SNAPSHOT_MODEL_OUTSIDE_PROJECTION")

    def test_builder_refuses_a_serving_route(self) -> None:
        def add_route(root: Path, _artifact: types.SimpleNamespace) -> None:
            path = self._record_path(root, lambda record: record["surfaces"][0]["surface_kind"] != "local")
            record = json.loads(path.read_text(encoding="utf-8"))
            # The schema lets only an aggregator surface carry a route.
            record["surfaces"][0]["surface_kind"] = "aggregator"
            record["surfaces"][0]["serving_route"] = {"provider": "some-provider", "route_id": "some-route"}
            path.write_text(json.dumps(record), encoding="utf-8")

        self._refused(add_route, PublicDataPolicyError, "ROUTE_INVENTION|PUBLIC_SERVING_ROUTE_NOT_ALLOWED")

    def test_builder_refuses_registry_provenance_that_was_not_curated(self) -> None:
        def mark_ingested(root: Path, _artifact: types.SimpleNamespace) -> None:
            path = sorted((root / "provenance").glob("*.json"))[0]
            provenance = json.loads(path.read_text(encoding="utf-8"))
            provenance["acquisition"] = "INGESTED"
            path.write_text(json.dumps(provenance), encoding="utf-8")

        self._refused(mark_ingested, PublicDataPolicyError, "PUBLIC_ACQUISITION_NOT_ALLOWED")

    def test_builder_refuses_an_observation_labelled_with_another_source(self) -> None:
        def relabel(_root: Path, artifact: types.SimpleNamespace) -> None:
            artifact.observations[0]["source"] = "swe-bench-leaderboard"

        self._refused(relabel, PublicDataPolicyError, "PUBLIC_RESTRICTED_SOURCE")

    def test_builder_refuses_aider_provenance_without_the_reviewed_rights_reference(self) -> None:
        def unreview(_root: Path, artifact: types.SimpleNamespace) -> None:
            for item in artifact.provenance:
                item["rights_ref"] = "L0"

        self._refused(unreview, PublicDataPolicyError, "PUBLIC_RIGHTS_STATE_NOT_ALLOWED")


if __name__ == "__main__":
    unittest.main()
