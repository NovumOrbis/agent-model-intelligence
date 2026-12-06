from __future__ import annotations

import copy
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from src.foundation import (
    FoundationError,
    FoundationQueryCore,
    FoundationSnapshot,
    _digest_payload,
    _snapshot_content_digest,
    _snapshot_digest_components,
    _stable_json,
    _write_json,
)
from src.foundation_cli import main as cli_main
from src.foundation_skill import FoundationSkill
from src.contract_validation import lint_prohibited_fields, sorted_findings


PROJECT_ROOT = Path(__file__).resolve().parents[1]
ARTIFACT_ROOT = PROJECT_ROOT / "fixtures" / "foundation" / "synthetic_artifact"


class FoundationTests(unittest.TestCase):
    def make_snapshot(self, root: Path, *, generated_at: str = "2026-08-11T00:00:00Z") -> FoundationSnapshot:
        return FoundationSnapshot.from_artifact_directory(
            artifact_root=ARTIFACT_ROOT,
            output_root=root,
            generated_at=generated_at,
        )

    def test_snapshot_is_deterministic_and_pinned(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            first = self.make_snapshot(root)
            second = self.make_snapshot(root, generated_at="2026-08-12T00:00:00Z")
            self.assertNotEqual(first.snapshot_id, second.snapshot_id)
            self.assertEqual(first.content_digest, second.content_digest)
            self.assertNotEqual(first.snapshot_digest, second.snapshot_digest)
            loaded = FoundationSnapshot.load_current(root)
            self.assertEqual(second.content_digest, loaded.content_digest)
            self.assertEqual(second.snapshot_id, loaded.snapshot_id)
            self.assertEqual("none", loaded.manifest["mapping_version"])

    def test_full_integrity_material_and_identity_are_exact(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            snapshot = self.make_snapshot(Path(temporary))
            manifest = snapshot.manifest
            material = {
                "snapshot_integrity_version": "1",
                "content_digest": manifest["content_digest"],
                "commit_sha": manifest["commit_sha"],
                "schema_version": manifest["schema_version"],
                "mapping_version": manifest["mapping_version"],
                "generated_at": manifest["generated_at"],
                "sources": manifest["sources"],
                "counts": manifest["counts"],
                "prev_snapshot_id": manifest["prev_snapshot_id"],
            }
            expected_digest = _digest_payload(material)
            self.assertEqual("1", manifest["snapshot_integrity_version"])
            self.assertEqual(expected_digest, snapshot.snapshot_digest)
            self.assertEqual(
                "snapshot-v2-" + expected_digest.removeprefix("sha256:"),
                snapshot.snapshot_id,
            )
            self.assertEqual("FULL_SNAPSHOT_INTEGRITY", snapshot.integrity_classification)
            self.assertEqual(expected_digest, snapshot.info()["snapshot_digest"])

    def test_full_integrity_manifest_tampering_fails_closed(self) -> None:
        mutations = {
            "generated_at": lambda manifest: manifest.__setitem__("generated_at", "2026-08-12T00:00:00Z"),
            "commit_sha": lambda manifest: manifest.__setitem__("commit_sha", "tampered-sha"),
            "prev_snapshot_id": lambda manifest: manifest.__setitem__("prev_snapshot_id", "snapshot-v2-tampered"),
            "counts": lambda manifest: manifest["counts"].__setitem__("models", manifest["counts"]["models"] + 1),
            "source_summary": lambda manifest: manifest["sources"][0].__setitem__("status", "partial"),
            "snapshot_digest": lambda manifest: manifest.__setitem__("snapshot_digest", "sha256:" + "0" * 64),
            "snapshot_id": lambda manifest: manifest.__setitem__("snapshot_id", "snapshot-v2-" + "0" * 64),
        }
        for label, mutate in mutations.items():
            with self.subTest(field=label), tempfile.TemporaryDirectory() as temporary:
                snapshot = self.make_snapshot(Path(temporary))
                manifest_path = snapshot.root / "manifest.json"
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                mutate(manifest)
                manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
                with self.assertRaisesRegex(FoundationError, "SNAPSHOT_INVALID"):
                    FoundationSnapshot.load(snapshot.root)

    def test_shared_snapshot_resolver_supports_latest_pinned_and_direct_selection(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            snapshot = self.make_snapshot(root)
            pointer = {
                "channel": "stable",
                "snapshot_id": snapshot.snapshot_id,
                "content_digest": snapshot.content_digest,
                "snapshot_digest": snapshot.snapshot_digest,
                "published_at": "2026-08-11T00:00:00Z",
                "schema_version": "1.2.0",
            }
            latest = root / "channels" / "latest.json"
            latest.parent.mkdir(exist_ok=True)
            latest.write_text(json.dumps(pointer), encoding="utf-8")

            for selected in (
                FoundationSnapshot.resolve(snapshot_root=root),
                FoundationSnapshot.resolve(snapshot_root=root, snapshot_id=snapshot.snapshot_id),
                FoundationSnapshot.resolve(snapshot_path=snapshot.root),
                FoundationSnapshot.resolve(
                    snapshot_root=root,
                    snapshot_id=snapshot.snapshot_id,
                    expected_content_digest=snapshot.content_digest,
                ),
            ):
                self.assertEqual(snapshot.snapshot_id, selected.snapshot_id)
                self.assertEqual(snapshot.content_digest, selected.content_digest)

            self.assertEqual(
                snapshot,
                FoundationSnapshot.resolve(
                    snapshot_root=root,
                    snapshot_id=snapshot.snapshot_id,
                    expected_snapshot_digest=snapshot.snapshot_digest,
                ),
            )
            with self.assertRaisesRegex(FoundationError, "expected snapshot digest"):
                FoundationSnapshot.resolve(
                    snapshot_root=root,
                    snapshot_id=snapshot.snapshot_id,
                    expected_snapshot_digest="sha256:" + "0" * 64,
                )

    def test_snapshot_resolver_integrity_failures_do_not_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            snapshot = self.make_snapshot(root)
            latest = root / "channels" / "latest.json"
            latest.parent.mkdir(exist_ok=True)
            valid_pointer = {
                "channel": "stable",
                "snapshot_id": snapshot.snapshot_id,
                "content_digest": snapshot.content_digest,
                "snapshot_digest": snapshot.snapshot_digest,
                "published_at": "2026-08-11T00:00:00Z",
                "schema_version": "1.2.0",
            }

            with self.assertRaisesRegex(FoundationError, "expected content digest"):
                FoundationSnapshot.resolve(
                    snapshot_root=root,
                    snapshot_id=snapshot.snapshot_id,
                    expected_content_digest="sha256:" + "0" * 64,
                )
            with self.assertRaisesRegex(FoundationError, "snapshot directory not found"):
                FoundationSnapshot.resolve(snapshot_root=root, snapshot_id="snapshot-missing")

            latest.write_text("{ malformed", encoding="utf-8")
            with self.assertRaisesRegex(FoundationError, "cannot read JSON"):
                FoundationSnapshot.resolve(snapshot_root=root)

            latest.write_text(json.dumps({**valid_pointer, "snapshot_id": "snapshot-missing"}), encoding="utf-8")
            with self.assertRaisesRegex(FoundationError, "snapshot directory not found"):
                FoundationSnapshot.resolve(snapshot_root=root)

            latest.write_text(json.dumps(valid_pointer), encoding="utf-8")
            data_path = snapshot.root / "data.json"
            data = json.loads(data_path.read_text(encoding="utf-8"))
            data["model_records"][0]["display_name"] = "tampered"
            data_path.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaisesRegex(FoundationError, "content digest does not match data"):
                FoundationSnapshot.resolve(snapshot_root=root)

    def test_invalid_canonical_latest_never_falls_back_to_valid_legacy_current(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            snapshot = self.make_snapshot(root)
            latest = root / "channels" / "latest.json"
            latest.parent.mkdir(exist_ok=True)
            legacy_pointer = {
                "channel": "stable",
                "snapshot_id": snapshot.snapshot_id,
                "content_digest": snapshot.content_digest,
                "snapshot_digest": snapshot.snapshot_digest,
                "published_at": "2026-08-11T00:00:00Z",
                "schema_version": "1.2.0",
            }
            (root / "CURRENT.json").write_text(json.dumps(legacy_pointer), encoding="utf-8")
            latest.write_text(json.dumps({"channel": "stable"}), encoding="utf-8")

            with self.assertRaisesRegex(FoundationError, "invalid canonical latest pointer"):
                FoundationSnapshot.resolve(snapshot_root=root)

    def test_create_promotes_through_canonical_pointer_and_is_never_shadowed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            first = self.make_snapshot(root, generated_at="2026-08-11T00:00:00Z")
            latest = root / "channels" / "latest.json"
            self.assertTrue(latest.is_file())
            self.assertFalse((root / "CURRENT.json").exists())
            self.assertEqual("2026-08-11T00:00:00Z", json.loads(latest.read_text(encoding="utf-8"))["published_at"])
            second = self.make_snapshot(root, generated_at="2026-08-12T00:00:00Z")
            self.assertNotEqual(first.snapshot_id, second.snapshot_id)
            self.assertEqual(second.snapshot_id, FoundationSnapshot.resolve(snapshot_root=root).snapshot_id)

    def test_legacy_current_is_read_only_when_no_canonical_pointer_exists(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            snapshot = FoundationSnapshot.from_artifact_directory(
                artifact_root=ARTIFACT_ROOT, output_root=root, generated_at="2026-08-11T00:00:00Z", set_current=False,
            )
            (root / "CURRENT.json").write_text(json.dumps({
                "channel": "stable",
                "snapshot_id": snapshot.snapshot_id,
                "content_digest": snapshot.content_digest,
                "snapshot_digest": snapshot.snapshot_digest,
                "published_at": "2026-08-11T00:00:00Z",
                "schema_version": "1.2.0",
            }), encoding="utf-8")
            self.assertEqual(snapshot.snapshot_id, FoundationSnapshot.resolve(snapshot_root=root).snapshot_id)

    def test_snapshot_selector_conflicts_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            snapshot = self.make_snapshot(root)
            with self.assertRaisesRegex(FoundationError, "snapshot-path cannot be combined"):
                FoundationSnapshot.resolve(
                    snapshot_path=snapshot.root,
                    snapshot_root=root,
                    snapshot_id=snapshot.snapshot_id,
                )
            with self.assertRaisesRegex(FoundationError, "expected-content-digest requires snapshot-id"):
                FoundationSnapshot.resolve(snapshot_root=root, expected_content_digest=snapshot.content_digest)

    def test_c2_legacy_1_1_snapshot_loads_with_historical_digest_domain(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            source = self.make_snapshot(Path(temporary) / "source")
            historical_names = _snapshot_digest_components("1.1.0")
            historical_objects = {name: copy.deepcopy(source.objects[name]) for name in historical_names}
            manifest = copy.deepcopy(source.manifest)
            manifest["schema_version"] = "1.1.0"
            manifest["content_digest"] = _digest_payload(historical_objects)
            manifest["snapshot_id"] = "snapshot-" + manifest["content_digest"].removeprefix("sha256:")[:16]
            manifest.pop("snapshot_integrity_version", None)
            manifest.pop("snapshot_digest", None)
            for source_row in manifest["sources"]:
                for field_name in ("adapter_version", "payload_digest", "record_count", "pending_count"):
                    source_row.pop(field_name, None)
            manifest["counts"].pop("pending", None)
            snapshot_dir = Path(temporary) / "legacy" / "snapshots" / manifest["snapshot_id"]
            snapshot_dir.mkdir(parents=True)
            (snapshot_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            (snapshot_dir / "data.json").write_text(json.dumps(historical_objects), encoding="utf-8")

            loaded = FoundationSnapshot.load(snapshot_dir)
            self.assertEqual("1.1.0", loaded.manifest["schema_version"])
            self.assertEqual(manifest["content_digest"], loaded.content_digest)
            self.assertEqual([], loaded.objects["pending_evidence"])

    def test_c2_legacy_1_1_snapshot_tamper_still_fails(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            source = self.make_snapshot(Path(temporary) / "source")
            historical_names = _snapshot_digest_components("1.1.0")
            historical_objects = {name: copy.deepcopy(source.objects[name]) for name in historical_names}
            manifest = copy.deepcopy(source.manifest)
            manifest["schema_version"] = "1.1.0"
            manifest["content_digest"] = _digest_payload(historical_objects)
            manifest["snapshot_id"] = "snapshot-" + manifest["content_digest"].removeprefix("sha256:")[:16]
            manifest.pop("snapshot_integrity_version", None)
            manifest.pop("snapshot_digest", None)
            for source_row in manifest["sources"]:
                for field_name in ("adapter_version", "payload_digest", "record_count", "pending_count"):
                    source_row.pop(field_name, None)
            manifest["counts"].pop("pending", None)
            historical_objects["model_records"][0]["display_name"] = "Tampered"
            snapshot_dir = Path(temporary) / "legacy" / "snapshots" / manifest["snapshot_id"]
            snapshot_dir.mkdir(parents=True)
            (snapshot_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            (snapshot_dir / "data.json").write_text(json.dumps(historical_objects), encoding="utf-8")

            with self.assertRaisesRegex(FoundationError, "content digest does not match data"):
                FoundationSnapshot.load(snapshot_dir)

    def test_c2_empty_and_nonempty_1_2_pending_digest_domains_are_valid(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            empty = self.make_snapshot(Path(temporary) / "empty")
            loaded_empty = FoundationSnapshot.load(empty.root)
            self.assertEqual(
                _snapshot_content_digest(loaded_empty.objects, "1.2.0"),
                loaded_empty.content_digest,
            )

            pending = json.loads((PROJECT_ROOT / "fixtures/schema/valid/pending_evidence.json").read_text(encoding="utf-8"))
            provenance = json.loads((PROJECT_ROOT / "fixtures/schema/valid/provenance_1_2.json").read_text(encoding="utf-8"))
            provenance["provenance_ref"] = pending["provenance_ref"]
            provenance["source_id"] = "synthetic-source-id-001"
            objects = {name: [] for name in (
                "model_records", "observations", "provenance", "conflicts", "unresolved_identities", "pending_evidence"
            )}
            duplicate = copy.deepcopy(pending)
            duplicate["fetched_at"] = "2026-08-12T00:00:00Z"
            objects["pending_evidence"] = [pending, duplicate]
            objects["provenance"] = [provenance]
            nonempty = FoundationSnapshot.create(
                output_root=Path(temporary) / "nonempty",
                objects=objects,
                generated_at="2026-08-12T00:00:00Z",
                set_current=False,
            )
            loaded_nonempty = FoundationSnapshot.load(nonempty.root)
            self.assertEqual(1, loaded_nonempty.manifest["counts"]["pending"])
            self.assertEqual(
                _snapshot_content_digest(loaded_nonempty.objects, "1.2.0"),
                loaded_nonempty.content_digest,
            )

            conflict = copy.deepcopy(pending)
            conflict["metric"]["value"] += 0.01
            objects["pending_evidence"] = [pending, conflict]
            with self.assertRaisesRegex(FoundationError, "pending evidence identity collision"):
                FoundationSnapshot.create(
                    output_root=Path(temporary) / "conflict",
                    objects=objects,
                    generated_at="2026-08-12T00:00:00Z",
                    set_current=False,
                )

    def test_c2_digest_domain_is_explicitly_version_specific(self) -> None:
        self.assertNotIn("pending_evidence", _snapshot_digest_components("1.1.0"))
        self.assertIn("pending_evidence", _snapshot_digest_components("1.2.0"))
        with tempfile.TemporaryDirectory() as temporary:
            source = self.make_snapshot(Path(temporary))
            historical = {name: source.objects[name] for name in _snapshot_digest_components("1.1.0")}
            current = {**historical, "pending_evidence": []}
            self.assertNotEqual(
                _snapshot_content_digest(historical, "1.1.0"),
                _snapshot_content_digest(current, "1.2.0"),
            )

    def test_tampered_snapshot_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            snapshot = self.make_snapshot(Path(temporary))
            data_path = snapshot.root / "data.json"
            data = json.loads(data_path.read_text(encoding="utf-8"))
            data["model_records"][0]["display_name"] = "Tampered"
            data_path.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaisesRegex(Exception, "SNAPSHOT_INVALID"):
                FoundationSnapshot.load(snapshot.root)

    def test_factual_queries_preserve_unknowns_and_unresolved(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            core = FoundationQueryCore(self.make_snapshot(Path(temporary)))
            listed = core.models_list()
            self.assertEqual("OK", listed["status"])
            self.assertEqual(2, len(listed["data"]))
            shown = core.model_show("synthetic-labs/reasoner-1")
            self.assertEqual("unknown", shown["data"]["surfaces"][0]["availability"])
            compared = core.models_compare(["synthetic-labs/reasoner-1", "synthetic-labs/compact-2"])
            self.assertEqual("FACTUAL_FIELDS_ONLY", compared["data"]["comparison"])
            self.assertNotIn("winner", compared["data"])
            self.assertNotIn("rank", compared["data"])
            unresolved = core.unresolved()
            self.assertEqual(1, len(unresolved["data"]))
            unresolved_one = core.unresolved("Synthetic Reasoner Legacy Label")
            self.assertEqual("IDENTITY_UNRESOLVED", unresolved_one["status"])

    def test_observation_provenance_and_conflict_inspection(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            core = FoundationQueryCore(self.make_snapshot(Path(temporary)))
            observations = core.observations_list()
            self.assertEqual("RAW_ADVISORY_ONLY", observations["data"]["presentation"])
            self.assertEqual("EXCLUDED_UNTIL_INTELLIGENCE_GATE", observations["data"]["task_fit_use"])
            self.assertEqual("OK", core.observation_show("obs-synthetic-foundation")["status"])
            self.assertEqual("OK", core.provenance("prov-synthetic-observation")["status"])
            self.assertEqual(1, len(core.conflicts()["data"]))

    def test_intelligence_operations_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            core = FoundationQueryCore(self.make_snapshot(Path(temporary)))
            for operation in ("recommend", "rank", "task-fit", "assign-role", "stack"):
                with self.subTest(operation=operation):
                    result = core.dispatch(operation)
                    self.assertEqual("UNSUPPORTED_FOUNDATION_OPERATION", result["status"])
                    self.assertEqual("UNSUPPORTED_FOUNDATION_OPERATION", result["reason_code"])
                    self.assertEqual([], sorted_findings(lint_prohibited_fields(result)))

    def test_explain_missing_evidence_is_explicit(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            core = FoundationQueryCore(self.make_snapshot(Path(temporary)))
            result = core.explain("synthetic-labs/reasoner-1")
            self.assertEqual("synthetic-labs/reasoner-1", result["data"]["model_key"])
            self.assertIn("task_fit", result["data"]["insufficient_for"])
            self.assertEqual(0, result["data"]["evidence"]["capability_evidence"])

    def test_skill_uses_shared_core_and_has_no_local_result_logic(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            core = FoundationQueryCore(self.make_snapshot(Path(temporary)))
            skill = FoundationSkill(core)
            result = skill.handle({"operation": "models.list", "arguments": {}})
            self.assertEqual(core.models_list(), result)
            blocked = skill.handle("Which model should I use for repo-level coding?")
            self.assertEqual("UNSUPPORTED_FOUNDATION_OPERATION", blocked["status"])
            factual = skill.handle("synthetic-labs/reasoner-1")
            self.assertEqual("OK", factual["status"])

    def test_advisory_paraphrases_fail_closed_structurally(self) -> None:
        requests = (
            "Pick one of A and B for this repo.",
            "Which should handle implementation?",
            "Order these by suitability.",
            "Who should plan and who should review?",
            "Choose a model for a large refactor.",
            "Which option would you deploy?",
            "Give me the strongest choice.",
            "Select the most appropriate one.",
            "Assign models to planner and reviewer.",
            "Build me a good Agent Stack.",
        )
        with tempfile.TemporaryDirectory() as temporary:
            skill = FoundationSkill(FoundationQueryCore(self.make_snapshot(Path(temporary))))
            for request in requests:
                with self.subTest(request=request):
                    result = skill.handle(request)
                    self.assertEqual("UNSUPPORTED_FOUNDATION_OPERATION", result["status"])
                    self.assertEqual("UNSUPPORTED_FOUNDATION_OPERATION", result["reason_code"])
                    self.assertNotIn("data", result)
                    self.assertEqual([], sorted_findings(lint_prohibited_fields(result)))

    def test_structured_dispatch_rejects_ambiguous_arguments(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            core = FoundationQueryCore(self.make_snapshot(Path(temporary)))
            result = core.dispatch("models.show", model_key="synthetic-labs/reasoner-1", extra="ignored")
            self.assertEqual("UNSUPPORTED_FOUNDATION_OPERATION", result["status"])
            self.assertEqual("UNSUPPORTED_FOUNDATION_OPERATION", result["reason_code"])

    def test_core_cli_skill_share_structural_boundary(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            core = FoundationQueryCore(self.make_snapshot(root))
            skill = FoundationSkill(core)
            core_result = core.dispatch("models.show", model_key="synthetic-labs/reasoner-1")
            skill_result = skill.handle({"operation": "models.show", "arguments": {"model_key": "synthetic-labs/reasoner-1"}})
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(0, cli_main(["--snapshot-root", str(root), "--json", "models", "show", "synthetic-labs/reasoner-1"]))
            cli_result = json.loads(output.getvalue())
            self.assertEqual(core_result, skill_result)
            self.assertEqual(core_result, cli_result)

            blocked_results = [
                core.dispatch("recommend"),
                skill.handle("Pick one of A and B for this repo."),
            ]
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(0, cli_main(["--snapshot-root", str(root), "--json", "recommend", "repo-level-coding"]))
            blocked_results.append(json.loads(output.getvalue()))
            self.assertEqual(
                [("UNSUPPORTED_FOUNDATION_OPERATION", "UNSUPPORTED_FOUNDATION_OPERATION")] * 3,
                [(result["status"], result["reason_code"]) for result in blocked_results],
            )

    def test_dangling_provenance_fails_at_snapshot_create(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            valid = self.make_snapshot(Path(temporary) / "valid")
            objects = copy.deepcopy(valid.objects)
            objects["provenance"] = [
                item for item in objects["provenance"] if item["provenance_ref"] != "prov-synthetic-alpha"
            ]
            with self.assertRaisesRegex(FoundationError, "PROVENANCE_MISSING: prov-synthetic-alpha"):
                FoundationSnapshot.create(
                    output_root=Path(temporary) / "invalid",
                    objects=objects,
                    generated_at="2026-08-11T00:00:00Z",
                    set_current=False,
                )

    def test_cross_object_surface_reference_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            valid = self.make_snapshot(Path(temporary) / "valid")
            objects = copy.deepcopy(valid.objects)
            objects["observations"][0]["subject"]["surface_ref"]["surface"] = "missing-surface"
            with self.assertRaisesRegex(FoundationError, "SURFACE_MISSING"):
                FoundationSnapshot.create(
                    output_root=Path(temporary) / "invalid",
                    objects=objects,
                    generated_at="2026-08-11T00:00:00Z",
                    set_current=False,
                )

    @staticmethod
    def _point_observation_at_other_model(objects: dict) -> None:
        observation = objects["observations"][0]
        other = next(
            model for model in objects["model_records"]
            if model["model_key"] != observation["subject"]["model_key"]
        )
        surface = other["surfaces"][0]
        observation["subject"]["model_key"] = other["model_key"]
        observation["subject"]["surface_ref"] = {"surface_kind": surface["surface_kind"], "surface": surface["surface"]}

    def test_observation_and_provenance_model_mismatch_fails_at_create(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            valid = self.make_snapshot(Path(temporary) / "valid")
            objects = copy.deepcopy(valid.objects)
            self._point_observation_at_other_model(objects)
            with self.assertRaisesRegex(FoundationError, "OBSERVATION_PROVENANCE_MODEL_MISMATCH"):
                FoundationSnapshot.create(
                    output_root=Path(temporary) / "invalid",
                    objects=objects,
                    generated_at="2026-08-11T00:00:00Z",
                    set_current=False,
                )

    def test_observation_and_provenance_model_mismatch_fails_at_load(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            snapshot = self.make_snapshot(Path(temporary))
            data_path = snapshot.root / "data.json"
            data = json.loads(data_path.read_text(encoding="utf-8"))
            self._point_observation_at_other_model(data)
            data_path.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaisesRegex(FoundationError, "OBSERVATION_PROVENANCE_MODEL_MISMATCH"):
                FoundationSnapshot.load(snapshot.root)

    def test_unresolved_observation_provenance_is_still_accepted(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            valid = self.make_snapshot(Path(temporary) / "valid")
            objects = copy.deepcopy(valid.objects)
            ref = objects["observations"][0]["provenance_ref"]
            for item in objects["provenance"]:
                if item["provenance_ref"] == ref:
                    item["resolved_to"] = None
            snapshot = FoundationSnapshot.create(
                output_root=Path(temporary) / "unresolved",
                objects=objects,
                generated_at="2026-08-11T00:00:00Z",
                set_current=False,
            )
            self.assertEqual(1, len(snapshot.objects["observations"]))

    ALPHA = "synthetic-labs/reasoner-1"
    ALPHA_PROVENANCE = "prov-synthetic-alpha"
    BETA_PROVENANCE = "prov-synthetic-beta"

    @staticmethod
    def _swap_surface_provenance(objects: dict) -> None:
        first, second = objects["model_records"][0]["surfaces"][0], objects["model_records"][1]["surfaces"][0]
        first["provenance_ref"], second["provenance_ref"] = second["provenance_ref"], first["provenance_ref"]

    @classmethod
    def _alpha(cls, objects: dict) -> dict:
        return next(model for model in objects["model_records"] if model["model_key"] == cls.ALPHA)

    @classmethod
    def _cite_from_alpha(cls, objects: dict, field: str, provenance_ref: str) -> None:
        """Give the alpha record one more provenance reference of the named kind."""

        model = cls._alpha(objects)
        surface = model["surfaces"][0]
        if field == "pricing":
            surface["pricing"] = {
                "input_per_mtok": 1.0,
                "output_per_mtok": 2.0,
                "currency": "USD",
                "scope": "list",
                "as_of": "2026-08-11T00:00:00Z",
                "provenance_ref": provenance_ref,
            }
        elif field == "lifecycle":
            surface["lifecycle"] = [{
                "state": "floor",
                "retires_no_sooner_than": "2027-01-01",
                "announced": None,
                "retires": None,
                "provenance_ref": provenance_ref,
            }]
        else:
            model.setdefault("declared", {})[field] = {"value": 1000, "provenance_ref": provenance_ref}

    MODEL_PROVENANCE_FIELDS = ("pricing", "lifecycle", "context_tokens", "max_output_tokens")

    def _create(self, temporary: str, name: str, objects: dict) -> FoundationSnapshot:
        return FoundationSnapshot.create(
            output_root=Path(temporary) / name,
            objects=objects,
            generated_at="2026-08-11T00:00:00Z",
            set_current=False,
        )

    def test_model_surface_provenance_naming_another_model_fails_at_create(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            valid = self.make_snapshot(Path(temporary) / "valid")
            objects = copy.deepcopy(valid.objects)
            self._swap_surface_provenance(objects)
            with self.assertRaisesRegex(FoundationError, "MODEL_PROVENANCE_MODEL_MISMATCH") as caught:
                self._create(temporary, "invalid", objects)
            # Both swapped records are reported, each at its own path.
            self.assertIn("model_records[0].surfaces[0].provenance_ref", str(caught.exception))
            self.assertIn("model_records[1].surfaces[0].provenance_ref", str(caught.exception))

    def test_model_surface_provenance_naming_another_model_fails_at_load(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            snapshot = self.make_snapshot(Path(temporary))
            data_path = snapshot.root / "data.json"
            data = json.loads(data_path.read_text(encoding="utf-8"))
            self._swap_surface_provenance(data)
            data_path.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaisesRegex(FoundationError, "MODEL_PROVENANCE_MODEL_MISMATCH"):
                FoundationSnapshot.load(snapshot.root)

    def test_every_model_owned_provenance_reference_must_name_its_model(self) -> None:
        for field in self.MODEL_PROVENANCE_FIELDS:
            with self.subTest(field=field), tempfile.TemporaryDirectory() as temporary:
                valid = self.make_snapshot(Path(temporary) / "valid")
                objects = copy.deepcopy(valid.objects)
                self._cite_from_alpha(objects, field, self.BETA_PROVENANCE)
                with self.assertRaisesRegex(FoundationError, "MODEL_PROVENANCE_MODEL_MISMATCH") as caught:
                    self._create(temporary, "invalid", objects)
                self.assertIn(field, str(caught.exception))
                self.assertNotIn("SCHEMA", str(caught.exception))

    def test_model_owned_provenance_naming_its_own_model_is_accepted(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            valid = self.make_snapshot(Path(temporary) / "valid")
            objects = copy.deepcopy(valid.objects)
            for field in self.MODEL_PROVENANCE_FIELDS:
                self._cite_from_alpha(objects, field, self.ALPHA_PROVENANCE)
            snapshot = self._create(temporary, "matching", objects)
            loaded = FoundationSnapshot.load(snapshot.root)
            self.assertEqual(snapshot.content_digest, loaded.content_digest)
            declared = self._alpha(loaded.objects)["declared"]
            self.assertEqual(self.ALPHA_PROVENANCE, declared["context_tokens"]["provenance_ref"])

    def test_unresolved_provenance_shared_by_two_models_is_still_accepted(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            valid = self.make_snapshot(Path(temporary) / "valid")
            objects = copy.deepcopy(valid.objects)
            # One provenance that names no single model, cited by both records
            # and by every model-owned field of one of them.
            for item in objects["provenance"]:
                if item["provenance_ref"] == self.BETA_PROVENANCE:
                    item["resolved_to"] = None
            for model in objects["model_records"]:
                model["surfaces"][0]["provenance_ref"] = self.BETA_PROVENANCE
            for field in self.MODEL_PROVENANCE_FIELDS:
                self._cite_from_alpha(objects, field, self.BETA_PROVENANCE)
            snapshot = self._create(temporary, "shared", objects)
            loaded = FoundationSnapshot.load(snapshot.root)
            self.assertEqual(2, len(loaded.objects["model_records"]))

    def test_missing_model_provenance_keeps_its_existing_finding(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            valid = self.make_snapshot(Path(temporary) / "valid")
            objects = copy.deepcopy(valid.objects)
            self._cite_from_alpha(objects, "pricing", "prov-does-not-exist")
            with self.assertRaisesRegex(FoundationError, "PROVENANCE_MISSING: prov-does-not-exist") as caught:
                self._create(temporary, "invalid", objects)
            self.assertNotIn("MODEL_PROVENANCE_MODEL_MISMATCH", str(caught.exception))

    def test_duplicate_provenance_reference_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            valid = self.make_snapshot(Path(temporary) / "valid")
            objects = copy.deepcopy(valid.objects)
            objects["provenance"].append(copy.deepcopy(objects["provenance"][0]))
            with self.assertRaisesRegex(FoundationError, "PROVENANCE_AMBIGUOUS"):
                FoundationSnapshot.create(
                    output_root=Path(temporary) / "invalid",
                    objects=objects,
                    generated_at="2026-08-11T00:00:00Z",
                    set_current=False,
                )

    def test_snapshot_load_rejects_removed_provenance_object(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            snapshot = self.make_snapshot(Path(temporary))
            data_path = snapshot.root / "data.json"
            data = json.loads(data_path.read_text(encoding="utf-8"))
            data["provenance"] = [
                item for item in data["provenance"] if item["provenance_ref"] != "prov-synthetic-alpha"
            ]
            data_path.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaisesRegex(FoundationError, "PROVENANCE_MISSING: prov-synthetic-alpha"):
                FoundationSnapshot.load(snapshot.root)

    def test_cli_snapshot_queries_and_guard_are_machine_readable(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(0, cli_main(["--snapshot-root", str(root), "--json", "snapshot", "create", "--artifact-dir", str(ARTIFACT_ROOT), "--generated-at", "2026-08-11T00:00:00Z"]))
            created = json.loads(output.getvalue())
            self.assertEqual("1.2.0", created["schema_version"])
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(0, cli_main(["--snapshot-root", str(root), "--json", "recommend", "repo-level-coding"]))
            guarded = json.loads(output.getvalue())
            self.assertEqual("UNSUPPORTED_FOUNDATION_OPERATION", guarded["status"])

    def test_snapshot_input_sorting_does_not_mutate_callers(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            first = self.make_snapshot(Path(temporary))
            objects = copy.deepcopy(first.objects)
            original = list(objects["model_records"])
            objects["model_records"].reverse()
            second = FoundationSnapshot.create(output_root=Path(temporary), objects=objects, generated_at="2026-08-13T00:00:00Z", set_current=False)
            self.assertEqual(first.content_digest, second.content_digest)
            self.assertEqual(original, first.objects["model_records"])

    def test_exact_identity_surface_variants_coalesce_without_display_join(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            alpha = json.loads((ARTIFACT_ROOT / "model_records" / "alpha.json").read_text(encoding="utf-8"))
            variant = copy.deepcopy(alpha)
            variant["display_name"] = "Synthetic Reasoner One (batch)"
            variant["aliases"].append({"source": "synthetic-catalog", "id": "synthetic-labs/reasoner-1:batch", "mapping_basis": "exact_id", "confidence": "HIGH"})
            variant["surfaces"][0]["surface_id"] = "reasoner-1:batch"
            variant["surfaces"][0]["label"] = "Reasoner One batch"
            objects = {name: [] for name in ("model_records", "observations", "provenance", "conflicts", "unresolved_identities")}
            objects["model_records"] = [alpha, variant]
            objects["provenance"] = [json.loads((ARTIFACT_ROOT / "provenance" / "prov-synthetic-alpha.json").read_text(encoding="utf-8"))]
            snapshot = FoundationSnapshot.create(output_root=Path(temporary), objects=objects, generated_at="2026-08-11T00:00:00Z", set_current=False)
            self.assertEqual(1, len(snapshot.objects["model_records"]))
            self.assertEqual(2, len(snapshot.objects["model_records"][0]["surfaces"]))


    def test_json_files_are_written_with_lf_on_every_platform(self) -> None:
        value = {"b": [1, 2], "a": "text"}
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "nested" / "value.json"
            with mock.patch.object(Path, "write_text", autospec=True, side_effect=Path.write_text) as write_text:
                _write_json(path, value)
            # Text mode would turn "\n" into CRLF on Windows unless told not to.
            self.assertEqual("\n", write_text.call_args.kwargs.get("newline"))
            self.assertEqual("utf-8", write_text.call_args.kwargs.get("encoding"))
            self.assertEqual((_stable_json(value) + "\n").encode("utf-8"), path.read_bytes())

    def test_snapshot_and_pointer_bytes_are_canonical_json_with_one_lf(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            snapshot = self.make_snapshot(root)
            written = [snapshot.root / "manifest.json", snapshot.root / "data.json", root / "channels" / "latest.json"]
            for path in written:
                with self.subTest(file=path.name):
                    raw = path.read_bytes()
                    self.assertNotIn(b"\r", raw)
                    self.assertTrue(raw.endswith(b"\n") and not raw.endswith(b"\n\n"))
                    self.assertEqual((_stable_json(json.loads(raw)) + "\n").encode("utf-8"), raw)
            again = self.make_snapshot(root / "again")
            self.assertEqual(snapshot.snapshot_id, again.snapshot_id)
            for name in ("manifest.json", "data.json"):
                self.assertEqual((snapshot.root / name).read_bytes(), (again.root / name).read_bytes())

    def test_observation_source_label_is_not_the_provenance_source(self) -> None:
        # Observation.source is the label the producing path gave the result
        # (a promoted pending row is labelled "pending-promotion/<label>").
        # The acquisition source is Provenance.source_id, reached through
        # provenance_ref, and that is what a snapshot counts sources by.
        with tempfile.TemporaryDirectory() as temporary:
            first = self.make_snapshot(Path(temporary) / "first")
            objects = copy.deepcopy(first.objects)
            observation = objects["observations"][0]
            provenance = next(
                item for item in objects["provenance"] if item["provenance_ref"] == observation["provenance_ref"]
            )
            observation["source"] = "pending-promotion/some-row-label"
            self.assertNotEqual(observation["source"], provenance["source_id"])
            relabelled = FoundationSnapshot.create(
                output_root=Path(temporary) / "second", objects=objects, generated_at="2026-08-11T00:00:00Z"
            )
            self.assertEqual(
                [item["source_id"] for item in first.manifest["sources"]],
                [item["source_id"] for item in relabelled.manifest["sources"]],
            )
            self.assertNotIn("pending-promotion/some-row-label", _stable_json(relabelled.manifest["sources"]))

            objects["observations"][0]["provenance_ref"] = "prov-not-in-this-snapshot"
            with self.assertRaisesRegex(FoundationError, "prov-not-in-this-snapshot"):
                FoundationSnapshot.create(
                    output_root=Path(temporary) / "third", objects=objects, generated_at="2026-08-11T00:00:00Z"
                )


if __name__ == "__main__":
    unittest.main()
