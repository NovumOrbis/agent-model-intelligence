from __future__ import annotations

import copy
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from pathlib import Path

from src.foundation import FoundationQueryCore, FoundationSnapshot
from src.foundation_cli import main as cli_main
from src.ingest.codex_radar import (
    IdentityBinding,
    IdentityIndex,
    normalize_codex_radar_payloads,
    validate_codex_radar_artifact,
)
from src.snapshot_publication import LocalSnapshotPublisher, PublicationError


PROJECT_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_ROOT = PROJECT_ROOT / "fixtures" / "codex_radar"


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def identity_index(*, accept_unknown: bool = False) -> IdentityIndex:
    bindings = {
        ("codex-radar", "openai/gpt-5.6-luna"): IdentityBinding(
            model_key="openai/gpt-5.6-luna",
            vendor="openai",
            family="gpt",
            mapping_basis="exact_id",
            confidence="HIGH",
        ),
    }
    if accept_unknown:
        bindings[("codex-radar", "unknown/model-x")] = IdentityBinding(
            model_key="unknown/model-x",
            vendor="unknown",
            family="unknown",
            mapping_basis="exact_id",
            confidence="HIGH",
        )
    return IdentityIndex(bindings)


def adapter_artifact(*, accept_unknown: bool = False):
    artifact = normalize_codex_radar_payloads(
        catalog_payload=read_json(FIXTURE_ROOT / "benchmarks.json"),
        table_payload=read_json(FIXTURE_ROOT / "table_deepswe.json"),
        identity_index=identity_index(accept_unknown=accept_unknown),
        benchmark_id="deepswe",
        fetched_at="2026-08-12T01:00:00Z",
    )
    assert validate_codex_radar_artifact(artifact) == []
    return artifact


def with_model_registry(artifact):
    """Compose adapter evidence with the caller's canonical model registry input."""

    models: dict[str, dict] = {}
    for observation in artifact.observations:
        model_key = observation["subject"]["model_key"]
        if model_key in models:
            continue
        provenance = next(item for item in artifact.provenance if item["provenance_ref"] == observation["provenance_ref"])
        models[model_key] = {
            "schema_version": "1.1.0",
            "model_key": model_key,
            "display_name": "GPT-5.6 Luna" if model_key == "openai/gpt-5.6-luna" else "Unknown Source Label",
            "vendor": "OpenAI" if model_key == "openai/gpt-5.6-luna" else "unknown",
            "family": "gpt" if model_key == "openai/gpt-5.6-luna" else "unknown",
            "record_state": "DISCOVERED",
            "aliases": [{
                "source": "codex-radar",
                "id": model_key,
                "mapping_basis": "exact_id",
                "confidence": "HIGH",
            }],
            "surfaces": [{
                "schema_version": "1.1.0",
                "surface_kind": "aggregator",
                "surface": "codex-radar",
                "surface_id": model_key,
                "label": None,
                "availability": "unknown",
                "serving_route": None,
                "pricing": None,
                "context_tokens": None,
                "lifecycle": [],
                "provenance_ref": provenance["provenance_ref"],
                "note": "Integration registry fixture; no capability or operational semantics.",
            }],
            "open_weights": False,
            "weight_view": None,
        }
    return replace(artifact, model_records=list(models.values()))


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


