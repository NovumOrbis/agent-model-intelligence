from __future__ import annotations

import copy
import hashlib
import io
import json
import os
import tempfile
import unittest
from email.message import Message
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from src.ingest import SourceRunResult
from src.ingest.artificial_analysis import (
    API_KEY_ENV,
    MODELS_ENDPOINT,
    AccessForbiddenError,
    ArtificialAnalysisHTTPClient,
    AuthError,
    FetchError,
    load_fixture as load_aa_fixture,
    run_artificial_analysis,
    validate_page_envelope,
    validate_artificial_analysis_artifact,
)
from src.ingest.openrouter import IdentityBinding, IdentityIndex
from src.ingest.swe_bench import (
    RIGHTS_REVIEW_ENV,
    SweBenchHTTPClient,
    _git_blob_sha,
    load_fixture as load_swe_fixture,
    run_swe_bench,
    validate_leaderboards,
    validate_swe_bench_artifact,
)
from scripts.daily_source_refresh import (
    DailyRefreshError,
    EXPECTED_SOURCE_IDS,
    aggregate_source_results,
    merge_successful_artifacts,
    run_daily_refresh,
    _run_source,
)


PROJECT_ROOT = Path(__file__).resolve().parents[1]
AA_FIXTURE = PROJECT_ROOT / "fixtures" / "artificial-analysis"
SWE_FIXTURE = PROJECT_ROOT / "fixtures" / "swe-bench"
FETCHED_AT = "2026-08-28T00:00:00Z"
REGISTRY_ROOT = PROJECT_ROOT / "data/public-registry"
PROVENANCE_ROOT = PROJECT_ROOT / "data/public-registry/provenance"


class _Response:
    def __init__(self, body: bytes, content_type: str, url: str):
        self._body = body
        self._url = url
        headers = Message()
        headers["Content-Type"] = content_type
        self.headers = headers

    def read(self, size: int = -1) -> bytes:
        if size < 0:
            body, self._body = self._body, b""
            return body
        body, self._body = self._body[:size], self._body[size:]
        return body

    def geturl(self) -> str:
        return self._url


