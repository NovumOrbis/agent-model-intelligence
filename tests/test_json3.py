from __future__ import annotations

import copy
import hashlib
import json
import math
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from src.contract_validation import (
    LocalSchemaValidator,
    strict_json_dumps,
    strict_json_loads,
)
from src.foundation import FoundationError, FoundationSnapshot
from src.ingest.codex_radar import (
    BENCHMARKS_ENDPOINT as CODEX_BENCHMARKS_ENDPOINT,
    CodexRadarPromoter,
    IdentityBinding as CodexIdentityBinding,
    IdentityIndex as CodexIdentityIndex,
    SourceSchemaError as CodexSourceSchemaError,
    _number as codex_number,
    _parse_json_body as parse_codex_json,
    normalize_codex_radar_payloads,
    table_endpoint,
    validate_codex_radar_artifact,
)
from src.ingest.openrouter import (
    AtomicPromoter,
    BENCHMARKS_ENDPOINT,
    IdentityBinding,
    IdentityIndex,
    SourceSchemaError,
    _decimal_price,
    _number,
    _parse_json_body as parse_openrouter_json,
    _stable_json as openrouter_stable_json,
    normalize_openrouter_payloads,
    validate_artifact,
)
from src.snapshot_publication import LocalSnapshotPublisher, PublicationError


ROOT = Path(__file__).resolve().parents[1]
FOUNDATION_ARTIFACT = ROOT / "fixtures" / "foundation" / "synthetic_artifact"
P2_FIXTURES = ROOT / "fixtures" / "p2"
CODEX_FIXTURES = ROOT / "fixtures" / "codex_radar"


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def foundation_objects() -> dict[str, list[dict]]:
    objects: dict[str, list[dict]] = {
        name: [] for name in (
            "model_records",
            "observations",
            "provenance",
            "conflicts",
            "unresolved_identities",
            "pending_evidence",
        )
    }
    for name in objects:
        directory = FOUNDATION_ARTIFACT / name
        if directory.is_dir():
            objects[name] = [read_json(path) for path in sorted(directory.glob("*.json"))]
    return objects


def openrouter_identity_index() -> IdentityIndex:
    return IdentityIndex({
        ("openrouter", "synthetic-labs/reasoner-1"): IdentityBinding(
            model_key="synthetic-labs/reasoner-1",
            vendor="Synthetic Labs",
            family="reasoner",
            open_weights=True,
            weight_view="synthetic-labs/reasoner-1",
        ),
    })


def openrouter_artifact():
    return normalize_openrouter_payloads(
        models_payload=read_json(P2_FIXTURES / "openrouter_models.json"),
        benchmarks_payload=read_json(P2_FIXTURES / "openrouter_benchmarks.json"),
        identity_index=openrouter_identity_index(),
        fetched_at="2026-08-11T00:00:00Z",
    )


def codex_identity_index() -> CodexIdentityIndex:
    return CodexIdentityIndex({
        ("codex-radar", "openai/gpt-5.6-luna"): CodexIdentityBinding(
            model_key="openai/gpt-5.6-luna",
            vendor="openai",
            family="gpt",
            mapping_basis="exact_id",
            confidence="HIGH",
        ),
    })


def codex_artifact():
    return normalize_codex_radar_payloads(
        catalog_payload=read_json(CODEX_FIXTURES / "benchmarks.json"),
        table_payload=read_json(CODEX_FIXTURES / "table_deepswe.json"),
        identity_index=codex_identity_index(),
        benchmark_id="deepswe",
        fetched_at="2026-08-12T01:00:00Z",
    )


def publication_result() -> dict:
    objects = foundation_objects()
    return {
        **objects,
        "source_status": {
            "synthetic-catalog": "ok",
            "synthetic-eval": "ok",
        },
    }


class JSON3ParserAndPrimitiveTests(unittest.TestCase):
    def test_parser_matrix_p1_to_p10_and_strings_t1(self) -> None:
        self.assertEqual(7, strict_json_loads("7"))
        self.assertEqual(1.25, strict_json_loads("1.25"))
        self.assertEqual("NaN", strict_json_loads('{"label":"NaN"}')["label"])
        for payload in (
            "NaN",
            "Infinity",
            "-Infinity",
            '{"nested":{"value":NaN}}',
            "[Infinity]",
            '{"value":1e309}',
            '{"value":-1e309}',
        ):
            with self.subTest(payload=payload):
                with self.assertRaises(ValueError):
                    strict_json_loads(payload)

    def test_direct_numeric_and_schema_number_matrix(self) -> None:
        for value in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(value=value):
                with self.assertRaises(SourceSchemaError):
                    _number(value, "value")
                with self.assertRaises(CodexSourceSchemaError):
                    codex_number(value, "value")
                findings = LocalSchemaValidator().validate({"value": value}, "observation.schema.json")
                self.assertTrue(findings)
        self.assertFalse(LocalSchemaValidator._is_number(True))
        with self.assertRaises(SourceSchemaError):
            _number(True, "value")
        self.assertEqual(1.25, _number(1.25, "value"))

    def test_decimal_matrix_m1_to_m5(self) -> None:
        for value in ("NaN", "Infinity", "-Infinity", Decimal("NaN"), Decimal("Infinity")):
            with self.subTest(value=value):
                with self.assertRaises(SourceSchemaError):
                    _decimal_price(value, "price")
        self.assertEqual(1_250_000.0, _decimal_price(Decimal("1.25"), "price"))
        with self.assertRaises(SourceSchemaError):
            _decimal_price(Decimal("1e100000"), "price")

    def test_serializer_matrix_s1_to_s4(self) -> None:
        expected = '{"nested":[0,2.5],"value":1.25}'
        self.assertEqual(expected, strict_json_dumps(
            {"value": 1.25, "nested": [0, 2.5]},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ))
        self.assertEqual(expected, openrouter_stable_json(
            {"value": 1.25, "nested": [0, 2.5]},
        ))
        for value in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    strict_json_dumps({"value": value})


