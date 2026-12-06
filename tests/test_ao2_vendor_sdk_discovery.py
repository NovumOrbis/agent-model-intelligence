from __future__ import annotations

import io
import json
import subprocess
import tempfile
import unittest
import urllib.error
from pathlib import Path

from src.auto_onboard.discovery import (
    ROLE_BASELINE,
    ROLE_NEW,
    ROLE_REOBSERVE,
    STATUS_FAILED,
    STATUS_OK,
    STATUS_SUSPENDED,
    discover_source,
)
from src.auto_onboard.license_evidence import (
    LICENSE_EQUIVALENT,
    LICENSE_EXACT,
    LICENSE_UNAPPROVED,
    license_verdict,
)
from src.auto_onboard.sdk_parser import (
    CONTRACT_LITERAL,
    CONTRACT_UNION_LITERAL_STR,
    SdkParseError,
    parse_model_ids,
)
from src.auto_onboard.upstream import GitHubUpstreamClient, UpstreamError, git_blob_sha
from tests.ao_fixtures import (
    ANTHROPIC_PATH,
    OPENAI_PATH,
    license_text,
    literal_module,
    two_vendor_world,
    union_module,
)


def parse(text: str, contract: str = CONTRACT_LITERAL, symbol: str = "ChatModel", **kwargs) -> tuple[str, ...]:
    options = {"max_bytes": 65536, "max_ids": 500, **kwargs}
    return parse_model_ids(text.encode("utf-8"), contract=contract, symbol=symbol, **options)


class ParserContractTests(unittest.TestCase):
    def test_literal_and_union_shapes_are_parsed_exactly(self) -> None:
        self.assertEqual(("gpt-a", "gpt-b"), parse(literal_module("ChatModel", ["gpt-a", "gpt-b"])))
        self.assertEqual(
            ("claude-a", "claude-b"),
            parse(union_module("Model", ["claude-a", "claude-b"]), CONTRACT_UNION_LITERAL_STR, "Model"),
        )

    def test_wrong_contract_for_shape_is_drift(self) -> None:
        with self.assertRaises(SdkParseError) as caught:
            parse(union_module("ChatModel", ["gpt-a"]))
        self.assertEqual("SHAPE_LITERAL_EXPECTED", caught.exception.code)

    def test_non_literal_python_is_never_executed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            marker = Path(temporary) / "executed"
            hostile = (
                "import os\n"
                f"os.system('touch {marker.as_posix()}')\n"
                "from typing_extensions import Literal, TypeAlias\n"
                'ChatModel: TypeAlias = Literal["gpt-a"]\n'
            )
            with self.assertRaises(SdkParseError) as caught:
                parse(hostile)
            self.assertEqual("SHAPE_STATEMENT_NOT_ALLOWED", caught.exception.code)
            self.assertFalse(marker.exists())

    def test_expression_and_name_elements_are_rejected(self) -> None:
        for text, code in (
            ('from typing_extensions import Literal, TypeAlias\nChatModel: TypeAlias = Literal[__import__("os")]\n', "SHAPE_NON_STRING_LITERAL"),
            ('from typing_extensions import Literal, TypeAlias\nX = "gpt-a"\nChatModel: TypeAlias = Literal[X]\n', "SHAPE_STATEMENT_NOT_ALLOWED"),
            ('from os import system\nChatModel: TypeAlias = Literal["a"]\n', "SHAPE_IMPORT_NOT_ALLOWED"),
            ('from typing_extensions import Literal, TypeAlias\nChatModel: TypeAlias = Literal["a", "a"]\n', "SHAPE_DUPLICATE_ID"),
            ('from typing_extensions import Literal, TypeAlias\nOther: TypeAlias = Literal["a"]\n', "SHAPE_STATEMENT_NOT_ALLOWED"),
            ("def broken(:\n", "SHAPE_SYNTAX"),
        ):
            with self.subTest(code=code):
                with self.assertRaises(SdkParseError) as caught:
                    parse(text)
                self.assertEqual(code, caught.exception.code)

    def test_error_codes_never_echo_upstream_text(self) -> None:
        secret = "vendor/future-secret-model"
        with self.assertRaises(SdkParseError) as caught:
            parse(f'ChatModel = "{secret}" +\n')
        self.assertNotIn(secret, str(caught.exception))

    def test_bounds(self) -> None:
        with self.assertRaises(SdkParseError) as caught:
            parse(literal_module("ChatModel", ["gpt-a"]), max_bytes=10)
        self.assertEqual("SHAPE_OVERSIZE", caught.exception.code)
        with self.assertRaises(SdkParseError) as caught:
            parse(literal_module("ChatModel", ["a", "b", "c"]), max_ids=2)
        self.assertEqual("SHAPE_TOO_MANY_IDS", caught.exception.code)


class LicenseEvidenceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.original = license_text(2023, "Anthropic, PBC.").encode()
        from src.auto_onboard.license_evidence import normalized_license_digest

        normalized, removed = normalized_license_digest(self.original, "Anthropic, PBC.")
        self.policy = {
            "approved_license_blob_shas": [git_blob_sha(self.original)],
            "equivalence": {"mode": "COPYRIGHT_LINE_ONLY", "copyright_holder": "Anthropic, PBC.",
                            "copyright_line_count": removed, "normalized_text_sha256": normalized},
        }

    def verdict(self, data: bytes) -> str:
        return license_verdict(data, git_blob_sha(data), self.policy)

    def test_exact_blob_is_primary(self) -> None:
        self.assertEqual(LICENSE_EXACT, self.verdict(self.original))

    def test_copyright_year_only_change_is_equivalent(self) -> None:
        self.assertEqual(LICENSE_EQUIVALENT, self.verdict(license_text(2027, "Anthropic, PBC.").encode()))

    def test_substantive_changes_stop_auto_rights(self) -> None:
        for changed in (
            license_text(2027, "Someone Else"),
            license_text(2023, "Anthropic, PBC.", grant="All rights reserved.\n"),
            license_text(2023, "Anthropic, PBC.") + "Copyright 2024 Anthropic, PBC.\n",
            "",
        ):
            with self.subTest(changed=changed[:30]):
                self.assertEqual(LICENSE_UNAPPROVED, self.verdict(changed.encode()))


class GitObjectTests(unittest.TestCase):
    def test_blob_sha_matches_git(self) -> None:
        data = literal_module("ChatModel", ["gpt-a"]).encode()
        expected = subprocess.run(["git", "hash-object", "--stdin"], input=data, capture_output=True, check=True).stdout.decode().strip()
        self.assertEqual(expected, git_blob_sha(data))


class DiscoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.world = two_vendor_world()
        self.repo = self.world["openai"]
        self.policy = self.world["openai_policy"]

    def discover(self, **kwargs):
        client = kwargs.pop("client", None) or self.repo.client()
        return discover_source(self.policy, client, **kwargs)

    def test_genesis_replays_from_pinned_baseline(self) -> None:
        self.repo.commit({OPENAI_PATH: literal_module("ChatModel", ["gpt-old", "gpt-seed", "gpt-catch", "gpt-new"])})
        result = self.discover(boundary_path_commit=None)
        self.assertEqual(STATUS_OK, result.status)
        self.assertEqual([ROLE_BASELINE, ROLE_NEW], [unit.role for unit in result.units])
        self.assertEqual(("gpt-old", "gpt-seed", "gpt-catch"), result.units[0].ids)
        self.assertIn("gpt-new", result.units[1].ids)
        self.assertTrue(all(unit.rights_cleared for unit in result.units))
        self.assertEqual(self.repo.head, result.last_path_commit)

    def test_normal_run_reobserves_cursor_and_sees_removal_and_readd(self) -> None:
        cursor = self.policy["baseline"]["last_path_commit"]
        self.repo.commit({OPENAI_PATH: literal_module("ChatModel", ["gpt-seed"])})
        self.repo.commit({OPENAI_PATH: literal_module("ChatModel", ["gpt-seed", "gpt-old", "gpt-renamed"])})
        result = self.discover(boundary_path_commit=cursor)
        self.assertEqual([ROLE_REOBSERVE, ROLE_NEW, ROLE_NEW], [unit.role for unit in result.units])
        self.assertEqual(("gpt-seed",), result.units[1].ids)
        self.assertEqual(("gpt-seed", "gpt-old", "gpt-renamed"), result.units[2].ids)

    def test_path_move_and_schema_drift_are_unit_level(self) -> None:
        cursor = self.policy["baseline"]["last_path_commit"]
        self.repo.commit({OPENAI_PATH: "ChatModel = 1\n"})
        self.repo.commit({OPENAI_PATH: None, "src/elsewhere.py": literal_module("ChatModel", ["gpt-x"])})
        result = self.discover(boundary_path_commit=cursor)
        self.assertEqual(STATUS_OK, result.status)
        self.assertEqual("SHAPE_STATEMENT_NOT_ALLOWED", result.units[1].drift_code)
        self.assertEqual("PATH_MISSING", result.units[2].drift_code)
        self.assertFalse(result.units[1].rights_cleared)

    def test_license_change_marks_units_uncleared(self) -> None:
        cursor = self.policy["baseline"]["last_path_commit"]
        self.repo.commit({"LICENSE": "Proprietary. All rights reserved.\n", OPENAI_PATH: literal_module("ChatModel", ["gpt-seed", "gpt-next"])})
        result = self.discover(boundary_path_commit=cursor)
        self.assertEqual(LICENSE_UNAPPROVED, result.units[-1].license_verdict)
        self.assertFalse(result.units[-1].rights_cleared)

    def test_copyright_year_bump_remains_cleared(self) -> None:
        cursor = self.policy["baseline"]["last_path_commit"]
        self.repo.commit({"LICENSE": license_text(2031, "OpenAI"), OPENAI_PATH: literal_module("ChatModel", ["gpt-seed", "gpt-next"])})
        result = self.discover(boundary_path_commit=cursor)
        self.assertEqual(LICENSE_EQUIVALENT, result.units[-1].license_verdict)
        self.assertTrue(result.units[-1].rights_cleared)

    def test_hash_mismatch_fails_closed(self) -> None:
        commit = self.repo.commit({OPENAI_PATH: literal_module("ChatModel", ["gpt-seed", "gpt-z"])})
        client = self.repo.client(tamper=[f"{commit}:{OPENAI_PATH}"])
        with self.assertRaises(UpstreamError) as caught:
            self.discover(boundary_path_commit=self.policy["baseline"]["last_path_commit"], client=client)
        self.assertEqual("UPSTREAM_HASH_MISMATCH", caught.exception.code)

    def test_repository_identity_or_spdx_change_suspends_source(self) -> None:
        for override, code in (
            ({"node_id": "R_other"}, "REPOSITORY_IDENTITY_CHANGED"),
            ({"owner": "someone-else"}, "REPOSITORY_IDENTITY_CHANGED"),
            ({"license_spdx": "GPL-3.0"}, "REPOSITORY_SPDX_CHANGED"),
            ({"archived": True}, "REPOSITORY_ARCHIVED"),
        ):
            with self.subTest(code=code):
                spec = self.repo.spec(repository=override)
                from src.auto_onboard.upstream import FixtureUpstreamClient

                result = discover_source(self.policy, FixtureUpstreamClient(spec), boundary_path_commit=None)
                self.assertEqual(STATUS_SUSPENDED, result.status)
                self.assertEqual(code, result.status_code)
                self.assertEqual((), result.units)

    def test_history_rewrite_is_detected(self) -> None:
        cursor = self.repo.commit({OPENAI_PATH: literal_module("ChatModel", ["gpt-seed", "gpt-a"])})
        rewritten = self.repo.commit(
            {OPENAI_PATH: literal_module("ChatModel", ["gpt-seed"])},
            parent=self.policy["baseline"]["repository_commit"],
        )
        result = self.discover(boundary_path_commit=cursor, client=self.repo.client(head=rewritten))
        self.assertEqual(STATUS_FAILED, result.status)
        self.assertEqual("UPSTREAM_HISTORY_REWRITE", result.status_code)

    def test_baseline_unreachable_or_mismatched_fails(self) -> None:
        orphan = self.repo.commit({OPENAI_PATH: literal_module("ChatModel", ["gpt-seed"])}, parent=None)
        result = self.discover(boundary_path_commit=None, client=self.repo.client(head=orphan))
        self.assertEqual("BASELINE_NOT_ANCESTOR", result.status_code)
        tampered = dict(self.policy, baseline=dict(self.policy["baseline"], approved_path_blob_sha="0" * 40))
        result = discover_source(tampered, self.world["openai"].client(head=self.policy["baseline"]["repository_commit"]), boundary_path_commit=None)
        self.assertEqual("BASELINE_OBJECT_MISMATCH", result.status_code)

    def test_until_truncates_replay_to_witness_cursor(self) -> None:
        first = self.repo.commit({OPENAI_PATH: literal_module("ChatModel", ["gpt-seed", "gpt-1"])})
        self.repo.commit({OPENAI_PATH: literal_module("ChatModel", ["gpt-seed", "gpt-1", "gpt-2"])})
        result = self.discover(boundary_path_commit=None, until_path_commit=first)
        self.assertEqual(first, result.last_path_commit)
        self.assertNotIn("gpt-2", {value for unit in result.units for value in unit.ids})
        missing = self.discover(boundary_path_commit=None, until_path_commit="f" * 40)
        self.assertEqual("WITNESS_CURSOR_UNREACHABLE", missing.status_code)

    def test_suspended_policy_status_skips_network(self) -> None:
        client = self.repo.client()
        result = discover_source(dict(self.policy, status="SUSPENDED"), client, boundary_path_commit=None)
        self.assertEqual("SOURCE_POLICY_SUSPENDED", result.status_code)
        self.assertEqual([], client.calls)

    def test_union_contract_source(self) -> None:
        result = discover_source(self.world["anthropic_policy"], self.world["anthropic"].client(), boundary_path_commit=None)
        self.assertEqual(("claude-old", "claude-seed", "claude-catch"), result.units[0].ids)
        self.assertEqual(ANTHROPIC_PATH, self.world["anthropic_policy"]["approved_path"]["path"])


