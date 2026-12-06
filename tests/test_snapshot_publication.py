from __future__ import annotations

import copy
import json
import stat
import tempfile
import unittest
from pathlib import Path

from src.foundation import FoundationSnapshot
from src.snapshot_publication import LocalSnapshotPublisher, PublicationError


PROJECT_ROOT = Path(__file__).resolve().parents[1]
ARTIFACT_ROOT = PROJECT_ROOT / "fixtures" / "foundation" / "synthetic_artifact"
PENDING_FIXTURE = PROJECT_ROOT / "fixtures" / "schema" / "valid" / "pending_evidence.json"
PENDING_PROVENANCE_FIXTURE = PROJECT_ROOT / "fixtures" / "schema" / "valid" / "provenance_1_2.json"


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def synthetic_result() -> dict:
    objects: dict[str, list[dict]] = {
        "model_records": [],
        "observations": [],
        "provenance": [],
        "conflicts": [],
        "unresolved_identities": [],
        "pending_evidence": [],
    }
    for collection in objects:
        directory = ARTIFACT_ROOT / collection
        if directory.is_dir():
            objects[collection] = [read_json(path) for path in sorted(directory.glob("*.json"))]
    objects["pending_evidence"] = []
    return {
        **objects,
        "source_status": {
            "synthetic-catalog": "ok",
            "synthetic-eval": "ok",
        },
    }


