from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from src.ingest.aider_polyglot import (
    BENCHMARK_ID,
    METRIC_ID,
    SCHEMA_VERSION,
    SOURCE_ID,
    GitHubAcquisitionError,
    PinnedSource,
    SourceSchemaError,
    acquire_replay,
    load_fixture,
    main,
    normalize_rows,
    validate_github_url,
    validate_aider_polyglot_artifact,
    validate_evidence,
)
from src.ingest.openrouter import IdentityBinding, IdentityIndex


ROOT = Path(__file__).resolve().parents[1]
FIXTURE_DIR = ROOT / "fixtures" / "aider-polyglot"
FIXTURE_SOURCE = FIXTURE_DIR / "polyglot_leaderboard.yml"
FIXTURE_MANIFEST = FIXTURE_DIR / "fixture_manifest.json"


def fixture_source(*, fetched_at: str = "2026-08-23T00:00:00Z") -> PinnedSource:
    return load_fixture(FIXTURE_DIR, fetched_at=fetched_at)


def source_with_commit_hash(value: object) -> PinnedSource:
    source = fixture_source()
    rows = list(source.rows)
    rows[0] = {**rows[0], "commit_hash": value}
    return replace(source, rows=tuple(rows))


class TestAiderPolyglotContract(unittest.TestCase):
    def test_valid_fixture_normalizes_to_pending_without_registry(self) -> None:
        source = fixture_source()
        artifact = normalize_rows(source, IdentityIndex())
        self.assertEqual(2, len(source.rows))
        self.assertEqual(0, len(artifact.observations))
        self.assertEqual(2, len(artifact.pending_evidence))
        self.assertEqual(2, len(artifact.provenance))
        self.assertEqual([], validate_aider_polyglot_artifact(artifact))

    def test_malformed_yaml_is_rejected(self) -> None:
        from src.ingest.aider_polyglot import _parse_yaml

        with self.assertRaises(SourceSchemaError):
            _parse_yaml(b"- [", "malformed")

    def test_wrong_top_level_type_is_rejected(self) -> None:
        from src.ingest.aider_polyglot import _parse_yaml

        with self.assertRaisesRegex(SourceSchemaError, "top level"):
            _parse_yaml(b"{}\n", "wrong-top-level")

    def test_non_object_row_is_rejected(self) -> None:
        from src.ingest.aider_polyglot import _parse_yaml

        with self.assertRaisesRegex(SourceSchemaError, "must be an object"):
            _parse_yaml(b"- 1\n", "non-object")

    def test_missing_required_key_is_rejected(self) -> None:
        from src.ingest.aider_polyglot import _parse_yaml

        with self.assertRaisesRegex(SourceSchemaError, "missing required"):
            _parse_yaml(b"- model: only-model\n", "missing-key")

    def test_wrong_field_type_and_boolean_number_are_rejected(self) -> None:
        from src.ingest.aider_polyglot import _parse_yaml

        raw = FIXTURE_SOURCE.read_bytes().replace(b"pass_rate_2: 35.6", b"pass_rate_2: true", 1)
        with self.assertRaisesRegex(SourceSchemaError, "pass_rate_2 must be a number"):
            _parse_yaml(raw, "wrong-type")

    def test_unknown_source_field_fails_closed(self) -> None:
        from src.ingest.aider_polyglot import _parse_yaml

        raw = FIXTURE_SOURCE.read_bytes().replace(b"  model: Gemini", b"  future_field: rejected\n  model: Gemini", 1)
        with self.assertRaisesRegex(SourceSchemaError, "unsupported fields"):
            _parse_yaml(raw, "source-drift")

    def test_safe_yaml_rejects_tags_aliases_and_duplicate_keys(self) -> None:
        from src.ingest.aider_polyglot import _parse_yaml

        with self.assertRaises(SourceSchemaError):
            _parse_yaml(b"- !!python/object/apply:os.system ['touch /tmp/off01-marker']\n", "tag")
        with self.assertRaisesRegex(SourceSchemaError, "aliases"):
            _parse_yaml(b"- &row\n  model: one\n- *row\n", "alias")
        with self.assertRaisesRegex(SourceSchemaError, "duplicate YAML mapping key"):
            _parse_yaml(b"- model: one\n  model: two\n", "duplicate")

    def test_unquoted_source_date_remains_a_string(self) -> None:
        source = fixture_source()
        self.assertIsInstance(source.rows[0]["date"], str)
        self.assertEqual("2025-02-25", source.rows[0]["date"])

    def test_exact_upstream_nullable_commit_hash_shape_is_accepted(self) -> None:
        from src.ingest.aider_polyglot import _parse_yaml

        raw = FIXTURE_SOURCE.read_bytes().replace(b"commit_hash: 2fccd47", b"commit_hash:", 1)
        rows = _parse_yaml(raw, "nullable-commit")
        self.assertIsNone(rows[0]["commit_hash"])

        numeric_raw = FIXTURE_SOURCE.read_bytes().replace(b"commit_hash: 2fccd47", b"commit_hash: 5318380", 1)
        numeric_rows = _parse_yaml(numeric_raw, "numeric-commit")
        self.assertEqual(5318380, numeric_rows[0]["commit_hash"])

    def test_pinned_upstream_and_source_sha_are_in_provenance(self) -> None:
        artifact = normalize_rows(fixture_source(), IdentityIndex())
        self.assertTrue(all(item["source_snapshot_id"] == "5dc9490bb35f9729ef2c95d00a19ccd30c26339c" for item in artifact.provenance))
        self.assertTrue(all(item["payload_sha256"] == "sha256:85a50b25953512d18ba4bb0c23c0b8e626fcf9a5b52d287644b8a0b44b9535de" for item in artifact.provenance))
        self.assertTrue(all(item["endpoint"].endswith("/5dc9490bb35f9729ef2c95d00a19ccd30c26339c/aider/website/_data/polyglot_leaderboard.yml") for item in artifact.provenance))

    def test_normalization_is_deterministic_for_same_inputs(self) -> None:
        first = normalize_rows(fixture_source(), IdentityIndex())
        second = normalize_rows(fixture_source(), IdentityIndex())
        self.assertEqual(first.semantic_value(), second.semantic_value())
        self.assertEqual(first.content_digest(), second.content_digest())

    def test_known_exact_alias_resolves_without_creating_model_record(self) -> None:
        source = fixture_source()
        index = IdentityIndex(
            {
                (SOURCE_ID, source.rows[0]["model"]): IdentityBinding(
                    model_key="google/gemini-2.5-pro",
                    vendor="google",
                    family="gemini",
                    mapping_basis="exact_id",
                    confidence="HIGH",
                )
            }
        )
        artifact = normalize_rows(source, index)
        self.assertEqual(1, len(artifact.observations))
        self.assertEqual(1, len(artifact.pending_evidence))
        self.assertEqual([], artifact.model_records)
        self.assertEqual("google/gemini-2.5-pro", artifact.observations[0]["subject"]["model_key"])
        self.assertEqual("exact_id", artifact.provenance[0]["mapping_basis"])
        self.assertEqual([], validate_aider_polyglot_artifact(artifact))

    def test_unknown_model_is_pending_and_not_a_model_record(self) -> None:
        artifact = normalize_rows(fixture_source(), IdentityIndex())
        self.assertEqual({row["model"] for row in fixture_source().rows}, {item["source_id"] for item in artifact.pending_evidence})
        self.assertEqual([], artifact.model_records)
        self.assertTrue(all("subject" not in item for item in artifact.pending_evidence))

    def test_source_native_metric_and_no_benchmark_semantics_derivation(self) -> None:
        artifact = normalize_rows(fixture_source(), IdentityIndex())
        self.assertEqual(METRIC_ID, artifact.source_metadata[SOURCE_ID]["metric_id"])
        self.assertTrue(all(item["metric"]["kind"] == "source_defined" for item in artifact.pending_evidence))
        self.assertTrue(all(item["metric"]["source_label"] == "pass_rate_2" for item in artifact.pending_evidence))
        self.assertTrue(all(item["benchmark"]["id"] == BENCHMARK_ID for item in artifact.pending_evidence))
        serialized = json.dumps(artifact.semantic_value(), sort_keys=True).lower()
        self.assertNotIn("capability_score", serialized)
        self.assertNotIn("benchmarksemantics", serialized)
        self.assertNotIn("mappingrule", serialized)

    def test_rf1_projection_retains_the_reviewed_source_facts_exactly(self) -> None:
        source = fixture_source()
        artifact = normalize_rows(source, IdentityIndex())
        retained_by_row_id = {row["row_id"]: row for row in artifact.source_metadata[SOURCE_ID]["source_rows"]}
        for source_row in source.rows:
            expected = {
                "row_id": source_row["dirname"],
                "model": source_row["model"],
                "date": source_row["date"],
                "test_cases": source_row["test_cases"],
                "pass_num_2": source_row["pass_num_2"],
                "pass_rate_2": source_row["pass_rate_2"],
                "percent_cases_well_formed": source_row["percent_cases_well_formed"],
                "edit_format": source_row["edit_format"],
                "versions": source_row["versions"],
                "command": source_row["command"],
                "commit_hash": source_row["commit_hash"],
            }
            self.assertEqual(expected, retained_by_row_id[source_row["dirname"]])

    def test_rf1_commit_hash_variants_are_retained_literally(self) -> None:
        for value in ("2fccd47-dirty", 5318380, None):
            with self.subTest(value=value):
                artifact = normalize_rows(source_with_commit_hash(value), IdentityIndex())
                retained = artifact.source_metadata[SOURCE_ID]["source_rows"]
                self.assertEqual(value, retained[0]["commit_hash"])
                self.assertIs(type(value), type(retained[0]["commit_hash"]))

    def test_rf1_validator_rejects_missing_commit_hash(self) -> None:
        artifact = normalize_rows(fixture_source(), IdentityIndex())
        del artifact.source_metadata[SOURCE_ID]["source_rows"][0]["commit_hash"]
        findings = validate_aider_polyglot_artifact(artifact)
        self.assertIn("RF1_REQUIRED_FIELD_MISSING: commit_hash", "\n".join(findings))

    def test_rf1_validator_rejects_invalid_commit_hash_values(self) -> None:
        for value in (True, -1, 1.5, ""):
            with self.subTest(value=value):
                artifact = normalize_rows(fixture_source(), IdentityIndex())
                artifact.source_metadata[SOURCE_ID]["source_rows"][0]["commit_hash"] = value
                findings = validate_aider_polyglot_artifact(artifact)
                self.assertIn("RF1_FIELD_INVALID: commit_hash", "\n".join(findings))

    def test_rf1_validator_rejects_source_row_count_mismatch(self) -> None:
        artifact = normalize_rows(fixture_source(), IdentityIndex())
        artifact.source_metadata[SOURCE_ID]["source_row_count"] = 3
        findings = validate_aider_polyglot_artifact(artifact)
        self.assertIn("SourceMetadata[aider-polyglot]: SOURCE_ROW_COUNT_MISMATCH: expected 3, actual 2", findings)

    def test_rf1_validator_allows_extra_source_row_metadata(self) -> None:
        artifact = normalize_rows(fixture_source(), IdentityIndex())
        artifact.source_metadata[SOURCE_ID]["source_rows"][0]["reviewed_extra_fact"] = "allowed"
        self.assertEqual([], validate_aider_polyglot_artifact(artifact))

    def test_fixture_mode_does_not_use_network(self) -> None:
        with patch("src.ingest.aider_polyglot.urllib.request.urlopen", side_effect=AssertionError("network used")):
            artifact = normalize_rows(load_fixture(FIXTURE_DIR), IdentityIndex())
        self.assertEqual(2, len(artifact.pending_evidence))

    def test_source_command_is_data_and_never_executed(self) -> None:
        source = fixture_source()
        with patch("src.ingest.aider_polyglot.subprocess.run", side_effect=AssertionError("command executed")) as run:
            artifact = normalize_rows(source, IdentityIndex())
        run.assert_not_called()
        self.assertIn("command", artifact.source_metadata[SOURCE_ID]["source_rows"][0])

    def test_github_only_url_boundary(self) -> None:
        self.assertTrue(validate_github_url("https://api.github.com/repos/Aider-AI/aider/commits/main"))
        self.assertTrue(validate_github_url("https://raw.githubusercontent.com/Aider-AI/aider/abc/file.yml"))
        for url in (
            "https://aider.chat/leaderboard",
            "https://huggingface.co/datasets/example",
            "http://github.com/Aider-AI/aider",
        ):
            with self.assertRaises(GitHubAcquisitionError):
                validate_github_url(url)

    def test_workflow_is_manual_only_and_read_only(self) -> None:
        workflow = (ROOT / ".github/workflows/off-01-aider-polyglot.yml").read_text(encoding="utf-8")
        self.assertIn("workflow_dispatch:", workflow)
        self.assertNotIn("  schedule:", workflow)
        self.assertNotIn("  push:", workflow)
        self.assertNotIn("  pull_request:", workflow)
        self.assertIn("permissions:\n  contents: read", workflow)
        self.assertNotIn("contents: write", workflow)
        self.assertIn("actions/upload-artifact@v4", workflow)

    def test_replay_resolves_main_before_fetching_exact_sha(self) -> None:
        source = fixture_source()

        class FakeTransport:
            def __init__(self) -> None:
                self.calls: list[tuple[str, str | None]] = []

            def resolve_main(self) -> str:
                self.calls.append(("resolve", None))
                return "0123456789abcdef0123456789abcdef01234567"

            def fetch_pinned_file(self, commit: str) -> tuple[bytes, str]:
                self.calls.append(("fetch", commit))
                self.assert_exact_commit(commit)
                return source.raw_bytes, "abcdef0123456789abcdef0123456789abcdef01"

            def assert_exact_commit(self, commit: str) -> None:
                if commit != "0123456789abcdef0123456789abcdef01234567":
                    raise AssertionError(commit)

        transport = FakeTransport()
        replay = acquire_replay(transport=transport, fetched_at="2026-08-23T00:00:00Z")
        self.assertEqual(
            [
                ("resolve", None),
                ("fetch", "0123456789abcdef0123456789abcdef01234567"),
            ],
            transport.calls,
        )
        self.assertEqual("0123456789abcdef0123456789abcdef01234567", replay.upstream_commit)
        self.assertEqual("abcdef0123456789abcdef0123456789abcdef01", replay.upstream_blob_sha)
        self.assertEqual("sha256:" + hashlib.sha256(source.raw_bytes).hexdigest(), replay.source_sha256)
        self.assertIn(replay.upstream_commit, replay.endpoint)

    def test_dry_run_writes_evidence_but_publication_is_false(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            output_dir = Path(directory) / "evidence"
            summary = main(
                [
                    "--mode",
                    "fixture",
                    "--dry-run",
                    "--ami-sha",
                    "da8bc389705476237ac21f9ef75a6cd98e5d1d73",
                    "--fetched-at",
                    "2026-08-23T00:00:00Z",
                    "--output-dir",
                    str(output_dir),
                ]
            )
            self.assertEqual(0, summary)
            self.assertEqual([], validate_evidence(output_dir))
            result = json.loads((output_dir / "OFF01_RESULT.json").read_text(encoding="utf-8"))
            provenance = json.loads((output_dir / "SOURCE_PROVENANCE.json").read_text(encoding="utf-8"))
            normalized = json.loads((output_dir / "NORMALIZED_OUTPUT.json").read_text(encoding="utf-8"))
            self.assertFalse(result["publication"])
            self.assertTrue(result["dry_run"])
            self.assertEqual(SCHEMA_VERSION, result["schema_version"])
            self.assertEqual(SCHEMA_VERSION, provenance["schema_version"])
            self.assertEqual(SCHEMA_VERSION, normalized["schema_version"])
            self.assertFalse((output_dir / "NORMALIZED_OUTPUT.json").read_bytes() == b"")

    def test_serialized_evidence_reuses_rf1_validation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            good_dir = root / "good"
            self.assertEqual(
                0,
                main(
                    [
                        "--mode",
                        "fixture",
                        "--dry-run",
                        "--ami-sha",
                        "da8bc389705476237ac21f9ef75a6cd98e5d1d73",
                        "--fetched-at",
                        "2026-08-23T00:00:00Z",
                        "--output-dir",
                        str(good_dir),
                    ]
                ),
            )
            invalid_dir = root / "invalid"
            shutil.copytree(good_dir, invalid_dir)
            path = invalid_dir / "NORMALIZED_OUTPUT.json"
            payload = json.loads(path.read_text(encoding="utf-8"))
            del payload["artifact"]["source_metadata"][SOURCE_ID]["source_rows"][0]["commit_hash"]
            path.write_text(json.dumps(payload), encoding="utf-8")
            findings = validate_evidence(invalid_dir)
            self.assertIn("RF1_REQUIRED_FIELD_MISSING: commit_hash", "\n".join(findings))

    def _good_evidence(self, root: Path) -> Path:
        good_dir = root / "good"
        self.assertEqual(
            0,
            main([
                "--mode", "fixture", "--dry-run",
                "--ami-sha", "da8bc389705476237ac21f9ef75a6cd98e5d1d73",
                "--fetched-at", "2026-08-23T00:00:00Z",
                "--output-dir", str(good_dir),
            ]),
        )
        self.assertEqual([], validate_evidence(good_dir))
        return good_dir

    def test_valid_metric_change_is_caught_by_recomputed_digest(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            mutated_dir = root / "mutated"
            shutil.copytree(self._good_evidence(root), mutated_dir)
            path = mutated_dir / "NORMALIZED_OUTPUT.json"
            payload = json.loads(path.read_text(encoding="utf-8"))
            artifact = payload["artifact"]
            record = (artifact["observations"] or artifact["pending_evidence"])[0]
            record["metric"]["value"] = 42.42 if record["metric"]["value"] != 42.42 else 43.43
            path.write_text(json.dumps(payload), encoding="utf-8")
            findings = validate_evidence(mutated_dir)
            self.assertIn("CONTENT_DIGEST_RECOMPUTED: normalized artifact does not match its declared digest", findings)
            self.assertIn("EVIDENCE_CHECKSUMS: NORMALIZED_OUTPUT.json does not match SHA256SUMS", findings)

    def test_canonical_value_change_is_caught(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            mutated_dir = root / "mutated"
            shutil.copytree(self._good_evidence(root), mutated_dir)
            path = mutated_dir / "NORMALIZED_OUTPUT.json"
            payload = json.loads(path.read_text(encoding="utf-8"))
            payload["canonical"]["source_status"] = {"tampered": "ok"}
            path.write_text(json.dumps(payload), encoding="utf-8")
            self.assertIn("CANONICAL: canonical value does not match the normalized artifact", validate_evidence(mutated_dir))

    def test_changed_evidence_file_is_caught_by_checksums(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            mutated_dir = root / "mutated"
            shutil.copytree(self._good_evidence(root), mutated_dir)
            receipt = mutated_dir / "RUN_RECEIPT.md"
            receipt.write_text(receipt.read_text(encoding="utf-8") + "edited\n", encoding="utf-8")
            self.assertEqual(["EVIDENCE_CHECKSUMS: RUN_RECEIPT.md does not match SHA256SUMS"], validate_evidence(mutated_dir))
            (mutated_dir / "SHA256SUMS").unlink()
            self.assertEqual(["EVIDENCE_CHECKSUMS: SHA256SUMS missing or unreadable"], validate_evidence(mutated_dir))

    def test_evidence_envelope_schema_version_rejects_missing_wrong_value_and_type(self) -> None:
        envelopes = (
            ("OFF01_RESULT.json", "OFF01_RESULT"),
            ("SOURCE_PROVENANCE.json", "SOURCE_PROVENANCE"),
            ("NORMALIZED_OUTPUT.json", "NORMALIZED_OUTPUT"),
        )
        mutations = (
            ("missing", None),
            ("wrong_value", "1.1.0"),
            ("wrong_type", 1.2),
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            good_dir = root / "good"
            summary = main(
                [
                    "--mode",
                    "fixture",
                    "--dry-run",
                    "--ami-sha",
                    "da8bc389705476237ac21f9ef75a6cd98e5d1d73",
                    "--fetched-at",
                    "2026-08-23T00:00:00Z",
                    "--output-dir",
                    str(good_dir),
                ]
            )
            self.assertEqual(0, summary)
            self.assertEqual([], validate_evidence(good_dir))
            for filename, label in envelopes:
                for mutation, value in mutations:
                    with self.subTest(envelope=label, mutation=mutation):
                        mutated_dir = root / f"{label}-{mutation}"
                        shutil.copytree(good_dir, mutated_dir)
                        path = mutated_dir / filename
                        payload = json.loads(path.read_text(encoding="utf-8"))
                        if mutation == "missing":
                            del payload["schema_version"]
                        else:
                            payload["schema_version"] = value
                        path.write_text(json.dumps(payload), encoding="utf-8")
                        findings = validate_evidence(mutated_dir)
                        self.assertIn(f"{label}_SCHEMA_VERSION: expected {SCHEMA_VERSION}", findings)

    def test_source_drift_returns_nonzero_cli_exit(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture_dir = Path(directory) / "fixture"
            fixture_dir.mkdir()
            shutil.copy2(FIXTURE_MANIFEST, fixture_dir / "fixture_manifest.json")
            drifted = FIXTURE_SOURCE.read_bytes().replace(
                b"  model: Gemini 2.0 Pro exp-02-05",
                b"  future_material: rejected\n  model: Gemini 2.0 Pro exp-02-05",
                1,
            )
            (fixture_dir / "polyglot_leaderboard.yml").write_bytes(drifted)
            manifest = json.loads((fixture_dir / "fixture_manifest.json").read_text(encoding="utf-8"))
            manifest["fixture_sha256"] = "sha256:" + hashlib.sha256(drifted).hexdigest()
            (fixture_dir / "fixture_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            exit_code = main(
                [
                    "--mode",
                    "fixture",
                    "--fixture-dir",
                    str(fixture_dir),
                    "--dry-run",
                    "--ami-sha",
                    "da8bc389705476237ac21f9ef75a6cd98e5d1d73",
                    "--output-dir",
                    str(Path(directory) / "out"),
                ]
            )
            self.assertNotEqual(0, exit_code)


if __name__ == "__main__":
    unittest.main()