class _Response(io.BytesIO):
    def __init__(self, body: bytes, status: int = 200):
        super().__init__(body)
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class GitHubClientTests(unittest.TestCase):
    def test_contents_hash_is_recomputed_and_404_is_absent(self) -> None:
        import base64

        data = b"hello\n"
        good = json.dumps({"type": "file", "encoding": "base64", "sha": git_blob_sha(data), "content": base64.b64encode(data).decode()}).encode()
        bad = json.dumps({"type": "file", "encoding": "base64", "sha": "0" * 40, "content": base64.b64encode(data).decode()}).encode()
        responses = [good, bad]

        def opener(request, timeout):
            body = responses.pop(0)
            return _Response(body)

        client = GitHubUpstreamClient("secret-token", opener=opener, retries=1)
        self.assertEqual(data, client.file_at("o", "r", "a" * 40, "p").data)
        with self.assertRaises(UpstreamError) as caught:
            client.file_at("o", "r", "a" * 40, "p")
        self.assertEqual("UPSTREAM_HASH_MISMATCH", caught.exception.code)

        def missing(request, timeout):
            raise urllib.error.HTTPError(request.full_url, 404, "nf", {}, None)

        self.assertIsNone(GitHubUpstreamClient(opener=missing, retries=1).file_at("o", "r", "a" * 40, "p"))

    def test_errors_do_not_echo_token_or_body(self) -> None:
        def failing(request, timeout):
            raise urllib.error.HTTPError(request.full_url, 403, "secret-token body", {}, None)

        with self.assertRaises(UpstreamError) as caught:
            GitHubUpstreamClient("secret-token", opener=failing, retries=1).branch_head("o", "r", "main")
        self.assertEqual("UPSTREAM_HTTP_403", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