class SnapshotPublicationTests(unittest.TestCase):
    @staticmethod
    def empty_result(**extra: object) -> dict:
        result = {
            "model_records": [],
            "observations": [],
            "provenance": [],
            "conflicts": [],
            "unresolved_identities": [],
            "pending_evidence": [],
        }
        result.update(extra)
        return result

    @staticmethod
    def pointer_for(snapshot_id: str, content_digest: str) -> dict:
        return {
            "channel": "stable",
            "snapshot_id": snapshot_id,
            "content_digest": content_digest,
            "published_at": "2026-08-12T00:00:00Z",
            "schema_version": "1.2.0",
        }

    def test_source_agnostic_candidate_is_staged_and_promoted_to_accepted_layout(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            base = synthetic_result()
            result = LocalSnapshotPublisher(Path(temporary)).publish(
                {"models": base["model_records"], **{key: value for key, value in base.items() if key != "model_records"}},
                generated_at="2026-08-12T00:00:00Z",
            )

            self.assertEqual("PROMOTED", result.status)
            self.assertTrue(result.snapshot_dir.is_dir())
            self.assertEqual(
                result.snapshot_dir,
                Path(temporary) / "snapshots" / result.snapshot_id,
            )
            self.assertTrue((result.snapshot_dir / "manifest.json").exists())
            self.assertTrue((result.snapshot_dir / "data.json").exists())
            pointer = read_json(Path(temporary) / "channels" / "latest.json")
            self.assertEqual("stable", pointer["channel"])
            self.assertEqual(result.snapshot_id, pointer["snapshot_id"])
            self.assertEqual(result.content_digest, pointer["content_digest"])
            self.assertEqual(result.snapshot_digest, pointer["snapshot_digest"])
            self.assertEqual("1.2.0", pointer["schema_version"])
            source = read_json(result.snapshot_dir / "manifest.json")["sources"]
            self.assertTrue(all(field in source[0] for field in (
                "adapter_version", "payload_digest", "record_count", "pending_count"
            )))

    def test_second_identical_candidate_is_no_change_and_finalized_snapshot_is_read_only(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            publisher = LocalSnapshotPublisher(root)
            first = publisher.publish(synthetic_result(), generated_at="2026-08-12T00:00:00Z")
            pointer_before = (root / "channels" / "latest.json").read_bytes()
            second = publisher.publish(synthetic_result(), generated_at="2026-08-13T00:00:00Z")

            self.assertEqual("NO_CHANGE", second.status)
            self.assertEqual(first.content_digest, second.content_digest)
            self.assertEqual(pointer_before, (root / "channels" / "latest.json").read_bytes())
            self.assertEqual(stat.S_IMODE(first.snapshot_dir.stat().st_mode), 0o555)
            self.assertEqual(stat.S_IMODE((first.snapshot_dir / "data.json").stat().st_mode), 0o444)

    def test_generated_at_only_is_no_change_but_commit_change_is_new_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            publisher = LocalSnapshotPublisher(root)
            first = publisher.publish(synthetic_result(), generated_at="2026-08-12T00:00:00Z", commit_sha="commit-a")
            generated_only = publisher.publish(
                synthetic_result(), generated_at="2026-08-13T00:00:00Z", commit_sha="commit-a"
            )
            self.assertEqual("NO_CHANGE", generated_only.status)
            self.assertEqual(first.snapshot_id, generated_only.snapshot_id)
            self.assertFalse(generated_only.diff["canonical_content_changed"])
            self.assertFalse(generated_only.diff["snapshot_state_changed"])
            changed_commit = publisher.publish(
                synthetic_result(), generated_at="2026-08-14T00:00:00Z", commit_sha="commit-b"
            )
            self.assertEqual("PROMOTED", changed_commit.status)
            self.assertEqual(first.content_digest, changed_commit.content_digest)
            self.assertNotEqual(first.snapshot_digest, changed_commit.snapshot_digest)
            self.assertTrue(changed_commit.diff["snapshot_state_changed"])
            self.assertFalse(changed_commit.diff["canonical_content_changed"])

    def test_source_summary_only_changes_create_integrity_bound_snapshots(self) -> None:
        fields = {
            "status": "partial",
            "as_of": "2026-08-12T00:00:00Z",
            "rights_ref": "L1-reviewed",
            "attribution": "Synthetic catalog revision",
            "adapter_version": "synthetic-adapter-2",
            "payload_digest": "sha256:" + "1" * 64,
            "record_count": 99,
            "pending_count": 7,
        }
        with tempfile.TemporaryDirectory() as temporary:
            publisher = LocalSnapshotPublisher(Path(temporary))
            first = publisher.publish(synthetic_result(), generated_at="2026-08-12T00:00:00Z")
            for field, value in fields.items():
                changed = copy.deepcopy(synthetic_result())
                if field == "status":
                    changed["source_status"]["synthetic-catalog"] = value
                else:
                    changed["source_metadata"] = {"synthetic-catalog": {field: value}}
                result = publisher.publish(changed, generated_at="2026-08-12T00:01:00Z")
                with self.subTest(field=field):
                    self.assertEqual("PROMOTED", result.status)
                    self.assertEqual(first.content_digest, result.content_digest)
                    self.assertNotEqual(first.snapshot_digest, result.snapshot_digest)
                    self.assertFalse(result.diff["canonical_content_changed"])
                    self.assertTrue(result.diff["snapshot_state_changed"])
                    self.assertTrue(result.diff["source_summary_changed"])
                # Restore the accepted latest so every subtest remains a
                # direct one-field comparison against the same baseline.
                publisher._write_latest(
                    FoundationSnapshot.load(first.snapshot_dir),
                    published_at="2026-08-12T00:00:00Z",
                )

    def test_a_to_b_to_a_creates_new_lineage_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            publisher = LocalSnapshotPublisher(Path(temporary))
            state_a = synthetic_result()
            first = publisher.publish(state_a, generated_at="2026-08-12T00:00:00Z")
            state_b = copy.deepcopy(state_a)
            state_b["source_status"]["synthetic-catalog"] = "partial"
            second = publisher.publish(state_b, generated_at="2026-08-12T00:01:00Z")
            third = publisher.publish(state_a, generated_at="2026-08-12T00:02:00Z")

            self.assertEqual("PROMOTED", second.status)
            self.assertEqual("PROMOTED", third.status)
            self.assertEqual(first.content_digest, third.content_digest)
            self.assertNotEqual(first.snapshot_id, third.snapshot_id)
            self.assertEqual(second.snapshot_id, third.snapshot_dir and read_json(third.snapshot_dir / "manifest.json")["prev_snapshot_id"])

    def test_latest_pointer_snapshot_digest_mismatch_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            publisher = LocalSnapshotPublisher(root)
            first = publisher.publish(synthetic_result(), generated_at="2026-08-12T00:00:00Z")
            pointer_path = root / "channels" / "latest.json"
            pointer = read_json(pointer_path)
            pointer["snapshot_digest"] = "sha256:" + "0" * 64
            pointer_path.write_text(json.dumps(pointer), encoding="utf-8")
            with self.assertRaisesRegex(PublicationError, "snapshot_digest"):
                publisher.publish(synthetic_result(), generated_at="2026-08-13T00:00:00Z")
            self.assertEqual("sha256:" + "0" * 64, read_json(pointer_path)["snapshot_digest"])
            self.assertEqual(first.snapshot_id, read_json(pointer_path)["snapshot_id"])

    def test_pending_collection_participates_in_1_2_digest_and_diff(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            publisher = LocalSnapshotPublisher(root)
            first_input = synthetic_result()
            first = publisher.publish(first_input, generated_at="2026-08-12T00:00:00Z")

            pending = read_json(PENDING_FIXTURE)
            pending_provenance = read_json(PENDING_PROVENANCE_FIXTURE)
            pending_provenance["provenance_ref"] = pending["provenance_ref"]
            changed = copy.deepcopy(first_input)
            changed["pending_evidence"] = [pending]
            changed["provenance"] = [*changed["provenance"], pending_provenance]
            second = publisher.publish(changed, generated_at="2026-08-12T00:01:00Z")

            self.assertEqual("PROMOTED", second.status)
            self.assertNotEqual(first.content_digest, second.content_digest)
            self.assertEqual([pending["pending_id"]], second.diff["pending_evidence"]["added"])
            self.assertNotIn("preserved_status", second.diff)

    def test_diff_reports_factual_changes_and_source_status_changes_only(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            publisher = LocalSnapshotPublisher(Path(temporary))
            first_input = synthetic_result()
            publisher.publish(first_input, generated_at="2026-08-12T00:00:00Z")
            changed = copy.deepcopy(first_input)
            changed["model_records"][0]["display_name"] = "Changed Synthetic Label"
            changed["observations"] = []
            changed["source_status"]["synthetic-catalog"] = "partial"
            result = publisher.publish(changed, generated_at="2026-08-12T00:02:00Z")

            self.assertEqual("synthetic-labs/reasoner-1", result.diff["models"]["changed"][0])
            self.assertEqual(["obs-synthetic-foundation"], result.diff["observations"]["removed"])
            self.assertEqual(
                [{"source_id": "synthetic-catalog", "previous": "ok", "current": "partial"}],
                result.diff["source_status_changes"],
            )
            self.assertFalse(result.diff["schema_source_drift"]["schema_version_changed"])
            diff_text = json.dumps(result.diff, sort_keys=True).lower()
            for prohibited in (
                "task-fit", "ranking", "recommendation", "capability score",
                "routing", "winner", "stronger", "weaker", "improved", "degraded",
            ):
                self.assertNotIn(prohibited, diff_text)

    def test_result_envelope_states_fail_closed_and_successful_empty_remains_valid(self) -> None:
        cases = (
            ({"status": "OK", "canonical": {"status": "FAILED"}}, "canonical.status: failed"),
            ({"status": "OK", "canonical": {"status": "SOMETHING_NEW"}}, "unsupported result status"),
            ({"status": "FAILED", "canonical": {"status": "OK"}}, "status: failed"),
        )
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            publisher = LocalSnapshotPublisher(root)
            first = publisher.publish(synthetic_result(), generated_at="2026-08-12T00:00:00Z")
            pointer_before = (root / "channels" / "latest.json").read_bytes()
            snapshots_before = sorted(path.name for path in (root / "snapshots").iterdir() if path.is_dir())

            for candidate, message in cases:
                with self.subTest(candidate=candidate):
                    with self.assertRaisesRegex(PublicationError, message):
                        publisher.publish({**self.empty_result(), **candidate}, generated_at="2026-08-12T00:01:00Z")
                    self.assertEqual(pointer_before, (root / "channels" / "latest.json").read_bytes())
                    self.assertEqual(snapshots_before, sorted(path.name for path in (root / "snapshots").iterdir() if path.is_dir()))

            success = {
                **self.empty_result(source_status={"synthetic-source": "ok"}),
                "status": "SUCCESS",
                "canonical": {"status": "COMPLETED"},
            }
            result = publisher.publish(success, generated_at="2026-08-12T00:02:00Z")
            self.assertEqual("PROMOTED", result.status)
            self.assertEqual(0, read_json(result.snapshot_dir / "manifest.json")["counts"]["models"])

    def test_source_domain_status_is_not_recursively_treated_as_result_state(self) -> None:
        candidate = {
            **self.empty_result(source_status={"synthetic-source": "ok"}),
            "status": "OK",
            "canonical": {
                "source_payload": {
                    "status": "queued",
                    "job": {"status": "running"},
                    "lease": {"status": "leased"},
                    "task": {"status": "cooldown"},
                },
            },
        }
        with tempfile.TemporaryDirectory() as temporary:
            result = LocalSnapshotPublisher(Path(temporary)).publish(candidate, generated_at="2026-08-12T00:00:00Z")
            self.assertEqual("PROMOTED", result.status)

    def test_snapshots_root_symlink_escape_is_rejected_before_external_write(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            root = base / "publisher"
            external = base / "external-snapshots"
            root.mkdir()
            external.mkdir()
            (root / "snapshots").symlink_to(external, target_is_directory=True)

            with self.assertRaisesRegex(PublicationError, "snapshots root escapes publication root"):
                LocalSnapshotPublisher(root).publish(synthetic_result(), generated_at="2026-08-12T00:00:00Z")
            self.assertEqual([], list(external.iterdir()))
            self.assertFalse((root / "channels" / "latest.json").exists())

    def test_channels_root_symlink_escape_is_rejected_before_latest_write(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            root = base / "publisher"
            external = base / "external-channels"
            root.mkdir()
            external.mkdir()
            (root / "channels").symlink_to(external, target_is_directory=True)

            with self.assertRaisesRegex(PublicationError, "channels root escapes publication root"):
                LocalSnapshotPublisher(root).publish(synthetic_result(), generated_at="2026-08-12T00:00:00Z")
            self.assertEqual([], list(external.iterdir()))

    def test_invalid_root_structure_does_not_mutate_latest(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            root = base / "publisher"
            external = base / "external-snapshots"
            root.mkdir()
            external.mkdir()
            pointer_path = root / "channels" / "latest.json"
            pointer_path.parent.mkdir()
            pointer_path.write_text("sentinel\n", encoding="utf-8")
            (root / "snapshots").symlink_to(external, target_is_directory=True)

            with self.assertRaisesRegex(PublicationError, "snapshots root escapes publication root"):
                LocalSnapshotPublisher(root).publish(synthetic_result(), generated_at="2026-08-12T00:00:00Z")
            self.assertEqual(b"sentinel\n", pointer_path.read_bytes())

    def test_source_drift_fails_closed_without_mutating_previous_latest(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            publisher = LocalSnapshotPublisher(root)
            first = publisher.publish(synthetic_result(), generated_at="2026-08-12T00:00:00Z")
            pointer_before = (root / "channels" / "latest.json").read_bytes()
            with self.assertRaisesRegex(PublicationError, "source_drift"):
                publisher.publish({**synthetic_result(), "source_drift": ["unexpected field"]})
            self.assertEqual(pointer_before, (root / "channels" / "latest.json").read_bytes())
            self.assertEqual(first.content_digest, read_json(root / "channels" / "latest.json")["content_digest"])

    def test_failed_source_and_failed_result_envelope_abort_before_snapshot_finalization(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            publisher = LocalSnapshotPublisher(root)
            first = publisher.publish(synthetic_result(), generated_at="2026-08-12T00:00:00Z")
            pointer_before = (root / "channels" / "latest.json").read_bytes()
            failed_candidates = [
                self.empty_result(source_status={"synthetic-source": "failed"}),
                {"status": "FAILED", "error_code": "FETCH", "error": "adapter unavailable"},
                {"status": "OK", "canonical": self.empty_result(source_status={"synthetic-source": "failed"})},
            ]

            for candidate in failed_candidates:
                with self.subTest(candidate=candidate):
                    with self.assertRaisesRegex(PublicationError, "failed"):
                        publisher.publish(candidate, generated_at="2026-08-12T00:01:00Z")
                    self.assertEqual(pointer_before, (root / "channels" / "latest.json").read_bytes())
                    self.assertEqual(
                        [first.snapshot_id],
                        sorted(path.name for path in (root / "snapshots").iterdir() if path.is_dir()),
                    )

    def test_successful_empty_source_result_is_publishable(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            result = LocalSnapshotPublisher(root).publish(
                self.empty_result(source_status={"synthetic-source": "ok"}),
                generated_at="2026-08-12T00:00:00Z",
            )

            self.assertEqual("PROMOTED", result.status)
            manifest = read_json(result.snapshot_dir / "manifest.json")
            self.assertEqual(
                {"models": 0, "supported": 0, "surfaces": 0, "observations": 0, "conflicts": 0, "unresolved": 0, "pending": 0},
                manifest["counts"],
            )

    def test_latest_pointer_snapshot_id_must_be_contained(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            publisher = LocalSnapshotPublisher(root)
            first = publisher.publish(synthetic_result(), generated_at="2026-08-12T00:00:00Z")
            pointer_path = root / "channels" / "latest.json"

            for snapshot_id in ("/tmp/external-snapshot", "../outside", "nested/../../outside"):
                with self.subTest(snapshot_id=snapshot_id):
                    pointer_path.write_text(
                        json.dumps(self.pointer_for(snapshot_id, first.content_digest)),
                        encoding="utf-8",
                    )
                    pointer_before = pointer_path.read_bytes()
                    with self.assertRaisesRegex(PublicationError, "escapes publication root"):
                        publisher.publish(synthetic_result(), generated_at="2026-08-12T00:01:00Z")
                    self.assertEqual(pointer_before, pointer_path.read_bytes())

    def test_latest_pointer_rejects_symlink_escape_and_loads_valid_id(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            root = base / "publisher"
            publisher = LocalSnapshotPublisher(root)
            first = publisher.publish(synthetic_result(), generated_at="2026-08-12T00:00:00Z")
            self.assertEqual(first.snapshot_id, publisher._load_latest().snapshot_id)

            external = FoundationSnapshot.create(
                output_root=base / "external",
                objects=synthetic_result(),
                generated_at="2026-08-12T00:00:00Z",
                set_current=False,
            )
            escape = root / "snapshots" / "escape"
            escape.symlink_to(external.root, target_is_directory=True)
            pointer_path = root / "channels" / "latest.json"
            pointer_path.write_text(
                json.dumps(self.pointer_for("escape", external.content_digest)),
                encoding="utf-8",
            )

            with self.assertRaisesRegex(PublicationError, "escapes publication root"):
                publisher.publish(synthetic_result(), generated_at="2026-08-12T00:01:00Z")
            self.assertEqual("escape", read_json(pointer_path)["snapshot_id"])

    def test_schema_provenance_collision_digest_and_fatal_errors_fail_closed(self) -> None:
        failure_cases = []
        invalid_schema = synthetic_result()
        del invalid_schema["model_records"][0]["display_name"]
        failure_cases.append((invalid_schema, "candidate validation failed"))

        invalid_provenance = synthetic_result()
        invalid_provenance["model_records"][0]["surfaces"][0]["provenance_ref"] = "missing-provenance"
        failure_cases.append((invalid_provenance, "candidate validation failed"))

        collision = synthetic_result()
        pending = read_json(PENDING_FIXTURE)
        pending_provenance = read_json(PENDING_PROVENANCE_FIXTURE)
        pending_provenance["provenance_ref"] = pending["provenance_ref"]
        conflicting_pending = copy.deepcopy(pending)
        conflicting_pending["metric"]["value"] = 0.9
        collision["pending_evidence"] = [pending, conflicting_pending]
        collision["provenance"] = [pending_provenance]
        failure_cases.append((collision, "pending evidence identity collision"))

        failure_cases.extend([
            ({**synthetic_result(), "expected_snapshot_digest": "sha256:" + "0" * 64}, "candidate digest inconsistency"),
            ({**synthetic_result(), "fatal_contract_errors": ["unresolved contract error"]}, "fatal_contract_errors"),
        ])

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            publisher = LocalSnapshotPublisher(root)
            first = publisher.publish(synthetic_result(), generated_at="2026-08-12T00:00:00Z")
            pointer_before = (root / "channels" / "latest.json").read_bytes()
            snapshot_before = (first.snapshot_dir / "data.json").read_bytes()
            for candidate, message in failure_cases:
                with self.subTest(message=message):
                    with self.assertRaisesRegex(PublicationError, message):
                        publisher.publish(candidate)
                    self.assertEqual(pointer_before, (root / "channels" / "latest.json").read_bytes())
                    self.assertEqual(snapshot_before, (first.snapshot_dir / "data.json").read_bytes())


if __name__ == "__main__":
    unittest.main()