class ArtificialAnalysisTests(unittest.TestCase):
    def test_fixture_retains_source_native_fields_and_unknown_ids_as_pending(self) -> None:
        result = run_artificial_analysis(mode="fixture", fetched_at=FETCHED_AT)
        self.assertEqual("SUCCESS", result.status)
        self.assertEqual("INTERNAL_ONLY_WITH_ATTRIBUTION", result.rights_state)
        self.assertEqual("sha256:eb310efc512138a39c1842878cd8fd67f89422f822424d11bfdfa504b72b5187", result.source_digest)
        self.assertEqual(0, result.observation_count)
        self.assertEqual(4, result.pending_evidence_count)
        self.assertEqual([], validate_artificial_analysis_artifact(result.artifact))
        metadata = result.artifact.source_metadata["artificial-analysis-language"]
        self.assertEqual("Fixture Reasoning Model", metadata["source_rows"][0]["name"])
        self.assertEqual(
            {
                "id",
                "name",
                "slug",
                "release_date",
                "model_creator",
                "evaluations",
                "artificial_analysis_intelligence_index_cost",
                "pricing",
                "performance",
            },
            set(metadata["source_rows"][0]),
        )
        self.assertIn("pricing", metadata["source_rows"][0])
        self.assertIn("performance", metadata["source_rows"][0])
        self.assertTrue(all(item["as_of"] is None for item in result.artifact.pending_evidence))
        self.assertTrue(all("model_key" not in item for item in result.artifact.pending_evidence))

    def test_exact_stable_id_is_the_only_identity_join(self) -> None:
        index = IdentityIndex({
            ("artificial-analysis-language", "aa-fixture-model-001"): IdentityBinding(
                model_key="fixture-labs/reasoner-1",
                vendor="fixture-labs",
                family="reasoner",
                mapping_basis="exact_id",
                confidence="HIGH",
            )
        })
        result = run_artificial_analysis(mode="fixture", identity_index=index, fetched_at=FETCHED_AT)
        self.assertEqual("SUCCESS", result.status)
        self.assertEqual(["fixture-labs/reasoner-1"], [item["model_key"] for item in result.artifact.model_records])
        self.assertGreater(result.observation_count, 0)
        self.assertEqual([], validate_artificial_analysis_artifact(result.artifact))
        self.assertEqual([], result.artifact.model_records[0]["aliases"])

    def test_shape_drift_boolean_numeric_and_exponent_overflow_fail_closed(self) -> None:
        source = load_aa_fixture(AA_FIXTURE, fetched_at=FETCHED_AT)
        payload = copy.deepcopy(source.pages[0])
        payload["data"][0]["new_source_field"] = "drift"
        with self.assertRaisesRegex(Exception, "unsupported fields"):
            validate_page_envelope(payload)
        payload = copy.deepcopy(source.pages[0])
        payload["data"][0]["evaluations"]["artificial_analysis_intelligence_index"] = True
        with self.assertRaisesRegex(Exception, "finite number"):
            validate_page_envelope(payload)
        payload = copy.deepcopy(source.pages[0])
        payload["data"][0]["context_window_tokens"] = 128000
        with self.assertRaisesRegex(Exception, "unsupported fields"):
            validate_page_envelope(payload)
        with self.assertRaises(ValueError):
            from src.contract_validation import strict_json_loads

            strict_json_loads('{"value":1e999}')

    def test_live_without_secret_does_not_call_client_or_serialize_secret(self) -> None:
        class NeverClient:
            def fetch(self, **_: object) -> object:
                raise AssertionError("live client must not be called")

        secret = "aa-test-secret-never-output"
        with patch.dict(os.environ, {}, clear=True):
            result = run_artificial_analysis(mode="live", client=NeverClient(), fetched_at=FETCHED_AT)
        self.assertEqual("BLOCKED_SECRET", result.status)
        self.assertEqual("BLOCKED_SECRET_NOT_CONFIGURED", result.error_code)
        self.assertNotIn(secret, json.dumps(result.to_dict()))

    def test_http_client_uses_header_only_and_rejects_html(self) -> None:
        body = (AA_FIXTURE / "response.json").read_bytes()
        requests: list[object] = []

        def opener(request: object, **_: object) -> _Response:
            requests.append(request)
            return _Response(body, "application/json", MODELS_ENDPOINT + "?page=1")

        client = ArtificialAnalysisHTTPClient(
            api_key="aa-header-only-secret",
            opener=opener,
            max_retries=0,
            sleep=lambda _: None,
        )
        acquisition = client.fetch(fetched_at=FETCHED_AT)
        self.assertEqual(1, len(requests))
        request = requests[0]
        self.assertEqual("aa-header-only-secret", request.get_header("X-api-key"))
        self.assertNotIn("aa-header-only-secret", acquisition.endpoint)

        def html_opener(request: object, **_: object) -> _Response:
            return _Response(b"<html>not json</html>", "text/html", request.full_url)

        html_client = ArtificialAnalysisHTTPClient(api_key="secret", opener=html_opener, max_retries=0)
        with self.assertRaisesRegex(Exception, "content type"):
            html_client.fetch(fetched_at=FETCHED_AT)

    def test_http_failures_are_bounded_and_retry_after_is_respected(self) -> None:
        with self.assertRaises(ValueError):
            ArtificialAnalysisHTTPClient(api_key="secret", timeout=0)
        with self.assertRaises(ValueError):
            ArtificialAnalysisHTTPClient(api_key="secret", max_pages=33)

        body = (AA_FIXTURE / "response.json").read_bytes()
        attempts: list[int] = []
        delays: list[float] = []

        def rate_limited_then_ok(request: object, **_: object) -> _Response:
            attempts.append(1)
            if len(attempts) == 1:
                headers = Message()
                headers["Retry-After"] = "0"
                raise HTTPError(request.full_url, 429, "rate limited", headers, None)
            return _Response(body, "application/json", request.full_url)

        result = ArtificialAnalysisHTTPClient(
            api_key="secret",
            opener=rate_limited_then_ok,
            max_retries=1,
            sleep=delays.append,
        ).fetch(fetched_at=FETCHED_AT)
        self.assertEqual(2, len(attempts))
        self.assertEqual([0], delays)
        self.assertEqual(2, len(result.pages[0]["data"]))

        for status, expected_error in ((401, AuthError), (403, AccessForbiddenError)):
            def auth_failure(request: object, *, _status: int = status, **_: object) -> _Response:
                raise HTTPError(request.full_url, _status, "auth failure", Message(), None)

            with self.assertRaises(expected_error):
                ArtificialAnalysisHTTPClient(api_key="secret", opener=auth_failure, max_retries=0).fetch(fetched_at=FETCHED_AT)

        def invalid_retry_after(request: object, **_: object) -> _Response:
            headers = Message()
            headers["Retry-After"] = "999"
            raise HTTPError(request.full_url, 429, "rate limited", headers, None)

        with self.assertRaisesRegex(FetchError, "bounded retry delay"):
            ArtificialAnalysisHTTPClient(api_key="secret", opener=invalid_retry_after, max_retries=1).fetch(fetched_at=FETCHED_AT)

    def test_http_auth_statuses_reach_fail_closed_envelope_without_body_or_credential(self) -> None:
        secret = "aa-test-secret-never-output"
        response_body = b'{"error":"provider denied aa-test-secret-never-output"}'

        for status, error_code in ((401, "AA_AUTH_FAILED"), (403, "AA_ACCESS_FORBIDDEN")):
            requests: list[object] = []

            def auth_failure(request: object, *, _status: int = status, **_: object) -> _Response:
                requests.append(request)
                raise HTTPError(
                    request.full_url,
                    _status,
                    "provider auth failure",
                    Message(),
                    io.BytesIO(response_body),
                )

            client = ArtificialAnalysisHTTPClient(
                api_key=secret,
                opener=auth_failure,
                max_retries=2,
                sleep=lambda _: None,
            )
            with patch.dict(os.environ, {API_KEY_ENV: secret}, clear=True):
                result = run_artificial_analysis(mode="live", client=client, fetched_at=FETCHED_AT)

            self.assertEqual("FAILED_SOURCE", result.status)
            self.assertEqual(error_code, result.error_code)
            self.assertFalse(result.successful)
            serialized = json.dumps(result.to_dict())
            self.assertNotIn(secret, serialized)
            self.assertNotIn(response_body.decode("utf-8"), serialized)
            self.assertEqual(1, len(requests))