class JSON3AdapterAndAtomicityTests(unittest.TestCase):
    def test_openrouter_source_direct_mapping_and_atomicity(self) -> None:
        source = read_json(P2_FIXTURES / "openrouter_benchmarks.json")
        for lexeme in ("NaN", "1e309"):
            with self.subTest(lexeme=lexeme):
                body = json.dumps(source).replace("71.2", lexeme)
                with self.assertRaises(Exception):
                    parse_openrouter_json(body, BENCHMARKS_ENDPOINT)

        valid = openrouter_artifact()
        self.assertEqual([], validate_artifact(valid))
        poisoned = copy.deepcopy(valid)
        poisoned.observations[0]["metric"]["value"] = float("nan")
        self.assertTrue(validate_artifact(poisoned))
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            promoted = AtomicPromoter(root).promote(valid)
            pointer_before = (root / "CURRENT.json").read_bytes()
            snapshot_before = sorted((root / "snapshots").iterdir())
            with self.assertRaises(Exception):
                AtomicPromoter(root).promote(poisoned)
            self.assertEqual("PROMOTED", promoted.status)
            self.assertEqual(pointer_before, (root / "CURRENT.json").read_bytes())
            self.assertEqual(snapshot_before, sorted((root / "snapshots").iterdir()))

    def test_codex_source_direct_mapping_range_and_atomicity(self) -> None:
        source = read_json(CODEX_FIXTURES / "table_deepswe_live_shape.json")
        for lexeme in ("NaN", "1e309"):
            with self.subTest(lexeme=lexeme):
                body = json.dumps(source).replace("0.333", lexeme)
                with self.assertRaises(Exception):
                    parse_codex_json(body, table_endpoint("synthetic-bench"))

        for value in (float("nan"), float("inf")):
            with self.subTest(value=value):
                with self.assertRaises(CodexSourceSchemaError):
                    codex_number(value, "rate", minimum=0.0, maximum=1.0)
        valid = codex_artifact()
        self.assertEqual([], validate_codex_radar_artifact(valid))
        poisoned = copy.deepcopy(valid)
        poisoned.observations[0]["metric"]["value"] = float("nan")
        self.assertTrue(validate_codex_radar_artifact(poisoned))
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            promoted = CodexRadarPromoter(root).promote(valid)
            pointer_before = (root / "CURRENT.json").read_bytes()
            with self.assertRaises(Exception):
                CodexRadarPromoter(root).promote(poisoned)
            self.assertEqual("PROMOTED", promoted.status)
            self.assertEqual(pointer_before, (root / "CURRENT.json").read_bytes())

    def test_stored_nonfinite_state_is_invalid_not_missing_or_repaired(self) -> None:
        valid = openrouter_artifact()
        target_obs_id = min(
            observation["obs_id"] for observation in valid.observations
        )
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            promoted = AtomicPromoter(root).promote(valid)
            self.assertEqual("PROMOTED", promoted.status)
            pointer_before = (root / "CURRENT.json").read_bytes()
            observation_files = sorted(
                (root / "snapshots").glob("*/observations/*.json")
            )
            matches = []
            for path in observation_files:
                record = strict_json_loads(path.read_text(encoding="utf-8"))
                if record.get("obs_id") == target_obs_id:
                    matches.append((path, record))
            self.assertEqual(1, len(matches))
            observation_file, record = matches[0]
            metric_value = record["metric"]["value"]
            self.assertNotIsInstance(metric_value, bool)
            self.assertIsInstance(metric_value, (int, float))
            self.assertTrue(math.isfinite(metric_value))
            record["metric"]["value"] = float("nan")
            poisoned_bytes = (
                json.dumps(
                    record,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                    allow_nan=True,
                )
                + "\n"
            ).encode("utf-8")
            self.assertIn(b'"value":NaN', poisoned_bytes)
            with self.assertRaises(ValueError):
                strict_json_loads(poisoned_bytes.decode("utf-8"))
            observation_file.write_bytes(poisoned_bytes)
            with self.assertRaises(Exception):
                AtomicPromoter(root).promote(valid)
            self.assertEqual(pointer_before, (root / "CURRENT.json").read_bytes())
            self.assertEqual(poisoned_bytes, observation_file.read_bytes())
            with tempfile.TemporaryDirectory() as missing:
                self.assertEqual("PROMOTED", AtomicPromoter(Path(missing)).promote(valid).status)


