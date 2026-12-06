from __future__ import annotations

import io
import json
import builtins
import re
import socket
import tempfile
import unittest
import urllib.request
from pathlib import Path
from unittest.mock import patch

import yaml

from src.contract_validation import LocalSchemaValidator, strict_json_loads
from src.foundation import FoundationQueryCore, FoundationSnapshot
from src.foundation_skill import FoundationSkill
from src.harness_cli import HARNESS_PROTOCOL_VERSION, handle_request, main
from tests.test_snapshot_query_core import comparison_objects, query_objects, task_observation


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SKILL_ROOT = PROJECT_ROOT / "skills" / "agent-model-intelligence"
SCHEMA_ROOT = PROJECT_ROOT / "schemas"


class HarnessTests(unittest.TestCase):
    def make_snapshot(
        self,
        root: Path,
        *,
        objects: dict[str, list[dict]] | None = None,
        generated_at: str = "2026-08-12T00:00:00Z",
    ) -> FoundationSnapshot:
        if objects is None:
            objects = query_objects()
        return FoundationSnapshot.create(
            output_root=root,
            objects=objects,
            generated_at=generated_at,
            source_status={"synthetic-query": "ok"},
        )

    def run_exchange(
        self,
        request: dict,
        snapshot: FoundationSnapshot,
        *,
        selectors: list[str] | None = None,
    ) -> tuple[int, str, dict]:
        stdin = io.StringIO(json.dumps(request))
        stdout = io.StringIO()
        argv = list(selectors or ["--snapshot-path", str(snapshot.root)])
        code = main(argv, stdin=stdin, stdout=stdout)
        raw = stdout.getvalue()
        return code, raw, strict_json_loads(raw)

    def assert_response_schema(self, response: dict) -> None:
        validator = LocalSchemaValidator(SCHEMA_ROOT)
        self.assertEqual([], validator.validate(response, "harness_response_v0.schema.json"))

    def test_valid_protocol_request(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            snapshot = self.make_snapshot(Path(temporary))
            request = {
                "protocol_version": HARNESS_PROTOCOL_VERSION,
                "operation": "models.list",
                "arguments": {},
            }
            expected = FoundationSkill(FoundationQueryCore(snapshot)).handle(request)
            code, raw, response = self.run_exchange(request, snapshot)

            self.assertEqual(0, code)
            self.assertEqual(expected, response["result"])
            self.assertEqual(1, raw.count("\n"))
            self.assert_response_schema(response)
            self.assertEqual([], LocalSchemaValidator(SCHEMA_ROOT).validate(request, "harness_request_v0.schema.json"))

    def test_protocol_version_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            snapshot = self.make_snapshot(Path(temporary))
            request = {
                "protocol_version": "9.9.9",
                "request_id": "caller-1",
                "operation": "models.list",
                "arguments": {},
            }
            code, _, response = self.run_exchange(request, snapshot)

            self.assertEqual(1, code)
            self.assertEqual(HARNESS_PROTOCOL_VERSION, response["protocol_version"])
            self.assertEqual("caller-1", response["request_id"])
            self.assertEqual("models.list", response["operation"])
            self.assertEqual("PROTOCOL_VERSION_MISMATCH", response["error"]["code"])
            self.assert_response_schema(response)

    def test_malformed_json_is_deterministic(self) -> None:
        for malformed in ("{not-json", '{"a": 1}{"b": 2}'):
            stdout = io.StringIO()
            code = main(
                ["--snapshot-path", "/does/not/get/read"],
                stdin=io.StringIO(malformed),
                stdout=stdout,
            )
            self.assertEqual(1, code)
            response = strict_json_loads(stdout.getvalue())
            self.assertEqual("INVALID_JSON", response["error"]["code"])
            self.assert_response_schema(response)
            second_stdout = io.StringIO()
            second_code = main(
                ["--snapshot-path", "/does/not/get/read"],
                stdin=io.StringIO(malformed),
                stdout=second_stdout,
            )
            self.assertEqual(code, second_code)
            self.assertEqual(stdout.getvalue(), second_stdout.getvalue())

    def test_missing_operation_and_invalid_arguments_type(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            snapshot = self.make_snapshot(Path(temporary))
            cases = (
                ({"protocol_version": HARNESS_PROTOCOL_VERSION, "arguments": {}}, "operation must be"),
                ({"protocol_version": HARNESS_PROTOCOL_VERSION, "operation": "models.list", "arguments": []}, "arguments must be"),
            )
            for request, expected_message in cases:
                with self.subTest(request=request):
                    code, _, response = self.run_exchange(request, snapshot)
                    self.assertEqual(1, code)
                    self.assertEqual("INVALID_REQUEST", response["error"]["code"])
                    self.assertIn(expected_message, response["error"]["message"])
                    self.assert_response_schema(response)

    def test_operation_argument_contract_covers_supported_operations(self) -> None:
        cases = (
            ("models.list", {}, ()),
            ("models.show", {"model_key": "synthetic-labs/reasoner-1"}, ("model_key",)),
            ("models.compare", {"model_keys": ["synthetic-labs/reasoner-1", "synthetic-labs/compact-2"]}, ("model_keys",)),
            ("observations.list", {}, ()),
            ("observations.show", {"obs_id": "obs-query-alpha-task"}, ("obs_id",)),
            ("pending_evidence.list", {}, ()),
            ("pending_evidence.show", {"pending_id": "pending-synthetic-001"}, ("pending_id",)),
            ("provenance", {}, ()),
            ("unresolved", {}, ()),
            ("snapshot.info", {}, ()),
            ("freshness", {}, ()),
        )
        with tempfile.TemporaryDirectory() as temporary:
            snapshot = self.make_snapshot(Path(temporary))
            for operation, valid_arguments, required in cases:
                with self.subTest(operation=operation):
                    valid_request = {
                        "protocol_version": HARNESS_PROTOCOL_VERSION,
                        "request_id": f"contract-valid-{operation}",
                        "operation": operation,
                        "arguments": valid_arguments,
                    }
                    code, raw, response = self.run_exchange(valid_request, snapshot)
                    self.assertEqual(0, code)
                    self.assertEqual(1, raw.count("\n"))
                    self.assert_response_schema(response)
                    for missing in required:
                        with self.subTest(missing=missing):
                            arguments = dict(valid_arguments)
                            arguments.pop(missing)
                            request = {**valid_request, "arguments": arguments, "request_id": f"contract-missing-{missing}"}
                            with patch.object(socket, "socket", side_effect=AssertionError("network access")), patch.object(
                                socket, "create_connection", side_effect=AssertionError("network access")
                            ), patch.object(urllib.request, "urlopen", side_effect=AssertionError("HTTP access")):
                                code, raw, response = self.run_exchange(request, snapshot)
                                second_code, second_raw, second_response = self.run_exchange(request, snapshot)
                            self.assertEqual(1, code)
                            self.assertEqual(code, second_code)
                            self.assertEqual(raw, second_raw)
                            self.assertEqual(response, second_response)
                            self.assertEqual(1, raw.count("\n"))
                            self.assertEqual(HARNESS_PROTOCOL_VERSION, response["protocol_version"])
                            self.assertEqual(request["request_id"], response["request_id"])
                            self.assertEqual(operation, response["operation"])
                            self.assertEqual("INVALID_ARGUMENTS", response["error"]["code"])
                            self.assertIn(missing, response["error"]["message"])
                            self.assertNotIn(str(snapshot.root), raw)
                            self.assertNotIn("Traceback", raw)
                            self.assert_response_schema(response)

    def test_operation_argument_contract_rejects_wrong_structural_types(self) -> None:
        cases = (
            ("models.show", {"model_key": 7}),
            ("models.compare", {"model_keys": "not-a-list"}),
            ("observations.list", {"observed_at": []}),
            ("observations.show", {"obs_id": []}),
            ("pending_evidence.list", {"source_id": {}}),
            ("pending_evidence.show", {"pending_id": {}}),
            ("provenance", {"provenance_ref": []}),
            ("unresolved", {"seen_as": {}}),
            ("explain", {"subject": []}),
        )
        with tempfile.TemporaryDirectory() as temporary:
            snapshot = self.make_snapshot(Path(temporary))
            for operation, arguments in cases:
                with self.subTest(operation=operation):
                    request = {
                        "protocol_version": HARNESS_PROTOCOL_VERSION,
                        "request_id": f"type-{operation}",
                        "operation": operation,
                        "arguments": arguments,
                    }
                    with patch.object(socket, "socket", side_effect=AssertionError("network access")), patch.object(
                        socket, "create_connection", side_effect=AssertionError("network access")
                    ), patch.object(urllib.request, "urlopen", side_effect=AssertionError("HTTP access")):
                        code, raw, response = self.run_exchange(request, snapshot)
                    self.assertEqual(1, code)
                    self.assertEqual(1, raw.count("\n"))
                    self.assertEqual("INVALID_ARGUMENTS", response["error"]["code"])
                    self.assertEqual(request["request_id"], response["request_id"])
                    self.assertEqual(operation, response["operation"])
                    self.assertNotIn("Traceback", raw)
                    self.assertNotIn(str(snapshot.root), raw)
                    self.assert_response_schema(response)

    def test_request_id_is_echoed_without_generation(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            snapshot = self.make_snapshot(Path(temporary))
            request = {
                "protocol_version": HARNESS_PROTOCOL_VERSION,
                "request_id": "caller-provided-42",
                "operation": "snapshot.info",
                "arguments": {},
            }
            first_code, first_raw, first = self.run_exchange(request, snapshot)
            second_code, second_raw, second = self.run_exchange(request, snapshot)

            self.assertEqual(0, first_code)
            self.assertEqual(0, second_code)
            self.assertEqual("caller-provided-42", first["request_id"])
            self.assertEqual(first, second)
            self.assertEqual(first_raw, second_raw)
            self.assertNotIn("generated_request_id", first_raw)
            self.assertNotIn("timestamp", first_raw)

    def test_stdout_is_one_valid_json_document_with_no_random_fields(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            snapshot = self.make_snapshot(Path(temporary))
            code, raw, response = self.run_exchange(
                {
                    "protocol_version": HARNESS_PROTOCOL_VERSION,
                    "operation": "models.list",
                    "arguments": {},
                },
                snapshot,
            )
            self.assertEqual(0, code)
            self.assertEqual(raw, raw.strip() + "\n")
            self.assertEqual(response, strict_json_loads(raw))
            self.assertEqual(1, raw.count("\n"))
            self.assertFalse(any(key in raw for key in ("random", "nonce", "request_timestamp")))

    def test_models_list(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            snapshot = self.make_snapshot(Path(temporary))
            _, _, response = self.run_exchange(
                {"protocol_version": HARNESS_PROTOCOL_VERSION, "operation": "models.list", "arguments": {}},
                snapshot,
            )
            self.assertEqual("OK", response["result"]["status"])
            self.assertEqual(
                {"synthetic-labs/reasoner-1", "synthetic-labs/compact-2"},
                {model["model_key"] for model in response["result"]["data"]},
            )

    def test_models_show_requires_exact_key(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            snapshot = self.make_snapshot(Path(temporary))
            _, _, response = self.run_exchange(
                {
                    "protocol_version": HARNESS_PROTOCOL_VERSION,
                    "operation": "models.show",
                    "arguments": {"model_key": "synthetic-labs/reasoner-1"},
                },
                snapshot,
            )
            self.assertEqual("OK", response["result"]["status"])
            self.assertEqual("synthetic-labs/reasoner-1", response["result"]["data"]["model_key"])

    def test_models_compare_comparable(self) -> None:
        left = task_observation("synthetic-labs/reasoner-1", "obs-harness-left", "prov-harness-left", 0.8)
        right = task_observation("synthetic-labs/compact-2", "obs-harness-right", "prov-harness-right", 0.7)
        with tempfile.TemporaryDirectory() as temporary:
            snapshot = self.make_snapshot(Path(temporary), objects=comparison_objects(left, right))
            _, _, response = self.run_exchange(
                {
                    "protocol_version": HARNESS_PROTOCOL_VERSION,
                    "operation": "models.compare",
                    "arguments": {"model_keys": ["synthetic-labs/reasoner-1", "synthetic-labs/compact-2"]},
                },
                snapshot,
            )
            result = response["result"]
            self.assertEqual("COMPARABLE", result["data"]["observation_comparison"]["status"])
            self.assertNotIn("winner", result["data"])
            self.assertNotIn("rank", result["data"])
            self.assertNotIn("score", result["data"])

    def test_models_compare_not_comparable(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            snapshot = self.make_snapshot(Path(temporary))
            _, _, response = self.run_exchange(
                {
                    "protocol_version": HARNESS_PROTOCOL_VERSION,
                    "operation": "models.compare",
                    "arguments": {"model_keys": ["synthetic-labs/reasoner-1", "synthetic-labs/compact-2"]},
                },
                snapshot,
            )
            comparison = response["result"]["data"]["observation_comparison"]
            self.assertEqual("NOT_COMPARABLE", comparison["status"])
            self.assertIn("MISSING_ALIGNED_OBSERVATION", comparison["reason_codes"])

    def test_observations_list_preserves_raw_advisory_boundary(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            snapshot = self.make_snapshot(Path(temporary))
            _, _, response = self.run_exchange(
                {
                    "protocol_version": HARNESS_PROTOCOL_VERSION,
                    "operation": "observations.list",
                    "arguments": {"model_key": "synthetic-labs/reasoner-1"},
                },
                snapshot,
            )
            data = response["result"]["data"]
            self.assertEqual("Observation", data["evidence_type"])
            self.assertEqual("RAW_ADVISORY_ONLY", data["presentation"])
            self.assertFalse(data["pending_evidence_included"])
            self.assertTrue(all("provenance_ref" in item for item in data["observations"]))

    def test_pending_evidence_is_separate_and_has_no_model_key(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            snapshot = self.make_snapshot(Path(temporary))
            _, _, response = self.run_exchange(
                {
                    "protocol_version": HARNESS_PROTOCOL_VERSION,
                    "operation": "pending_evidence.list",
                    "arguments": {},
                },
                snapshot,
            )
            data = response["result"]["data"]
            self.assertEqual("PendingEvidence", data["evidence_type"])
            self.assertFalse(data["canonical_observation"])
            self.assertTrue(data["pending_evidence"])
            self.assertTrue(all("model_key" not in item for item in data["pending_evidence"]))

    def test_provenance_is_retained(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            snapshot = self.make_snapshot(Path(temporary))
            _, _, response = self.run_exchange(
                {
                    "protocol_version": HARNESS_PROTOCOL_VERSION,
                    "operation": "provenance",
                    "arguments": {"provenance_ref": "prov-query-alpha-model"},
                },
                snapshot,
            )
            self.assertEqual("OK", response["result"]["status"])
            self.assertEqual("prov-query-alpha-model", response["result"]["data"][0]["provenance_ref"])

    def test_freshness_returns_source_reported_facts_only(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            snapshot = self.make_snapshot(Path(temporary))
            _, _, response = self.run_exchange(
                {"protocol_version": HARNESS_PROTOCOL_VERSION, "operation": "freshness", "arguments": {}},
                snapshot,
            )
            data = response["result"]["data"]
            self.assertEqual("NOT_EVALUATED", data["freshness_policy"])
            self.assertIn("no freshness TTL", data["reason"])
            self.assertEqual("ok", data["sources"][0]["status"])
            self.assertIn("as_of", data["sources"][0])

    def test_unknown_remains_unknown(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            snapshot = self.make_snapshot(Path(temporary))
            _, _, response = self.run_exchange(
                {
                    "protocol_version": HARNESS_PROTOCOL_VERSION,
                    "operation": "models.show",
                    "arguments": {"model_key": "synthetic-labs/reasoner-1"},
                },
                snapshot,
            )
            surface = response["result"]["data"]["surfaces"][0]
            self.assertEqual("unknown", surface["availability"])
            self.assertNotEqual(0, surface["availability"])

    def test_unsupported_recommend_rank_task_fit_route_and_capability_score(self) -> None:
        unsupported = ("recommend", "rank", "task-fit", "route", "capability-score", "best")
        with tempfile.TemporaryDirectory() as temporary:
            snapshot = self.make_snapshot(Path(temporary))
            for operation in unsupported:
                with self.subTest(operation=operation):
                    _, _, response = self.run_exchange(
                        {
                            "protocol_version": HARNESS_PROTOCOL_VERSION,
                            "operation": operation,
                            "arguments": {},
                        },
                        snapshot,
                    )
                    result = response["result"]
                    self.assertEqual("UNSUPPORTED_FOUNDATION_OPERATION", result["status"])
                    self.assertEqual("UNSUPPORTED_FOUNDATION_OPERATION", result["reason_code"])

    def test_direct_immutable_snapshot_binding(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            snapshot = self.make_snapshot(root)
            _, _, response = self.run_exchange(
                {"protocol_version": HARNESS_PROTOCOL_VERSION, "operation": "snapshot.info", "arguments": {}},
                snapshot,
                selectors=["--snapshot-path", str(snapshot.root)],
            )
            self.assertEqual(snapshot.snapshot_id, response["result"]["snapshot_id"])

    def test_pinned_snapshot_binding(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            snapshot = self.make_snapshot(root)
            _, _, response = self.run_exchange(
                {"protocol_version": HARNESS_PROTOCOL_VERSION, "operation": "snapshot.info", "arguments": {}},
                snapshot,
                selectors=[
                    "--snapshot-root", str(root),
                    "--snapshot-id", snapshot.snapshot_id,
                    "--expected-content-digest", snapshot.content_digest,
                    "--expected-snapshot-digest", snapshot.snapshot_digest or "",
                ],
            )
            self.assertEqual(snapshot.snapshot_id, response["result"]["snapshot_id"])

    def test_latest_snapshot_binding(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            snapshot = self.make_snapshot(root)
            latest = root / "channels" / "latest.json"
            latest.parent.mkdir(parents=True, exist_ok=True)
            latest.write_text(
                json.dumps({
                    "channel": "stable",
                    "snapshot_id": snapshot.snapshot_id,
                    "content_digest": snapshot.content_digest,
                    "snapshot_digest": snapshot.snapshot_digest,
                    "published_at": "2026-08-12T00:00:00Z",
                    "schema_version": "1.2.0",
                }),
                encoding="utf-8",
            )
            _, _, response = self.run_exchange(
                {"protocol_version": HARNESS_PROTOCOL_VERSION, "operation": "snapshot.info", "arguments": {}},
                snapshot,
                selectors=["--snapshot-root", str(root)],
            )
            self.assertEqual(snapshot.snapshot_id, response["result"]["snapshot_id"])

    def test_invalid_canonical_latest_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            snapshot = self.make_snapshot(root)
            latest = root / "channels" / "latest.json"
            latest.parent.mkdir(parents=True, exist_ok=True)
            latest.write_text('{"channel":"stable"}', encoding="utf-8")
            stdout = io.StringIO()
            code = main(
                ["--snapshot-root", str(root)],
                stdin=io.StringIO(json.dumps({
                    "protocol_version": HARNESS_PROTOCOL_VERSION,
                    "operation": "models.list",
                    "arguments": {},
                })),
                stdout=stdout,
            )
            response = strict_json_loads(stdout.getvalue())
            self.assertEqual(1, code)
            self.assertEqual("SNAPSHOT_INVALID", response["error"]["code"])
            self.assert_response_schema(response)
            self.assertTrue(snapshot.root.is_dir())

    def test_conflicting_selectors_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            snapshot = self.make_snapshot(root)
            stdout = io.StringIO()
            code = main(
                ["--snapshot-path", str(snapshot.root), "--snapshot-root", str(root)],
                stdin=io.StringIO(json.dumps({
                    "protocol_version": HARNESS_PROTOCOL_VERSION,
                    "operation": "models.list",
                    "arguments": {},
                })),
                stdout=stdout,
            )
            response = strict_json_loads(stdout.getvalue())
            self.assertEqual(1, code)
            self.assertEqual("SNAPSHOT_INVALID", response["error"]["code"])
            self.assertIn("snapshot-path cannot be combined", response["error"]["message"])

    def test_expected_digest_mismatch_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            snapshot = self.make_snapshot(root)
            stdout = io.StringIO()
            code = main(
                [
                    "--snapshot-root", str(root),
                    "--snapshot-id", snapshot.snapshot_id,
                    "--expected-content-digest", "sha256:" + "0" * 64,
                ],
                stdin=io.StringIO(json.dumps({
                    "protocol_version": HARNESS_PROTOCOL_VERSION,
                    "operation": "models.list",
                    "arguments": {},
                })),
                stdout=stdout,
            )
            response = strict_json_loads(stdout.getvalue())
            self.assertEqual(1, code)
            self.assertEqual("SNAPSHOT_INVALID", response["error"]["code"])
            self.assertIn("expected content digest", response["error"]["message"])

    def test_snapshot_path_in_request_arguments_is_never_used(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            snapshot = self.make_snapshot(Path(temporary))
            request = {
                "protocol_version": HARNESS_PROTOCOL_VERSION,
                "operation": "models.list",
                "arguments": {"snapshot_path": "/must-not-be-selected"},
            }
            response = handle_request(request, FoundationQueryCore(snapshot))
            self.assertEqual("UNSUPPORTED_FOUNDATION_OPERATION", response["result"]["status"])
            self.assertEqual("UNSUPPORTED_FOUNDATION_OPERATION", response["result"]["reason_code"])

    def test_query_path_has_no_network_or_source_adapter_access(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            snapshot = self.make_snapshot(Path(temporary))
            request = {
                "protocol_version": HARNESS_PROTOCOL_VERSION,
                "operation": "models.list",
                "arguments": {},
            }
            with patch.object(socket, "socket", side_effect=AssertionError("network access")), patch.object(
                socket, "create_connection", side_effect=AssertionError("network access")
            ), patch.object(urllib.request, "urlopen", side_effect=AssertionError("HTTP access")):
                code, _, response = self.run_exchange(request, snapshot)
            self.assertEqual(0, code)
            self.assertEqual("OK", response["result"]["status"])

    def test_query_path_does_not_import_source_adapters(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            snapshot = self.make_snapshot(Path(temporary))
            request = {
                "protocol_version": HARNESS_PROTOCOL_VERSION,
                "operation": "models.list",
                "arguments": {},
            }
            original_import = builtins.__import__

            def guarded_import(name: str, *args: object, **kwargs: object):
                if name == "src.ingest" or name.startswith("src.ingest."):
                    raise AssertionError(f"source adapter import: {name}")
                return original_import(name, *args, **kwargs)

            with patch.object(builtins, "__import__", side_effect=guarded_import):
                code, _, response = self.run_exchange(request, snapshot)
            self.assertEqual(0, code)
            self.assertEqual("OK", response["result"]["status"])

    def test_protocol_schemas_are_harness_neutral_and_allow_unknown_operations(self) -> None:
        validator = LocalSchemaValidator(SCHEMA_ROOT)
        request = {
            "protocol_version": HARNESS_PROTOCOL_VERSION,
            "operation": "recommend-model",
            "arguments": {},
        }
        self.assertEqual([], validator.validate(request, "harness_request_v0.schema.json"))
        self.assertEqual(
            [],
            validator.validate(
                {
                    "protocol_version": HARNESS_PROTOCOL_VERSION,
                    "operation": "models.list",
                    "result": {"status": "OK"},
                },
                "harness_response_v0.schema.json",
            ),
        )

    def test_skill_frontmatter_is_exactly_name_and_description(self) -> None:
        content = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        match = re.match(r"^---\n(.*?)\n---\n", content, re.DOTALL)
        self.assertIsNotNone(match)
        frontmatter = yaml.safe_load(match.group(1))
        self.assertEqual({"name", "description"}, set(frontmatter))
        self.assertEqual("agent-model-intelligence", frontmatter["name"])
        self.assertIn("validated AMI Foundation snapshots", frontmatter["description"])
        self.assertIn("Never use for ranking", frontmatter["description"])

    def test_agents_openai_yaml_is_minimal_and_valid(self) -> None:
        metadata = yaml.safe_load((SKILL_ROOT / "agents" / "openai.yaml").read_text(encoding="utf-8"))
        self.assertEqual({"interface"}, set(metadata))
        self.assertEqual(
            {"display_name", "short_description"},
            set(metadata["interface"]),
        )
        self.assertEqual("Agent Model Intelligence", metadata["interface"]["display_name"])
        self.assertTrue(25 <= len(metadata["interface"]["short_description"]) <= 64)

    def test_skill_references_resolve_directly(self) -> None:
        content = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        references = re.findall(r"\]\((references/[^)]+)\)", content)
        self.assertEqual(
            {"references/operations.md", "references/snapshot-binding.md", "references/semantic-boundary.md"},
            set(references),
        )
        self.assertTrue(all((SKILL_ROOT / reference).is_file() for reference in references))

    def test_skill_bundle_contains_no_snapshot_secret_or_source_data(self) -> None:
        paths = [path.relative_to(SKILL_ROOT).as_posix() for path in SKILL_ROOT.rglob("*") if path.is_file()]
        self.assertEqual(
            {
                "SKILL.md",
                "agents/openai.yaml",
                "references/operations.md",
                "references/snapshot-binding.md",
                "references/semantic-boundary.md",
            },
            set(paths),
        )
        material = "\n".join((SKILL_ROOT / path).read_text(encoding="utf-8") for path in paths)
        self.assertNotIn("ARTIFICIAL_ANALYSIS_API_KEY", material)
        self.assertNotIn("fixtures/", material)
        self.assertNotIn("response.json", material)
        self.assertNotIn("leaderboards.json", material)


if __name__ == "__main__":
    unittest.main()
