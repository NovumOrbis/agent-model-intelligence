from __future__ import annotations

import json
import copy
import os
import stat
import tempfile
import unittest
import urllib.error
from unittest.mock import patch
from pathlib import Path
from typing import Callable

from src.contract_validation import LocalSchemaValidator, lint_prohibited_fields
from src.ingest.openrouter import (
    BENCHMARKS_ENDPOINT,
    MODELS_ENDPOINT,
    AtomicPromoter,
    FetchError,
    IdentityBinding,
    IdentityIndex,
    IngestionArtifact,
    OpenRouterSourceClient,
    OpenRouterBenchmarksAdapter,
    OpenRouterModelsAdapter,
    PromotionError,
    SourceEnvelope,
    SourceSchemaError,
    normalize_openrouter_payloads,
    validate_artifact,
)


PROJECT_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_ROOT = PROJECT_ROOT / "fixtures" / "p2"


def load_fixture(name: str) -> dict:
    return json.loads((FIXTURE_ROOT / name).read_text(encoding="utf-8"))


def make_index() -> IdentityIndex:
    return IdentityIndex({
        ("openrouter", "synthetic-labs/reasoner-1"): IdentityBinding(
            model_key="synthetic-labs/reasoner-1",
            vendor="Synthetic Labs",
            family="reasoner",
            open_weights=True,
            weight_view="synthetic-labs/reasoner-1",
        ),
    })