class SweBenchTests(unittest.TestCase):
    def test_fixture_pins_current_branch_commit_blob_and_license(self) -> None:
        result = run_swe_bench(mode="fixture", fetched_at=FETCHED_AT)
        self.assertEqual("SUCCESS", result.status)
        self.assertEqual("FIXTURE_ONLY_CC_BY_NC_4_0", result.rights_state)
        self.assertEqual(6, result.pending_evidence_count)
        self.assertEqual(0, result.observation_count)
        self.assertEqual([], validate_swe_bench_artifact(result.artifact))
        metadata = result.artifact.source_metadata["swe-bench-leaderboard"]
        self.assertEqual("master", metadata["default_branch"])
        self.assertEqual("f42505b21a0eb31a9cc1204caafcbe0da6c1a259", metadata["upstream_commit"])
        self.assertEqual("24f5c9370d10a9de8ad70d3adcf1f6fc83d303a8", metadata["upstream_blob_sha"])
        self.assertEqual("sha256:d86c10d98118684b9a857de82271912a3c7155ae1266dc50b2650b68d066f730", result.source_digest)
        self.assertEqual("Attribution-NonCommercial 4.0 International", metadata["upstream_license"])
        self.assertEqual({"bash-only", "Multilingual", "Test", "Verified", "Lite", "Multimodal"}, set(metadata["leaderboard_splits"]))
        self.assertTrue(any(len(row["tags"]) > 2 for row in metadata["source_rows"]))
        self.assertTrue(all("model_key" not in item for item in result.artifact.pending_evidence))

    def test_system_rows_never_collapse_to_model_observations(self) -> None:
        result = run_swe_bench(mode="fixture", fetched_at=FETCHED_AT)
        pending = next(item for item in result.artifact.pending_evidence if item["source_id"].startswith("Verified:"))
        self.assertEqual("swe-bench.verified", pending["benchmark"]["id"])
        self.assertEqual("medium", pending["invocation_profile"]["reasoning_config"])
        self.assertEqual([], result.artifact.model_records)
        self.assertEqual([], result.artifact.observations)
        self.assertTrue(any("System: Attempts - 2+" in row["tags"] for row in result.artifact.source_metadata["swe-bench-leaderboard"]["source_rows"]))

    def test_shape_drift_duplicate_conflict_and_unknown_verification_status_fail_closed(self) -> None:
        source = load_swe_fixture(SWE_FIXTURE, fetched_at=FETCHED_AT)
        payload = copy.deepcopy(source.payload)
        payload["leaderboards"][0]["results"][0]["unexpected"] = 1
        with self.assertRaisesRegex(Exception, "unsupported fields"):
            validate_leaderboards(payload)
        payload = copy.deepcopy(source.payload)
        duplicate = copy.deepcopy(payload["leaderboards"][0]["results"][0])
        duplicate["resolved"] = 99
        payload["leaderboards"][0]["results"].append(duplicate)
        with self.assertRaisesRegex(Exception, "duplicate/conflicting"):
            validate_leaderboards(payload)
        payload = copy.deepcopy(source.payload)
        payload["leaderboards"][4]["results"][0]["checked"] = "not-reviewed"
        with self.assertRaisesRegex(Exception, "verification status"):
            validate_leaderboards(payload)
        payload = copy.deepcopy(source.payload)
        payload["leaderboards"][0]["results"][0]["resolved"] = True
        with self.assertRaisesRegex(Exception, "finite number"):
            validate_leaderboards(payload)

        class MalformedClient:
            def get_json(self, url: str, **_: object) -> dict[str, object]:
                return {"default_branch": "master"} if url.endswith("swe-bench.github.io") else {"sha": "a" * 40}

            def acquire(self, **_: object) -> object:
                raise ValueError("malformed payload")

        with patch.dict(os.environ, {RIGHTS_REVIEW_ENV: "PASS"}, clear=True):
            # An acquisition exception is never converted into a successful empty result.
            result = run_swe_bench(mode="live", client=MalformedClient(), fetched_at=FETCHED_AT)
        self.assertEqual("FAILED_SOURCE", result.status)

    def test_live_rights_gate_precedes_client(self) -> None:
        class NeverClient:
            def acquire(self, **_: object) -> object:
                raise AssertionError("rights-blocked source must not call GitHub")

        with patch.dict(os.environ, {}, clear=True):
            result = run_swe_bench(mode="live", client=NeverClient(), fetched_at=FETCHED_AT)
        self.assertEqual("BLOCKED_RIGHTS", result.status)
        self.assertEqual("BLOCKED_RIGHTS_NOT_RATIFIED", result.error_code)
        self.assertEqual(0, result.pending_evidence_count)

    def test_live_client_resolves_branch_commit_then_exact_blob(self) -> None:
        raw = (SWE_FIXTURE / "leaderboards.json").read_bytes()
        fixture_blob = _git_blob_sha(raw)
        calls: list[str] = []
        commit = "a" * 40

        def opener(request: object, **_: object) -> _Response:
            url = request.full_url
            calls.append(url)
            if url.endswith("/repos/SWE-bench/swe-bench.github.io"):
                body = b'{"default_branch":"master"}'
                return _Response(body, "application/json", url)
            if "/commits/master" in url:
                body = json.dumps({"sha": commit}).encode()
                return _Response(body, "application/json", url)
            if "/contents/data/leaderboards.json" in url:
                body = json.dumps({"type": "file", "path": "data/leaderboards.json", "sha": fixture_blob}).encode()
                return _Response(body, "application/json", url)
            return _Response(raw, "text/plain", url)

        acquisition = SweBenchHTTPClient(opener=opener).acquire(fetched_at=FETCHED_AT)
        self.assertEqual("master", acquisition.branch)
        self.assertEqual(commit, acquisition.commit)
        self.assertEqual(fixture_blob, acquisition.upstream_blob_sha)
        self.assertEqual(4, len(calls))
        self.assertIn("commits/master", calls[1])
        self.assertIn(commit, calls[2])
        self.assertIn(commit, calls[3])


