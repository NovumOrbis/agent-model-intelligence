from __future__ import annotations

import copy
import json
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

from scripts.auto01_snapshot import Auto01Error, run_auto01
from src.contract_validation import canonicalize_pending_evidence
from src.ingest.codex_radar import (
    BENCHMARKS_ENDPOINT,
    CodexRadarSourceClient,
    FetchError,
    IdentityBinding,
    IdentityIndex,
    SourceEnvelope,
    SourceSchemaError,
    normalize_codex_radar_payloads,
)
from src.snapshot_publication import LocalSnapshotPublisher, PublicationError


ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config" / "auto01.production.json"
IDENTITY = ROOT / "config" / "auto01" / "codex_radar_identity.json"
FIXTURES = ROOT / "fixtures" / "codex_radar"
MODEL_REGISTRY = ROOT / "fixtures" / "auto01" / "model_registry.json"


def read_json(path: Path) -> object:
    return json.loads(path.read_text(encoding="utf-8"))


def model_registry() -> dict[str, list[dict[str, object]]]:
    value = read_json(MODEL_REGISTRY)
    assert isinstance(value, dict)
    return copy.deepcopy(value)


class _Response:
    status = 200

    def __init__(self, body: bytes, content_type: str = "application/json"):
        self.body = body
        self.headers = {"Content-Type": content_type}

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self) -> bytes:
        return self.body