class JSON3FoundationAndPublicationTests(unittest.TestCase):
    def test_foundation_nonfinite_create_load_and_pointer_atomicity(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            valid = FoundationSnapshot.create(
                output_root=root,
                objects=foundation_objects(),
                generated_at="2026-08-11T00:00:00Z",
                set_current=False,
            )
            valid.set_current(root, published_at="2026-08-11T00:00:00Z")
            pointer_before = (root / "channels" / "latest.json").read_bytes()
            snapshots_before = sorted((root / "snapshots").iterdir())
            for value in (float("nan"), float("inf"), float("-inf")):
                with self.subTest(value=value):
                    poisoned = foundation_objects()
                    poisoned["observations"][0]["metric"]["value"] = value
                    with self.assertRaises(FoundationError):
                        FoundationSnapshot.create(
                            output_root=root,
                            objects=poisoned,
                            generated_at="2026-08-11T00:00:00Z",
                        )
                    self.assertEqual(pointer_before, (root / "channels" / "latest.json").read_bytes())
                    self.assertEqual(snapshots_before, sorted((root / "snapshots").iterdir()))

    def test_foundation_persisted_nonfinite_json_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            snapshot = FoundationSnapshot.create(
                output_root=root,
                objects=foundation_objects(),
                generated_at="2026-08-11T00:00:00Z",
                set_current=False,
            )
            data_path = snapshot.root / "data.json"
            original = data_path.read_text(encoding="utf-8")
            self.assertIn('"value":0.5', original)
            data_path.write_text(original.replace('"value":0.5', '"value":Infinity', 1), encoding="utf-8")
            with self.assertRaises(FoundationError):
                FoundationSnapshot.load(snapshot.root)

    def test_publication_rejects_nonfinite_before_latest_mutation(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            publisher = LocalSnapshotPublisher(root)
            publisher.publish(publication_result(), generated_at="2026-08-11T00:00:00Z")
            pointer_before = (root / "channels" / "latest.json").read_bytes()
            poisoned = publication_result()
            poisoned["observations"][0]["metric"]["value"] = float("nan")
            with self.assertRaises(PublicationError):
                publisher.publish(poisoned, generated_at="2026-08-11T00:00:00Z")
            self.assertEqual(pointer_before, (root / "channels" / "latest.json").read_bytes())

    def test_foundation_finite_g4_identity_and_bytes_are_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            snapshot = FoundationSnapshot.create(
                output_root=root,
                objects=foundation_objects(),
                generated_at="2026-08-11T00:00:00Z",
                set_current=False,
            )
            snapshot.set_current(root, published_at="2026-08-11T00:00:00Z")
            self.assertEqual(
                "sha256:9b5e877d3a8c0695eeb34fee71b76136d87b113ebea67e7c2365293bba75ee35",
                snapshot.content_digest,
            )
            self.assertEqual(
                "sha256:650bf91386cb0b2bb19e14500e0e42ee743e767c1255f501795b84e81418b72b",
                snapshot.snapshot_digest,
            )
            self.assertEqual(
                "snapshot-v2-650bf91386cb0b2bb19e14500e0e42ee743e767c1255f501795b84e81418b72b",
                snapshot.snapshot_id,
            )
            self.assertEqual(
                "41101ac76f5035a7db2e221227226a8e487239a7d777ffd0c5d000467a5f2500",
                hashlib.sha256((snapshot.root / "manifest.json").read_bytes()).hexdigest(),
            )
            self.assertEqual(
                "252fe3570abe82a68e8636d2923c81d440e76ffae8baae301c6762b299349b40",
                hashlib.sha256((snapshot.root / "data.json").read_bytes()).hexdigest(),
            )
            self.assertEqual(
                "2fea98a562cccc93514d93239c2c932245330c7de26c4c735e4e74eb0471ca08",
                hashlib.sha256((root / "channels" / "latest.json").read_bytes()).hexdigest(),
            )
            loaded = FoundationSnapshot.load(snapshot.root)
            self.assertEqual(snapshot.snapshot_id, loaded.snapshot_id)

    def test_adapter_digest_g2_and_replay_g3_are_stable(self) -> None:
        first = openrouter_artifact()
        second = openrouter_artifact()
        self.assertEqual(first.content_digest(), second.content_digest())
        self.assertEqual(
            "sha256:57ecb3607f6a30710d7456968fedd5f418f34a8c8a11deeeaf0a67c29f1c12a9",
            first.content_digest(),
        )
        self.assertEqual(
            "sha256:e6fdd681c30e0b3ae0cac9becfb11f0d8715baeea3ea350bcb9d46077cfb3e5e",
            codex_artifact().content_digest(),
        )