class DailyRefreshTests(unittest.TestCase):
    def test_fixture_candidate_is_local_and_second_identical_run_is_no_change(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            first = run_daily_refresh(
                mode="fixture",
                output_dir=root / "output",
                staging_root=root / "staging",
                fetched_at=FETCHED_AT,
                generated_at=FETCHED_AT,
                model_registry_root=REGISTRY_ROOT,
                canonical_provenance_root=PROVENANCE_ROOT,
            )
            second = run_daily_refresh(
                mode="fixture",
                output_dir=root / "output-second",
                staging_root=root / "staging",
                fetched_at="2026-08-28T01:00:00Z",
                generated_at="2026-08-28T01:00:00Z",
                model_registry_root=REGISTRY_ROOT,
                canonical_provenance_root=PROVENANCE_ROOT,
            )
            self.assertEqual("SUCCESS", first["status"])
            self.assertTrue(first["candidate_ready"])
            self.assertEqual("PROMOTED", first["publication"]["status"])
            self.assertEqual("NO_CHANGE", second["status"])
            self.assertEqual("NO_CHANGE", second["publication"]["status"])
            self.assertTrue((root / "output" / "CANDIDATE.json").exists())
            self.assertFalse((root / "output" / "models-reference.json").exists())
            self.assertTrue((root / "staging" / "channels" / "latest.json").exists())

    def _daily(self, root: Path, name: str, fetched_at: str) -> dict:
        return run_daily_refresh(
            mode="fixture",
            output_dir=root / name,
            staging_root=root / "staging",
            fetched_at=fetched_at,
            generated_at=fetched_at,
            model_registry_root=REGISTRY_ROOT,
            canonical_provenance_root=PROVENANCE_ROOT,
        )

    def test_no_change_fails_when_the_latest_snapshot_is_damaged(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            first = self._daily(root, "output", FETCHED_AT)
            data_path = Path(first["publication"]["snapshot_dir"]) / "data.json"
            data_path.chmod(0o644)
            data_path.write_text("{}\n", encoding="utf-8")
            with self.assertRaisesRegex(DailyRefreshError, "not loadable"):
                self._daily(root, "output-second", "2026-08-28T01:00:00Z")

    def test_no_change_fails_when_the_latest_pointer_digest_does_not_match(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self._daily(root, "output", FETCHED_AT)
            pointer_path = root / "staging" / "channels" / "latest.json"
            pointer = json.loads(pointer_path.read_text(encoding="utf-8"))
            pointer["content_digest"] = "sha256:" + "0" * 64
            pointer_path.write_text(json.dumps(pointer), encoding="utf-8")
            with self.assertRaisesRegex(DailyRefreshError, "not loadable"):
                self._daily(root, "output-second", "2026-08-28T01:00:00Z")

    def test_no_change_on_an_intact_snapshot_creates_no_new_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            first = self._daily(root, "output", FETCHED_AT)
            before = sorted(path.name for path in (root / "staging" / "snapshots").iterdir())
            second = self._daily(root, "output-second", "2026-08-28T01:00:00Z")
            after = sorted(path.name for path in (root / "staging" / "snapshots").iterdir())
            self.assertEqual("NO_CHANGE", second["status"])
            self.assertEqual(first["publication"]["snapshot_id"], second["publication"]["snapshot_id"])
            self.assertEqual(before, after)

    def test_blocked_source_suppresses_candidate_and_preserves_prior_state(self) -> None:
        results = [
            _run_source(source_id, mode="fixture", fetched_at=FETCHED_AT)
            for source_id in EXPECTED_SOURCE_IDS
        ]
        blocked = SourceRunResult(
            source_id="artificial-analysis-language",
            adapter_version="off02-artificial-analysis-adapter-1.0.0",
            status="BLOCKED_SECRET",
            source_contract_version="off02-artificial-analysis-contract-1.0.0",
            fetched_at=FETCHED_AT,
            error_code="BLOCKED_SECRET_NOT_CONFIGURED",
        )
        aggregate = aggregate_source_results([results[0], blocked, results[2]])
        self.assertEqual("BLOCKED", aggregate["status"])
        self.assertFalse(aggregate["candidate_ready"])
        self.assertTrue(aggregate["preserve_prior_state"])
        self.assertIsNone(aggregate["candidate"])

    def test_daily_rejects_failed_or_prohibited_source_output(self) -> None:
        results = [
            _run_source(source_id, mode="fixture", fetched_at=FETCHED_AT)
            for source_id in EXPECTED_SOURCE_IDS
        ]
        failed = SourceRunResult(
            source_id="aider-polyglot",
            adapter_version="off01-aider-polyglot-adapter-1.0.0",
            status="FAILED_SOURCE",
            source_contract_version="off01-aider-polyglot-contract-1.0.0",
            fetched_at=FETCHED_AT,
            error_code="AIDER_FETCH_FAILED",
        )
        aggregate = aggregate_source_results([failed, results[1], results[2]])
        self.assertEqual("FAILED", aggregate["status"])
        self.assertFalse(aggregate["candidate_ready"])
        self.assertTrue(aggregate["preserve_prior_state"])

        results[1].artifact.pending_evidence[0]["model_score"] = 1
        with self.assertRaises(DailyRefreshError):
            merge_successful_artifacts(results)

        candidate = merge_successful_artifacts([_run_source(source_id, mode="fixture", fetched_at=FETCHED_AT) for source_id in EXPECTED_SOURCE_IDS])
        encoded = json.dumps(candidate.semantic_value())
        for prohibited in ("BenchmarkSemantics", "MappingRules", "CapabilityEvidence", "routing", "task_fit", "recommendation"):
            self.assertNotIn(prohibited, encoded)

if __name__ == "__main__":
    unittest.main()