class V0IntegrationTests(unittest.TestCase):
    @staticmethod
    def cli_json(root: Path, snapshot_id: str, *arguments: str) -> dict:
        output = io.StringIO()
        with redirect_stdout(output):
            code = cli_main([
                "--snapshot-root", str(root), "--snapshot-id", snapshot_id, "--json", *arguments,
            ])
        if code != 0:
            raise AssertionError(f"CLI failed with code {code}: {output.getvalue()}")
        return json.loads(output.getvalue())

    @staticmethod
    def cli_json_latest(root: Path, *arguments: str) -> dict:
        output = io.StringIO()
        with redirect_stdout(output):
            code = cli_main(["--snapshot-root", str(root), "--json", *arguments])
        if code != 0:
            raise AssertionError(f"CLI latest selection failed with code {code}: {output.getvalue()}")
        return json.loads(output.getvalue())

    @staticmethod
    def cli_json_direct(snapshot_path: Path, *arguments: str) -> dict:
        output = io.StringIO()
        with redirect_stdout(output):
            code = cli_main(["--snapshot-path", str(snapshot_path), "--json", *arguments])
        if code != 0:
            raise AssertionError(f"CLI direct selection failed with code {code}: {output.getvalue()}")
        return json.loads(output.getvalue())

    @staticmethod
    def cli_json_pinned_digest(root: Path, snapshot_id: str, content_digest: str, *arguments: str) -> dict:
        output = io.StringIO()
        with redirect_stdout(output):
            code = cli_main([
                "--snapshot-root", str(root), "--snapshot-id", snapshot_id,
                "--expected-content-digest", content_digest, "--json", *arguments,
            ])
        if code != 0:
            raise AssertionError(f"CLI pinned selection failed with code {code}: {output.getvalue()}")
        return json.loads(output.getvalue())

    def publish_integrated(self, root: Path, *, accept_unknown: bool = False):
        artifact = with_model_registry(adapter_artifact(accept_unknown=accept_unknown))
        result = LocalSnapshotPublisher(root).publish(artifact, generated_at="2026-08-13T00:00:00Z")
        snapshot = FoundationSnapshot.load(result.snapshot_dir)
        return artifact, result, snapshot

    def test_accepted_unknown_mixed_batch_reaches_foundation_and_cli(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            artifact, result, snapshot = self.publish_integrated(root)
            self.assertEqual("PROMOTED", result.status)
            self.assertEqual(2, len(artifact.observations))
            self.assertEqual(2, len(artifact.pending_evidence))
            self.assertEqual(2, len(snapshot.objects["observations"]))
            self.assertEqual(2, len(snapshot.objects["pending_evidence"]))
            self.assertEqual({"openai/gpt-5.6-luna"}, {
                item["subject"]["model_key"] for item in snapshot.objects["observations"]
            })
            self.assertEqual({"unknown/model-x"}, {
                item["source_id"] for item in snapshot.objects["pending_evidence"]
            })
            self.assertTrue(all("model_key" not in item for item in snapshot.objects["pending_evidence"]))

            rolling = next(item for item in snapshot.objects["observations"] if item["aggregation"]["kind"] == "rolling_count")
            cumulative = next(item for item in snapshot.objects["observations"] if item["aggregation"]["kind"] == "cumulative")
            self.assertNotEqual(rolling["obs_id"], cumulative["obs_id"])
            self.assertEqual("task-alpha", rolling["task_ref"]["task_id"])
            self.assertEqual("high", rolling["invocation_profile"]["effort_label"])
            self.assertEqual("unknown", rolling["invocation_profile"]["harness"])
            self.assertIsNone(rolling["harness_ref"]["harness_id"])
            self.assertEqual("2026-08-11T23:50:00Z", rolling["temporal"]["observed_at"])
            self.assertEqual("2026-08-12T00:00:00Z", rolling["temporal"]["aggregate_as_of"])
            self.assertEqual("2026-08-12T01:00:00Z", rolling["fetched_at"])
            self.assertNotEqual(rolling["fetched_at"], rolling["temporal"]["aggregate_as_of"])

            provenance = {item["provenance_ref"]: item for item in snapshot.objects["provenance"]}
            for item in (*snapshot.objects["observations"], *snapshot.objects["pending_evidence"]):
                self.assertIn(item["provenance_ref"], provenance)
            self.assertTrue(all(item["payload_sha256"].startswith("sha256:") for item in provenance.values()))
            self.assertTrue(all(item["source_schema_fingerprint"].startswith("sha256:") for item in provenance.values()))

            latest = read_json(root / "channels" / "latest.json")
            self.assertEqual(result.snapshot_id, latest["snapshot_id"])
            self.assertEqual(result.content_digest, latest["content_digest"])
            loaded_from_latest = FoundationSnapshot.load(root / "snapshots" / latest["snapshot_id"])
            self.assertEqual(snapshot.content_digest, loaded_from_latest.content_digest)

            observations = self.cli_json(root, result.snapshot_id, "observations", "list")
            self.assertEqual("OK", observations["status"])
            self.assertEqual(result.snapshot_id, observations["snapshot_id"])
            self.assertEqual(2, len(observations["data"]["observations"]))
            shown = self.cli_json(root, result.snapshot_id, "observations", "show", rolling["obs_id"])
            self.assertEqual(rolling["obs_id"], shown["data"]["observation"]["obs_id"])
            pending = self.cli_json(root, result.snapshot_id, "pending-evidence", "list", "--source-id", "unknown/model-x")
            self.assertEqual(2, len(pending["data"]["pending_evidence"]))
            self.assertEqual("OK", self.cli_json(root, result.snapshot_id, "snapshot", "info")["status"])
            self.assertEqual("OK", self.cli_json(root, result.snapshot_id, "freshness")["status"])

            latest_observations = self.cli_json_latest(root, "observations", "list")
            self.assertEqual("OK", latest_observations["status"])
            self.assertEqual(result.snapshot_id, latest_observations["snapshot_id"])
            self.assertEqual(result.content_digest, latest_observations["content_digest"])
            direct_observations = self.cli_json_direct(snapshot.root, "observations", "list")
            self.assertEqual(latest_observations, direct_observations)
            pinned_with_digest = self.cli_json_pinned_digest(
                root,
                result.snapshot_id,
                result.content_digest,
                "snapshot",
                "info",
            )
            self.assertEqual("none", pinned_with_digest["mapping_version"])

    def test_integrated_filters_and_factual_comparison_remain_bounded(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            _, result, snapshot = self.publish_integrated(root)
            core = FoundationQueryCore(snapshot)
            self.assertEqual(2, len(core.observations_list(model_key="openai/gpt-5.6-luna")["data"]["observations"]))
            self.assertEqual(2, len(core.observations_list(benchmark="deepswe")["data"]["observations"]))
            self.assertEqual(2, len(core.observations_list(task_id="task-alpha")["data"]["observations"]))
            self.assertEqual([], core.observations_list(task_id="task-beta")["data"]["observations"])
            self.assertEqual([], core.observations_list(harness_id="codex-cli")["data"]["observations"])
            self.assertEqual(2, len(core.observations_list(aggregate_as_of="2026-08-12T00:00:00Z")["data"]["observations"]))
            self.assertEqual(2, len(core.pending_evidence_list(task_id="task-alpha")["data"]["pending_evidence"]))

            comparison_artifact = with_model_registry(adapter_artifact(accept_unknown=True))
            comparison_root = root / "comparison"
            comparison_result = LocalSnapshotPublisher(comparison_root).publish(
                comparison_artifact, generated_at="2026-08-13T00:00:00Z",
            )
            comparison_snapshot = FoundationSnapshot.load(comparison_result.snapshot_dir)
            comparison = FoundationQueryCore(comparison_snapshot).models_compare([
                "openai/gpt-5.6-luna", "unknown/model-x",
            ])
            self.assertEqual("NOT_COMPARABLE", comparison["data"]["observation_comparison"]["status"])
            rows = comparison["data"]["observation_comparison"]["aligned"]
            self.assertEqual({"rolling_count", "cumulative"}, {
                row["alignment"]["aggregation"]["kind"] for row in rows
            })
            self.assertTrue(all(row["status"] == "NOT_COMPARABLE" for row in rows))
            serialized = json.dumps(comparison, sort_keys=True).lower()
            for prohibited in ("winner", "recommend", "ranking", "score", "routing", "task-fit"):
                self.assertNotIn(prohibited, serialized)

    def test_failure_unresolved_empty_and_collision_boundaries_remain_distinct(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            publisher = LocalSnapshotPublisher(root)
            _, result, _ = self.publish_integrated(root)
            pointer_before = publisher.latest.read_bytes()

            with self.assertRaisesRegex(PublicationError, "failed"):
                publisher.publish({"status": "FAILED", "canonical": empty_result()})
            self.assertEqual(pointer_before, publisher.latest.read_bytes())

            artifact = with_model_registry(adapter_artifact())
            collision = copy.deepcopy(artifact)
            conflicting = copy.deepcopy(collision.pending_evidence[0])
            conflicting["metric"]["value"] = 0.25
            collision.pending_evidence = [collision.pending_evidence[0], conflicting, *collision.pending_evidence[1:]]
            with self.assertRaisesRegex(PublicationError, "pending evidence identity collision"):
                publisher.publish(collision)
            self.assertEqual(pointer_before, publisher.latest.read_bytes())
            self.assertEqual(result.snapshot_id, read_json(root / "channels" / "latest.json")["snapshot_id"])

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            empty = empty_result(status="OK", canonical=empty_result(), source_status={"codex-radar/deepswe": "ok"})
            result = LocalSnapshotPublisher(root).publish(empty, generated_at="2026-08-13T00:00:00Z")
            self.assertEqual("PROMOTED", result.status)
            self.assertEqual(0, read_json(result.snapshot_dir / "manifest.json")["counts"]["observations"])

    def test_integrated_replay_and_raw_payload_boundary(self) -> None:
        artifacts = [with_model_registry(adapter_artifact()) for _ in range(2)]
        self.assertEqual(artifacts[0].semantic_value(), artifacts[1].semantic_value())
        self.assertEqual(artifacts[0].content_digest(), artifacts[1].content_digest())
        with tempfile.TemporaryDirectory() as first_root, tempfile.TemporaryDirectory() as second_root:
            first = LocalSnapshotPublisher(Path(first_root)).publish(artifacts[0], generated_at="2026-08-13T00:00:00Z")
            second_publisher = LocalSnapshotPublisher(Path(second_root))
            second = second_publisher.publish(artifacts[1], generated_at="2026-08-13T00:00:00Z")
            replay = second_publisher.publish(artifacts[1], generated_at="2026-08-13T00:01:00Z")
            self.assertEqual(first.snapshot_id, second.snapshot_id)
            self.assertEqual(first.content_digest, second.content_digest)
            self.assertEqual("NO_CHANGE", replay.status)
            self.assertEqual((first.snapshot_dir / "data.json").read_bytes(), (second.snapshot_dir / "data.json").read_bytes())
            snapshot_text = (first.snapshot_dir / "data.json").read_text(encoding="utf-8")
            self.assertNotIn('"rows"', snapshot_text)
            self.assertNotIn('"model_label"', snapshot_text)

    def test_integrated_cli_intelligence_guards_remain_closed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            _, result, _ = self.publish_integrated(root)
            for command in (
                "best", "rank", "recommend", "recommend-model", "task-fit",
                "assign-role", "route", "winner", "top-model", "strongest",
                "capability-score", "stack",
            ):
                with self.subTest(command=command):
                    response = self.cli_json(root, result.snapshot_id, command)
                    self.assertEqual("UNSUPPORTED_FOUNDATION_OPERATION", response["status"])


if __name__ == "__main__":
    unittest.main()