class TestAuto01Snapshot(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="auto01-test-")
        self.root = Path(self.temporary.name)
        self.registry = self.root / "registry.json"
        self.registry.write_text(json.dumps(model_registry()), encoding="utf-8")

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def run_fixture(self, output: Path | None = None, **kwargs):
        options = {
            "config_path": CONFIG,
            "identity_config_path": IDENTITY,
            "project_root": ROOT,
            "output_root": output or self.root / "output",
            "fetched_at": "2026-08-12T01:00:00Z",
            "generated_at": "2026-08-12T01:00:00Z",
        }
        options.update(kwargs)
        return run_auto01(
            mode="fixture",
            model_registry=self.registry,
            **options,
        )

    def config_copy(self, *, table_path: Path | None = None, live_enabled: bool | None = None) -> Path:
        value = copy.deepcopy(read_json(CONFIG))
        assert isinstance(value, dict)
        if table_path is not None:
            value["fixture"]["table_path"] = str(table_path)
        if live_enabled is not None:
            value["live"]["enabled"] = live_enabled
        path = self.root / f"config-{len(list(self.root.glob('config-*.json')))}.json"
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    def test_fixture_success_identity_and_pending_evidence(self) -> None:
        result = self.run_fixture()
        self.assertEqual("PROMOTED", result.status)
        self.assertEqual(2, len(result.artifact.observations))
        self.assertEqual(2, len(result.artifact.pending_evidence))
        self.assertTrue(all(item["subject"]["model_key"] == "openai/gpt-5.6-luna" for item in result.artifact.observations))
        self.assertEqual({"unknown/model-x"}, {item["source_id"] for item in result.artifact.pending_evidence})
        self.assertEqual(0, len(result.artifact.model_records) - 1)

    def test_explicit_registry_is_required_and_no_model_is_manufactured(self) -> None:
        with self.assertRaises(Auto01Error):
            run_auto01(mode="fixture", model_registry=self.root / "missing.json", config_path=CONFIG, identity_config_path=IDENTITY, project_root=ROOT)
        result = self.run_fixture()
        self.assertEqual({"openai/gpt-5.6-luna"}, {item["model_key"] for item in result.artifact.model_records})

    def test_replay_is_validation_only_and_does_not_publish(self) -> None:
        catalog = read_json(FIXTURES / "benchmarks.json")
        table = read_json(FIXTURES / "table_deepswe.json")

        class FakeClient:
            def __init__(self, *_args, **_kwargs):
                pass

            def fetch(self, endpoint: str):
                if endpoint == BENCHMARKS_ENDPOINT:
                    return SourceEnvelope("codex-radar", endpoint, catalog, "2026-08-12T01:00:00Z")
                return SourceEnvelope("codex-radar", endpoint, table, "2026-08-12T01:00:00Z")

        output = self.root / "replay-output"
        with patch("scripts.auto01_snapshot.CodexRadarSourceClient", FakeClient):
            result = run_auto01(
                mode="replay",
                model_registry=self.registry,
                config_path=CONFIG,
                identity_config_path=IDENTITY,
                project_root=ROOT,
                output_root=output,
            )
        self.assertEqual("VALIDATED", result.status)
        self.assertFalse(output.exists())

    def test_failed_source_preserves_previous_latest_and_does_not_publish_empty(self) -> None:
        output = self.root / "output"
        first = self.run_fixture(output)
        latest = output / "channels" / "latest.json"
        before = latest.read_bytes()
        broken = self.root / "broken.json"
        broken.write_text("{\"unexpected\": true}", encoding="utf-8")
        failed = self.run_fixture(output, config_path=self.config_copy(table_path=broken))
        self.assertEqual("FAILED", failed.status)
        self.assertEqual("AUTO01_SOURCE_SCHEMA_FAILED", failed.error_code)
        self.assertEqual(before, latest.read_bytes())
        self.assertEqual(first.content_digest, json.loads(before)["content_digest"])

    def test_tls_network_failure_is_a_normal_failed_source(self) -> None:
        def opener(*_args, **_kwargs):
            raise urllib.error.URLError("SSL: CERTIFICATE_VERIFY_FAILED")

        identity = IdentityIndex({("codex-radar", "openai/gpt-5.6-luna"): IdentityBinding("openai/gpt-5.6-luna", "OpenAI", "gpt")})
        client = CodexRadarSourceClient(identity, max_retries=0, opener=opener)
        with self.assertRaisesRegex(FetchError, "CERTIFICATE_VERIFY_FAILED"):
            client.fetch(BENCHMARKS_ENDPOINT)

    def test_wrong_content_type_and_html_are_rejected(self) -> None:
        identity = IdentityIndex()
        for response in (_Response(b"<html>login</html>", "text/html"), _Response(b"{}", "")):
            client = CodexRadarSourceClient(identity, max_retries=0, opener=lambda *_args, response=response, **_kwargs: response)
            with self.assertRaises(FetchError):
                client.fetch(BENCHMARKS_ENDPOINT)

    def test_schema_drift_fails_closed(self) -> None:
        table = copy.deepcopy(read_json(FIXTURES / "table_deepswe.json"))
        assert isinstance(table, dict)
        table["unexpected"] = True
        with self.assertRaises(SourceSchemaError):
            normalize_codex_radar_payloads(
                catalog_payload=read_json(FIXTURES / "benchmarks.json"),
                table_payload=table,
                identity_index=IdentityIndex(),
                benchmark_id="deepswe",
                fetched_at="2026-08-12T01:00:00Z",
            )

    def test_successful_empty_source_publishes_valid_empty_source_state(self) -> None:
        table = copy.deepcopy(read_json(FIXTURES / "table_deepswe.json"))
        assert isinstance(table, dict)
        table["rows"] = []
        empty_path = self.root / "empty.json"
        empty_path.write_text(json.dumps(table), encoding="utf-8")
        result = self.run_fixture(config_path=self.config_copy(table_path=empty_path))
        self.assertEqual("PROMOTED", result.status)
        self.assertEqual([], result.artifact.observations)
        self.assertEqual([], result.artifact.pending_evidence)

    def test_pending_duplicate_is_deduped_and_collision_fails_closed(self) -> None:
        result = self.run_fixture()
        duplicate = copy.deepcopy(result.artifact.pending_evidence[0])
        canonical = canonicalize_pending_evidence([result.artifact.pending_evidence[0], duplicate])
        self.assertEqual(1, len(canonical.records))
        conflict = copy.deepcopy(duplicate)
        conflict["metric"]["value"] = 0.25
        self.assertEqual((duplicate["pending_id"],), canonicalize_pending_evidence([duplicate, conflict]).collisions)

    def test_exact_replay_is_no_change_and_deterministic(self) -> None:
        first = self.run_fixture(self.root / "one")
        second = self.run_fixture(self.root / "two")
        replay = self.run_fixture(self.root / "one")
        self.assertEqual(first.snapshot_id, second.snapshot_id)
        self.assertEqual(first.content_digest, second.content_digest)
        self.assertEqual("NO_CHANGE", replay.status)
        self.assertEqual(first.artifact.content_digest(), second.artifact.content_digest())

    def test_dry_run_does_not_mutate_controlled_output(self) -> None:
        output = self.root / "dry-run-output"
        result = self.run_fixture(output, dry_run=True)
        self.assertEqual("DRY_RUN", result.status)
        self.assertFalse(output.exists())

    def test_live_is_blocked_without_exact_reviewed_pass(self) -> None:
        config = self.config_copy(live_enabled=True)
        result = run_auto01(
            mode="live",
            model_registry=self.registry,
            config_path=config,
            identity_config_path=IDENTITY,
            project_root=ROOT,
            live_replay_status="ENVIRONMENT_BLOCKED",
            running_sha="sha-current",
        )
        self.assertEqual("BLOCKED", result.status)
        self.assertEqual("LIVE_REPLAY_NOT_AUTHORIZED", result.error_code)

    def test_live_wrong_sha_is_blocked_before_fetch(self) -> None:
        config = self.config_copy(live_enabled=True)
        with patch("scripts.auto01_snapshot.CodexRadarSourceClient") as client:
            result = run_auto01(
                mode="live",
                model_registry=self.registry,
                config_path=config,
                identity_config_path=IDENTITY,
                project_root=ROOT,
                live_replay_status="PASS",
                live_replay_sha="sha-wrong",
                running_sha="sha-current",
            )
        self.assertEqual("BLOCKED", result.status)
        self.assertEqual("LIVE_REPLAY_SHA_MISMATCH", result.error_code)
        client.assert_not_called()

    def test_unknown_result_state_is_rejected_by_shared_publisher(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaises(PublicationError):
                LocalSnapshotPublisher(Path(root)).publish({"status": "mystery"})

    def test_digest_mismatch_is_rejected_by_shared_publisher(self) -> None:
        result = self.run_fixture()
        artifact = result.artifact
        candidate = {name: getattr(artifact, name) for name in ("model_records", "observations", "unresolved_identities", "pending_evidence", "provenance", "source_status", "source_metadata")}
        candidate["expected_content_digest"] = "sha256:" + "0" * 64
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaises(PublicationError):
                LocalSnapshotPublisher(Path(root)).publish(candidate)

    def test_publication_root_violation_is_rejected(self) -> None:
        result = self.run_fixture()
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root) / "root"
            outside = Path(root) / "outside"
            publisher = LocalSnapshotPublisher(root_path)
            publisher.snapshots = outside
            with self.assertRaises(PublicationError):
                publisher.publish(result.artifact)

    def test_no_raw_payload_or_intelligence_activation_enters_snapshot(self) -> None:
        result = self.run_fixture()
        data = (result.publication.snapshot_dir / "data.json").read_text(encoding="utf-8")
        self.assertNotIn("<html>", data)
        self.assertNotIn("Authorization", data)
        for forbidden in ("BenchmarkSemantics", "MappingRules", "CapabilityEvidence", "ROUTING_ACTIVE"):
            self.assertNotIn(forbidden, data)

    def test_workflow_has_concurrency_and_least_privilege_without_live_schedule(self) -> None:
        workflow = (ROOT / ".github" / "workflows" / "auto-01-snapshot.yml").read_text(encoding="utf-8")
        self.assertIn("permissions: {}", workflow)
        self.assertIn("contents: read", workflow)
        self.assertIn("auto-01-snapshot-publication", workflow)
        self.assertNotIn("cron:", workflow)
        for forbidden in ("curl -k", "--insecure", "verify=False", "contents: write", "git push", "git commit"):
            self.assertNotIn(forbidden, workflow)


if __name__ == "__main__":
    unittest.main()