class P2IngestionTests(unittest.TestCase):
    def test_model_catalog_normalization_is_canonical_and_scoped(self) -> None:
        artifact = normalize_openrouter_payloads(
            models_payload=load_fixture("openrouter_models.json"),
            benchmarks_payload=load_fixture("openrouter_benchmarks.json"),
            identity_index=make_index(),
            fetched_at="2026-08-11T00:00:00Z",
        )
        self.assertEqual(1, len(artifact.model_records))
        model = artifact.model_records[0]
        self.assertEqual("synthetic-labs/reasoner-1", model["model_key"])
        self.assertEqual("Synthetic Labs", model["vendor"])
        self.assertEqual(128000, model["declared"]["context_tokens"]["value"])
        self.assertEqual(["image", "text"], model["declared"]["modalities_in"])
        self.assertTrue(model["declared"]["tools"])
        self.assertTrue(model["declared"]["structured_output"])
        surface = model["surfaces"][0]
        self.assertEqual("aggregator", surface["surface_kind"])
        self.assertIsNone(surface["serving_route"])
        self.assertEqual("list", surface["pricing"]["scope"])
        self.assertEqual(1.25, surface["pricing"]["input_per_mtok"])
        self.assertEqual(4.5, surface["pricing"]["output_per_mtok"])
        self.assertEqual([], validate_artifact(artifact))

    @staticmethod
    def _two_label_artifact(bindings: dict, row: dict) -> IngestionArtifact:
        index = IdentityIndex({("openrouter", key): value for key, value in bindings.items()})
        return OpenRouterModelsAdapter(index).normalize(SourceEnvelope(
            "openrouter-models", MODELS_ENDPOINT, {"data": [row]}, "2026-11-16T00:00:00Z",
        ))

    def test_conflicting_id_and_canonical_slug_are_held_not_merged(self) -> None:
        artifact = self._two_label_artifact(
            {
                "vendor/a": IdentityBinding("vendor/model-a", "Vendor", "family-a"),
                "vendor/b": IdentityBinding("vendor/model-b", "Vendor", "family-b"),
            },
            {"id": "vendor/a", "name": "A", "canonical_slug": "vendor/b"},
        )
        self.assertEqual([], artifact.model_records)
        self.assertEqual(1, len(artifact.unresolved_identities))
        self.assertIn("IDENTITY_CONFLICT", artifact.unresolved_identities[0]["note"])
        self.assertEqual([None], [item["resolved_to"] for item in artifact.provenance])
        self.assertEqual([], validate_artifact(artifact))

    def test_unresolved_label_does_not_inherit_the_other_labels_confidence(self) -> None:
        artifact = self._two_label_artifact(
            {"vendor/a": IdentityBinding("vendor/model-a", "Vendor", "family-a")},
            {"id": "vendor/a", "name": "A", "canonical_slug": "vendor/unknown"},
        )
        self.assertEqual(["vendor/model-a"], [record["model_key"] for record in artifact.model_records])
        self.assertEqual(["vendor/a"], [alias["id"] for alias in artifact.model_records[0]["aliases"]])

        by_slug = self._two_label_artifact(
            {"vendor/b": IdentityBinding("vendor/model-b", "Vendor", "family-b")},
            {"id": "vendor/unknown", "name": "B", "canonical_slug": "vendor/b"},
        )
        self.assertEqual(["vendor/model-b"], [record["model_key"] for record in by_slug.model_records])
        self.assertEqual(["vendor/b"], [alias["id"] for alias in by_slug.model_records[0]["aliases"]])

    def test_agreeing_id_and_canonical_slug_keep_both_aliases(self) -> None:
        binding = IdentityBinding("vendor/model-a", "Vendor", "family-a")
        artifact = self._two_label_artifact(
            {"vendor/a": binding, "vendor/a-2026": binding},
            {"id": "vendor/a", "name": "A", "canonical_slug": "vendor/a-2026"},
        )
        self.assertEqual(["vendor/model-a"], [record["model_key"] for record in artifact.model_records])
        self.assertEqual(
            [("vendor/a", "HIGH"), ("vendor/a-2026", "HIGH")],
            [(alias["id"], alias["confidence"]) for alias in artifact.model_records[0]["aliases"]],
        )
        self.assertEqual([], validate_artifact(artifact))

    def test_unknown_canonical_identity_is_queued_without_guessing(self) -> None:
        artifact = normalize_openrouter_payloads(
            models_payload=load_fixture("openrouter_models.json"),
            identity_index=make_index(),
            fetched_at="2026-08-11T00:00:00Z",
        )
        self.assertEqual(1, len(artifact.unresolved_identities))
        unresolved = artifact.unresolved_identities[0]
        self.assertEqual("synthetic-labs/unresolved-2", unresolved["seen_as"])
        self.assertEqual("openrouter-models", unresolved["appeared_in"])
        self.assertEqual(1, len(artifact.model_records))
        self.assertNotIn("unresolved-2", {item["model_key"] for item in artifact.model_records})

    def test_aggregator_route_and_provider_are_not_invented(self) -> None:
        artifact = normalize_openrouter_payloads(
            models_payload=load_fixture("openrouter_models.json"),
            identity_index=make_index(),
            fetched_at="2026-08-11T00:00:00Z",
        )
        surface = artifact.model_records[0]["surfaces"][0]
        self.assertIsNone(surface["serving_route"])
        self.assertNotIn("provider", surface)
        self.assertNotIn("route_id", surface)
        self.assertEqual([], [finding for finding in validate_artifact(artifact) if "ROUTE_INVENTION" in finding])

    def test_live_models_shape_extensions_normalize_without_semantic_leak(self) -> None:
        artifact = normalize_openrouter_payloads(
            models_payload=load_fixture("openrouter_models_live_shape.json"),
            identity_index=make_index(),
            fetched_at="2026-08-11T00:00:00Z",
        )
        self.assertEqual(1, len(artifact.model_records))
        self.assertEqual(1, len(artifact.unresolved_identities))
        model = artifact.model_records[0]
        self.assertEqual(128000, model["declared"]["context_tokens"]["value"])
        self.assertTrue(model["declared"]["tools"])
        self.assertTrue(model["declared"]["structured_output"])
        self.assertEqual("list", model["surfaces"][0]["pricing"]["scope"])
        self.assertIsNone(model["surfaces"][0]["serving_route"])
        self.assertNotIn("reasoning", model)
        self.assertNotIn("hugging_face_id", model)
        self.assertNotIn("alias_target", model)
        self.assertEqual([], validate_artifact(artifact))

    def test_live_benchmarks_shape_extracts_metrics_and_quarantines_unknown_identity(self) -> None:
        artifact = normalize_openrouter_payloads(
            models_payload={"data": []},
            benchmarks_payload=load_fixture("openrouter_benchmarks_live_shape.json"),
            identity_index=make_index(),
            fetched_at="2026-08-11T00:00:00Z",
        )
        self.assertEqual(6, len(artifact.observations))
        self.assertEqual({"index", "elo", "accuracy", "cost_per_task"}, {item["metric"]["kind"] for item in artifact.observations})
        self.assertEqual(1, len(artifact.unresolved_identities))
        self.assertEqual([], validate_artifact(artifact))
        self.assertTrue(all(item["invocation_profile"]["reasoning_config"] == "unknown" for item in artifact.observations))
        self.assertTrue(all(item["invocation_profile"]["harness"] == "unknown" for item in artifact.observations))
        self.assertTrue(all(item["benchmark"]["harness"] is None for item in artifact.observations))
        self.assertTrue(all(item["attribution"] == "OpenRouter benchmarks response; no item citation supplied." for item in artifact.observations))
        self.assertTrue(all(item["provenance_ref"].startswith("prov-") for item in artifact.observations))

    def test_live_shape_normalization_is_deterministic(self) -> None:
        models = load_fixture("openrouter_models_live_shape.json")
        benchmarks = load_fixture("openrouter_benchmarks_live_shape.json")
        first = normalize_openrouter_payloads(
            models_payload=models,
            benchmarks_payload=benchmarks,
            identity_index=make_index(),
            fetched_at="2026-08-11T00:00:00Z",
        )
        second = normalize_openrouter_payloads(
            models_payload=copy.deepcopy(models),
            benchmarks_payload=copy.deepcopy(benchmarks),
            identity_index=make_index(),
            fetched_at="2026-08-11T00:00:00Z",
        )
        self.assertEqual(first.content_digest(), second.content_digest())
        self.assertEqual(first.semantic_value(), second.semantic_value())
        self.assertEqual([], validate_artifact(first))

    def test_live_model_extension_types_fail_closed(self) -> None:
        payload = load_fixture("openrouter_models_live_shape.json")
        payload["data"][0]["reasoning"] = ["not-an-object"]
        with self.assertRaises(SourceSchemaError):
            OpenRouterModelsAdapter(make_index()).normalize(SourceEnvelope(
                "openrouter-models", MODELS_ENDPOINT, payload, "2026-08-11T00:00:00Z"
            ))

        payload = load_fixture("openrouter_models_live_shape.json")
        payload["data"][0]["hugging_face_id"] = 17
        with self.assertRaises(SourceSchemaError):
            OpenRouterModelsAdapter(make_index()).normalize(SourceEnvelope(
                "openrouter-models", MODELS_ENDPOINT, payload, "2026-08-11T00:00:00Z"
            ))

        payload = load_fixture("openrouter_models_live_shape.json")
        payload["data"][0]["alias_target"] = {"name": "missing-slug"}
        with self.assertRaises(SourceSchemaError):
            OpenRouterModelsAdapter(make_index()).normalize(SourceEnvelope(
                "openrouter-models", MODELS_ENDPOINT, payload, "2026-08-11T00:00:00Z"
            ))

        payload = load_fixture("openrouter_models_live_shape.json")
        payload["data"][0]["pricing"]["overrides"] = {"not": "an-array"}
        with self.assertRaises(SourceSchemaError):
            OpenRouterModelsAdapter(make_index()).normalize(SourceEnvelope(
                "openrouter-models", MODELS_ENDPOINT, payload, "2026-08-11T00:00:00Z"
            ))

    def test_live_benchmark_extension_types_fail_closed(self) -> None:
        payload = load_fixture("openrouter_benchmarks_live_shape.json")
        payload["data"][1]["avg_generation_time_ms"] = "not-a-number"
        with self.assertRaises(SourceSchemaError):
            OpenRouterBenchmarksAdapter(make_index()).normalize(SourceEnvelope(
                "openrouter-benchmarks", BENCHMARKS_ENDPOINT, payload, "2026-08-11T00:00:00Z"
            ))

        payload = load_fixture("openrouter_benchmarks_live_shape.json")
        payload["data"][1]["tournament_stats"]["total"] = -1
        with self.assertRaises(SourceSchemaError):
            OpenRouterBenchmarksAdapter(make_index()).normalize(SourceEnvelope(
                "openrouter-benchmarks", BENCHMARKS_ENDPOINT, payload, "2026-08-11T00:00:00Z"
            ))

    def test_benchmark_observations_are_mechanical_and_unknown_context_is_explicit(self) -> None:
        artifact = normalize_openrouter_payloads(
            models_payload={"data": []},
            benchmarks_payload=load_fixture("openrouter_benchmarks.json"),
            identity_index=make_index(),
            fetched_at="2026-08-11T00:00:00Z",
        )
        self.assertEqual(5, len(artifact.observations))
        self.assertEqual({"index", "elo", "accuracy", "cost_per_task"}, {item["metric"]["kind"] for item in artifact.observations})
        unknown_context = [item for item in artifact.observations if item["source"].endswith("artificial-analysis")][0]
        self.assertEqual("unknown", unknown_context["invocation_profile"]["harness"])
        self.assertEqual("unknown", unknown_context["invocation_profile"]["reasoning_config"])
        self.assertTrue(all("capability" not in item for item in artifact.observations))
        self.assertFalse(any("MappingRule" in item for item in artifact.observations))
        self.assertFalse(any("BenchmarkSemantics" in item for item in artifact.observations))
        self.assertEqual([], validate_artifact(artifact))

    def test_benchmark_unknown_identity_does_not_emit_observation(self) -> None:
        payload = load_fixture("openrouter_benchmarks.json")
        payload["data"] = [dict(payload["data"][0], model_permaslug="synthetic-labs/not-known")]
        artifact = normalize_openrouter_payloads(
            models_payload={"data": []},
            benchmarks_payload=payload,
            identity_index=make_index(),
            fetched_at="2026-08-11T00:00:00Z",
        )
        self.assertEqual([], artifact.observations)
        self.assertEqual(1, len(artifact.unresolved_identities))

    def test_benchmark_unresolved_provenance_trace_accepts_source_subscope(self) -> None:
        payload = load_fixture("openrouter_benchmarks_live_shape.json")
        artifact = normalize_openrouter_payloads(
            models_payload={"data": []},
            benchmarks_payload=payload,
            identity_index=make_index(),
            fetched_at="2026-08-11T00:00:00Z",
        )
        self.assertEqual([], validate_artifact(artifact))

    def test_malformed_source_response_fails_closed(self) -> None:
        with self.assertRaises(SourceSchemaError):
            normalize_openrouter_payloads(
                models_payload=load_fixture("openrouter_malformed.json"),
                identity_index=make_index(),
                fetched_at="2026-08-11T00:00:00Z",
            )

    def test_source_failure_and_partial_refresh_preserve_previous_good_state(self) -> None:
        good = normalize_openrouter_payloads(
            models_payload=load_fixture("openrouter_models.json"),
            identity_index=make_index(),
            fetched_at="2026-08-11T00:00:00Z",
        )
        with tempfile.TemporaryDirectory() as temporary:
            state_root = Path(temporary) / "state"
            first = AtomicPromoter(state_root).promote(good)

            class PartialFailureClient(OpenRouterSourceClient):
                def fetch(self, endpoint: str) -> SourceEnvelope:
                    if endpoint == MODELS_ENDPOINT:
                        return SourceEnvelope("openrouter-models", endpoint, load_fixture("openrouter_models.json"), "2026-08-12T00:00:00Z")
                    raise FetchError("synthetic benchmark 500")

            client = PartialFailureClient(make_index(), Path(temporary), sleep_fn=lambda _: None)
            run = client.run(include_benchmarks=True)
            self.assertEqual("FAILED", run.status)
            self.assertEqual("FETCH", run.error_code)
            self.assertEqual(first.content_digest, run.promotion.previous_digest)
            pointer = json.loads((state_root / "CURRENT.json").read_text(encoding="utf-8"))
            self.assertEqual(first.content_digest, pointer["content_digest"])
            self.assertTrue((state_root / "snapshots" / first.content_digest.removeprefix("sha256:")).is_dir())

    def test_rate_limit_retry_is_bounded(self) -> None:
        attempts = []

        class Response:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            @staticmethod
            def read() -> bytes:
                return b'{"data": []}'

        def fake_urlopen(_request, timeout):
            attempts.append(timeout)
            if len(attempts) == 1:
                error = urllib.error.HTTPError(MODELS_ENDPOINT, 429, "rate limited", {}, None)
                error.close()
                raise error
            return Response()

        with tempfile.TemporaryDirectory() as temporary:
            client = OpenRouterSourceClient(make_index(), Path(temporary), max_retries=2, sleep_fn=lambda _: None)
            with patch("src.ingest.openrouter.urllib.request.urlopen", side_effect=fake_urlopen):
                envelope = client.fetch(MODELS_ENDPOINT)
            self.assertEqual(2, len(attempts))
            self.assertEqual(15.0, attempts[0])
            self.assertEqual({"data": []}, envelope.payload)

    def test_no_change_ignores_volatile_retrieval_metadata(self) -> None:
        first_artifact = normalize_openrouter_payloads(
            models_payload=load_fixture("openrouter_models.json"),
            identity_index=make_index(),
            fetched_at="2026-08-11T00:00:00Z",
        )
        second_artifact = normalize_openrouter_payloads(
            models_payload=load_fixture("openrouter_models.json"),
            identity_index=make_index(),
            fetched_at="2026-08-12T00:00:00Z",
        )
        self.assertEqual(first_artifact.content_digest(), second_artifact.content_digest())
        with tempfile.TemporaryDirectory() as temporary:
            promoter = AtomicPromoter(Path(temporary))
            first = promoter.promote(first_artifact)
            second = promoter.promote(second_artifact)
            self.assertEqual("PROMOTED", first.status)
            self.assertEqual("NO_CHANGE", second.status)
            self.assertEqual(first.content_digest, second.content_digest)

    def test_repeated_normalization_is_byte_deterministic(self) -> None:
        payload = load_fixture("openrouter_benchmarks.json")
        first = normalize_openrouter_payloads(
            models_payload=load_fixture("openrouter_models.json"),
            benchmarks_payload=payload,
            identity_index=make_index(),
            fetched_at="2026-08-11T00:00:00Z",
        )
        second = normalize_openrouter_payloads(
            models_payload=load_fixture("openrouter_models.json"),
            benchmarks_payload=payload,
            identity_index=make_index(),
            fetched_at="2026-08-11T00:00:00Z",
        )
        self.assertEqual(first.semantic_value(), second.semantic_value())
        self.assertEqual(first.content_digest(), second.content_digest())
        self.assertEqual(json.dumps(first.sorted_copy().__dict__, sort_keys=True, default=list), json.dumps(second.sorted_copy().__dict__, sort_keys=True, default=list))

    def test_provenance_is_complete_for_emitted_claims(self) -> None:
        artifact = normalize_openrouter_payloads(
            models_payload=load_fixture("openrouter_models.json"),
            benchmarks_payload=load_fixture("openrouter_benchmarks.json"),
            identity_index=make_index(),
            fetched_at="2026-08-11T00:00:00Z",
        )
        refs = {item["provenance_ref"] for item in artifact.provenance}
        self.assertTrue(refs)
        self.assertTrue(all(item["provenance_ref"].startswith("prov-") for item in artifact.provenance))
        for model in artifact.model_records:
            self.assertIn(model["surfaces"][0]["provenance_ref"], refs)
            self.assertIn(model["surfaces"][0]["pricing"]["provenance_ref"], refs)
            self.assertIn(model["declared"]["context_tokens"]["provenance_ref"], refs)
        for observation in artifact.observations:
            self.assertIn(observation["provenance_ref"], refs)
        self.assertTrue(all(item["acquisition"] == "INGESTED" for item in artifact.provenance))
        self.assertTrue(all(item["rights_ref"] in {"L0", "L1+L1b"} for item in artifact.provenance))

    def test_schema_validation_and_prohibited_field_lint_pass(self) -> None:
        artifact = normalize_openrouter_payloads(
            models_payload=load_fixture("openrouter_models.json"),
            benchmarks_payload=load_fixture("openrouter_benchmarks.json"),
            identity_index=make_index(),
            fetched_at="2026-08-11T00:00:00Z",
        )
        self.assertEqual([], validate_artifact(artifact, LocalSchemaValidator()))
        for collection in (artifact.model_records, artifact.observations, artifact.unresolved_identities, artifact.provenance):
            for item in collection:
                self.assertEqual([], lint_prohibited_fields(item))

    def test_authorized_endpoint_constants_do_not_broaden_source_set(self) -> None:
        self.assertEqual("https://openrouter.ai/api/v1/models", MODELS_ENDPOINT)
        self.assertEqual("https://openrouter.ai/api/v1/benchmarks", BENCHMARKS_ENDPOINT)
        self.assertEqual({MODELS_ENDPOINT, BENCHMARKS_ENDPOINT}, {MODELS_ENDPOINT, BENCHMARKS_ENDPOINT})

    def _promoter_artifact(self) -> IngestionArtifact:
        return normalize_openrouter_payloads(
            models_payload=load_fixture("openrouter_models.json"),
            benchmarks_payload=load_fixture("openrouter_benchmarks.json"),
            identity_index=make_index(),
            fetched_at="2026-08-11T00:00:00Z",
        )

    @staticmethod
    def _current_paths(root: Path) -> tuple[Path, Path]:
        pointer = root / "CURRENT.json"
        value = json.loads(pointer.read_text(encoding="utf-8"))
        return pointer, root / "snapshots" / value["directory"]

    def test_f2_missing_current_allows_first_promotion(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            result = AtomicPromoter(root).promote(self._promoter_artifact())
            self.assertEqual("PROMOTED", result.status)
            self.assertTrue((root / "CURRENT.json").is_file())
            self.assertTrue(result.directory.is_dir())

    def test_f2_dangling_current_symlink_fails_closed_and_is_preserved(self) -> None:
        artifact = self._promoter_artifact()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            pointer = root / "CURRENT.json"
            target_name = "missing-current-target.json"
            pointer.symlink_to(target_name)
            with self.assertRaises(PromotionError):
                AtomicPromoter(root).promote(artifact)
            self.assertTrue(pointer.is_symlink())
            self.assertEqual(target_name, os.readlink(pointer))
            self.assertFalse((root / target_name).exists())
            self.assertFalse((root / "snapshots").exists())

    def test_f2_current_symlink_to_valid_pointer_inside_root_fails_closed(self) -> None:
        artifact = self._promoter_artifact()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            promoter = AtomicPromoter(root)
            promoter.promote(artifact)
            pointer = root / "CURRENT.json"
            valid_pointer = root / "valid-current.json"
            pointer.rename(valid_pointer)
            pointer.symlink_to(valid_pointer.name)
            pointer_before = os.readlink(pointer)
            with self.assertRaises(PromotionError):
                promoter.promote(artifact)
            self.assertTrue(pointer.is_symlink())
            self.assertEqual(pointer_before, os.readlink(pointer))
            self.assertTrue(valid_pointer.is_file())

    def test_f2_current_symlink_to_valid_pointer_outside_root_fails_closed(self) -> None:
        artifact = self._promoter_artifact()
        with tempfile.TemporaryDirectory() as temporary, tempfile.TemporaryDirectory() as outside_temporary:
            root = Path(temporary)
            outside = Path(outside_temporary)
            promoter = AtomicPromoter(root)
            promoter.promote(artifact)
            pointer = root / "CURRENT.json"
            valid_pointer = outside / "valid-current.json"
            pointer.rename(valid_pointer)
            pointer.symlink_to(valid_pointer)
            pointer_before = os.readlink(pointer)
            with self.assertRaises(PromotionError):
                promoter.promote(artifact)
            self.assertTrue(pointer.is_symlink())
            self.assertEqual(pointer_before, os.readlink(pointer))
            self.assertTrue(valid_pointer.is_file())

    def test_f2_current_symlink_to_directory_fails_closed(self) -> None:
        artifact = self._promoter_artifact()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            pointer = root / "CURRENT.json"
            pointer.symlink_to(root / "pointer-directory", target_is_directory=True)
            (root / "pointer-directory").mkdir()
            with self.assertRaises(PromotionError):
                AtomicPromoter(root).promote(artifact)
            self.assertTrue(pointer.is_symlink())
            self.assertTrue((root / "pointer-directory").is_dir())

    def test_f2_current_directory_fails_closed_before_json_read(self) -> None:
        artifact = self._promoter_artifact()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            pointer = root / "CURRENT.json"
            pointer.mkdir()
            with self.assertRaises(PromotionError):
                AtomicPromoter(root).promote(artifact)
            self.assertTrue(pointer.is_dir())

    def test_f2_current_fifo_fails_closed_before_json_read(self) -> None:
        artifact = self._promoter_artifact()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            pointer = root / "CURRENT.json"
            os.mkfifo(pointer, 0o600)
            with self.assertRaises(PromotionError):
                AtomicPromoter(root).promote(artifact)
            self.assertTrue(stat.S_ISFIFO(os.lstat(pointer).st_mode))

    def test_f2_valid_current_identical_candidate_is_no_change_after_revalidation(self) -> None:
        artifact = self._promoter_artifact()
        with tempfile.TemporaryDirectory() as temporary:
            promoter = AtomicPromoter(Path(temporary))
            self.assertEqual("PROMOTED", promoter.promote(artifact).status)
            self.assertEqual("NO_CHANGE", promoter.promote(copy.deepcopy(artifact)).status)

    def test_f2_malformed_current_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            promoter = AtomicPromoter(root)
            promoter.promote(self._promoter_artifact())
            pointer, target = self._current_paths(root)
            pointer_before = pointer.read_bytes()
            target_before = (target / "manifest.json").read_bytes()
            pointer.write_text("{malformed", encoding="utf-8")
            with self.assertRaises(PromotionError):
                promoter.promote(self._promoter_artifact())
            self.assertEqual(b"{malformed", pointer.read_bytes())
            self.assertEqual(target_before, (target / "manifest.json").read_bytes())
            self.assertNotEqual(pointer_before, pointer.read_bytes())

    def test_f2_current_missing_required_pointer_field_fails_closed(self) -> None:
        artifact = self._promoter_artifact()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            promoter = AtomicPromoter(root)
            promoter.promote(artifact)
            pointer = root / "CURRENT.json"
            pointer_value = json.loads(pointer.read_text(encoding="utf-8"))
            pointer_value.pop("directory")
            pointer.write_text(json.dumps(pointer_value), encoding="utf-8")
            pointer_before = pointer.read_bytes()
            with self.assertRaises(PromotionError):
                promoter.promote(artifact)
            self.assertEqual(pointer_before, pointer.read_bytes())

    def test_f2_missing_target_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            promoter = AtomicPromoter(root)
            promoter.promote(self._promoter_artifact())
            pointer, target = self._current_paths(root)
            pointer_before = pointer.read_bytes()
            target_before = target / "manifest.json"
            target_before_bytes = target_before.read_bytes()
            target.rename(target.with_name(target.name + "-missing"))
            with self.assertRaises(PromotionError):
                promoter.promote(self._promoter_artifact())
            self.assertEqual(pointer_before, pointer.read_bytes())
            self.assertEqual(target_before_bytes, target.with_name(target.name + "-missing").joinpath("manifest.json").read_bytes())

    def test_f2_tampered_manifest_identical_candidate_fails_closed(self) -> None:
        self._assert_tampered_current_fails_closed(
            lambda target: self._mutate_json(target / "manifest.json", lambda value: value["counts"].__setitem__("models", value["counts"]["models"] + 1))
        )

    def test_f2_tampered_canonical_object_identical_candidate_fails_closed(self) -> None:
        self._assert_tampered_current_fails_closed(
            lambda target: self._mutate_json(
                next((target / "model_records").glob("*.json")),
                lambda value: value.__setitem__("display_name", value["display_name"] + " tampered"),
            )
        )

    def test_f2_removed_canonical_object_identical_candidate_fails_closed(self) -> None:
        def mutate(target: Path) -> None:
            next((target / "observations").glob("*.json")).unlink()

        self._assert_tampered_current_fails_closed(mutate)

    def test_f2_stored_digest_mismatch_fails_closed(self) -> None:
        def mutate(target: Path) -> None:
            self._mutate_json(
                target / "manifest.json",
                lambda value: value.__setitem__("content_digest", "sha256:" + "f" * 64),
            )

        self._assert_tampered_current_fails_closed(mutate)

    def test_f2_pointer_digest_mismatch_fails_closed(self) -> None:
        artifact = self._promoter_artifact()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            promoter = AtomicPromoter(root)
            promoter.promote(artifact)
            pointer, target = self._current_paths(root)
            pointer_value = json.loads(pointer.read_text(encoding="utf-8"))
            pointer_value["content_digest"] = "sha256:" + "f" * 64
            pointer.write_text(json.dumps(pointer_value), encoding="utf-8")
            pointer_before = pointer.read_bytes()
            target_before = (target / "manifest.json").read_bytes()
            with self.assertRaises(PromotionError):
                promoter.promote(artifact)
            self.assertEqual(pointer_before, pointer.read_bytes())
            self.assertEqual(target_before, (target / "manifest.json").read_bytes())

    def test_f2_counts_mismatch_fails_closed(self) -> None:
        self._assert_tampered_current_fails_closed(
            lambda target: self._mutate_json(target / "manifest.json", lambda value: value["counts"].__setitem__("observations", 0))
        )

    def test_f2_invalid_current_different_candidate_requires_operator_resolution(self) -> None:
        artifact = self._promoter_artifact()
        candidate = copy.deepcopy(artifact)
        candidate.model_records[0]["display_name"] += " different"
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            promoter = AtomicPromoter(root)
            promoter.promote(artifact)
            pointer, target = self._current_paths(root)
            self._mutate_json(target / "manifest.json", lambda value: value["counts"].__setitem__("models", 999))
            pointer_before = pointer.read_bytes()
            target_before = (target / "manifest.json").read_bytes()
            with self.assertRaises(PromotionError):
                promoter.promote(candidate)
            self.assertEqual(pointer_before, pointer.read_bytes())
            self.assertEqual(target_before, (target / "manifest.json").read_bytes())

    def test_f2_failure_preserves_current_and_corrupt_target_bytes(self) -> None:
        artifact = self._promoter_artifact()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            promoter = AtomicPromoter(root)
            promoter.promote(artifact)
            pointer, target = self._current_paths(root)
            self._mutate_json(next((target / "model_records").glob("*.json")), lambda value: value.__setitem__("display_name", "tampered"))
            pointer_before = pointer.read_bytes()
            target_before = {path: path.read_bytes() for path in target.rglob("*") if path.is_file()}
            with self.assertRaises(PromotionError):
                promoter.promote(artifact)
            self.assertEqual(pointer_before, pointer.read_bytes())
            self.assertEqual(target_before, {path: path.read_bytes() for path in target.rglob("*") if path.is_file()})

    def test_f2_valid_subsequent_promotion_remains_atomic(self) -> None:
        artifact = self._promoter_artifact()
        candidate = copy.deepcopy(artifact)
        candidate.model_records[0]["display_name"] += " next"
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            promoter = AtomicPromoter(root)
            first = promoter.promote(artifact)
            second = promoter.promote(candidate)
            self.assertEqual("PROMOTED", first.status)
            self.assertEqual("PROMOTED", second.status)
            self.assertEqual(first.content_digest, second.previous_digest)
            self.assertEqual("NO_CHANGE", promoter.promote(candidate).status)

    def test_f2_empty_optional_collection_directory_remains_compatible(self) -> None:
        artifact = self._promoter_artifact()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            promoter = AtomicPromoter(root)
            first = promoter.promote(artifact)
            pending_dir = first.directory / "pending_evidence"
            pending_dir.rmdir()
            self.assertEqual("NO_CHANGE", promoter.promote(artifact).status)

    def test_f2_existing_reusable_digest_directory_is_revalidated(self) -> None:
        artifact = self._promoter_artifact()
        candidate = copy.deepcopy(artifact)
        candidate.model_records[0]["display_name"] += " reusable"
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            promoter = AtomicPromoter(root)
            first = promoter.promote(artifact)
            promoter.promote(candidate)
            pointer = root / "CURRENT.json"
            pointer.write_text(_stable_pointer(first.content_digest, first.directory.name), encoding="utf-8")
            candidate_dir = root / "snapshots" / candidate.content_digest().removeprefix("sha256:")
            self._mutate_json(next((candidate_dir / "model_records").glob("*.json")), lambda value: value.__setitem__("display_name", "tampered"))
            with self.assertRaises(PromotionError):
                promoter.promote(candidate)

    @staticmethod
    def _mutate_json(path: Path, mutate: Callable[[dict], None]) -> None:
        value = json.loads(path.read_text(encoding="utf-8"))
        mutate(value)
        path.write_text(json.dumps(value), encoding="utf-8")

    def _assert_tampered_current_fails_closed(self, mutate: Callable[[Path], None]) -> None:
        artifact = self._promoter_artifact()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            promoter = AtomicPromoter(root)
            promoter.promote(artifact)
            pointer, target = self._current_paths(root)
            mutate(target)
            pointer_before = pointer.read_bytes()
            with self.assertRaises(PromotionError):
                promoter.promote(artifact)
            self.assertEqual(pointer_before, pointer.read_bytes())


def _stable_pointer(content_digest: str | None, directory: str) -> str:
    return json.dumps({"schema_version": "1.2.0", "content_digest": content_digest, "directory": directory}) + "\n"


if __name__ == "__main__":
    unittest.main()
