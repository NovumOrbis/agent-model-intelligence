from __future__ import annotations

import re
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

from scripts.upsert_exception_issues import upsert, validate_exceptions
from src.auto_onboard.exceptions import build_exceptions, fingerprint

PROJECT_ROOT = Path(__file__).resolve().parents[1]
PRODUCER = PROJECT_ROOT / ".github/workflows/public-reference-v3.yml"
ALERTS = PROJECT_ROOT / ".github/workflows/public-reference-v3-exceptions.yml"
CHECKOUT_SHA = "11d5960a326750d5838078e36cf38b85af677262"
SETUP_PYTHON_SHA = "a26af69be951a213d495a4c3e4e4022e16d87065"
UPLOAD_ARTIFACT_SHA = "ea165f8d65b6e75b540449e92b4886f43607fa02"
DOWNLOAD_ARTIFACT_SHA = "d3f86a106a0bac45b974a628896c90dbdf5c8093"
DIGEST = {"unresolved_aider_label_count": 3, "pending_discovery_count": 1,
          "withheld_dynamic_identity_count": 1, "deferred_historical_count": 71}


def load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


class ProducerWorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.text = PRODUCER.read_text(encoding="utf-8")
        self.workflow = load(PRODUCER)

    def test_trigger_is_manual_only_in_the_public_copy(self) -> None:
        # The development repository also scheduled this workflow daily. The
        # public copy keeps it as source and must not start it unattended.
        triggers = self.workflow[True]
        self.assertEqual({"workflow_dispatch"}, set(triggers))

    def test_least_privilege_read_only(self) -> None:
        self.assertEqual({"contents": "read", "actions": "read"}, self.workflow["permissions"])
        job = self.workflow["jobs"]["public-reference-v3"]
        self.assertEqual({"contents": "read", "actions": "read"}, job["permissions"])
        self.assertEqual("github.ref == 'refs/heads/main'", job["if"])
        self.assertNotRegex(self.text, r"write")
        for forbidden in ("git push", "git commit", "git tag", "secrets.", "gh release", "gh api -X"):
            self.assertNotIn(forbidden, self.text)

    def test_pinned_actions_and_no_credential_persistence(self) -> None:
        uses = re.findall(r"uses:\s*(\S+)", self.text)
        self.assertTrue(uses)
        self.assertTrue(all(re.search(r"@[0-9a-f]{40}$", value) for value in uses))
        for sha in (CHECKOUT_SHA, SETUP_PYTHON_SHA, UPLOAD_ARTIFACT_SHA):
            self.assertIn(sha, self.text)
        self.assertIn("persist-credentials: false", self.text)

    def test_uploads_exact_artifacts_with_retention(self) -> None:
        steps = self.workflow["jobs"]["public-reference-v3"]["steps"]
        uploads = [step for step in steps if "upload-artifact" in step.get("uses", "")]
        names = {step["with"]["name"]: step for step in uploads}
        self.assertEqual({"ami-v0-public-reference-v3", "ami-dynamic-state", "ami-onboarding-evidence", "ami-onboarding-exceptions"}, set(names))
        for step in uploads:
            self.assertEqual(90, step["with"]["retention-days"])
        self.assertEqual("always()", names["ami-onboarding-exceptions"]["if"])
        for name in ("ami-v0-public-reference-v3", "ami-dynamic-state", "ami-onboarding-evidence"):
            self.assertNotIn("if", names[name])
        self.assertIn("--mode production", self.text)
        self.assertNotIn("--previous-state", self.text)
        self.assertNotIn("--aider-fixture-dir", self.text)


class AlertWorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.text = ALERTS.read_text(encoding="utf-8")
        self.workflow = load(ALERTS)

    def test_isolated_trigger_and_permissions(self) -> None:
        trigger = self.workflow[True]
        self.assertEqual({"workflow_run"}, set(trigger))
        self.assertEqual(["AMI Public Reference V3 production"], trigger["workflow_run"]["workflows"])
        self.assertEqual({"contents": "read", "actions": "read", "issues": "write"}, self.workflow["permissions"])
        job = self.workflow["jobs"]["upsert-issues"]
        self.assertEqual({"contents": "read", "actions": "read", "issues": "write"}, job["permissions"])
        condition = job["if"]
        for fragment in ("head_branch == 'main'", "head_repository.full_name == github.repository", "'schedule'", "'workflow_dispatch'"):
            self.assertIn(fragment, condition)
        self.assertNotIn("contents: write", self.text)
        self.assertIn(DOWNLOAD_ARTIFACT_SHA, self.text)

    def test_untrusted_values_are_not_interpolated_into_shell(self) -> None:
        for step in self.workflow["jobs"]["upsert-issues"]["steps"]:
            if "run" in step:
                self.assertNotIn("${{", step["run"])


def exceptions_doc(items):
    return build_exceptions(run={"run_id": 5, "head_sha": "a" * 40, "event": "schedule"}, continuity="STATE_OK",
                            continuity_reason="CURRENT_PROFILE_STATE", engine_items=items, digest=DIGEST)


class FakeIssues:
    def __init__(self, issues=None):
        self.issues = issues or []
        self.created: list[tuple[str, str]] = []
        self.updates: list[tuple[int, dict]] = []
        self.comments: list[tuple[int, str]] = []

    def list_issues(self):
        return list(self.issues)

    def create_issue(self, title, body):
        number = 100 + len(self.created)
        self.created.append((title, body))
        issue = {"number": number, "title": title, "body": body, "state": "open", "user": {"login": "github-actions[bot]"}}
        self.issues.append(issue)
        return issue

    def update_issue(self, number, **fields):
        self.updates.append((number, fields))

    def comment(self, number, body):
        self.comments.append((number, body))


class IssueUpsertTests(unittest.TestCase):
    NOW = datetime(2026, 10, 10, tzinfo=timezone.utc)

    def test_dedup_by_fingerprint_and_rolling_digest(self) -> None:
        items = [{"code": "KEY_COLLISION", "source_id": "openai-python-sdk", "subject_kind": "RAW_CLEARED", "subject": "gpt-x"},
                 {"code": "PENDING_RIGHTS", "source_id": "openai-python-sdk", "subject_kind": "OPAQUE", "subject": "sha256:" + "a" * 64}]
        document = validate_exceptions(exceptions_doc(items))
        client = FakeIssues()
        upsert(client, document, run_id=5, run_succeeded=True, now=self.NOW)
        self.assertEqual(2, len(client.created))  # one alert + one digest
        upsert(client, document, run_id=6, run_succeeded=True, now=self.NOW)
        self.assertEqual(2, len(client.created))
        self.assertEqual([], [update for update in client.updates if "body" in update[1]])

    def test_opaque_subjects_are_digests_only(self) -> None:
        document = exceptions_doc([])
        document["items"].append({"fingerprint": fingerprint("PENDING_RIGHTS", "x", "vendor-future-secret-model"), "code": "PENDING_RIGHTS",
                                  "severity": "DIGEST", "source_id": "openai-python-sdk", "subject_kind": "OPAQUE",
                                  "subject": "vendor-future-secret-model"})
        with self.assertRaises(ValueError):
            validate_exceptions(document)
        with self.assertRaises(ValueError):
            exceptions_doc([{"code": "PENDING_RIGHTS", "source_id": "openai-python-sdk", "subject_kind": "OPAQUE", "subject": "gpt-secret"}])

    def test_reopen_window_cap_and_overflow(self) -> None:
        items = [{"code": "KEY_COLLISION", "source_id": "openai-python-sdk", "subject_kind": "RAW_CLEARED", "subject": f"gpt-{index}"} for index in range(13)]
        document = exceptions_doc(items)
        recent = fingerprint("KEY_COLLISION", "openai-python-sdk", "gpt-0").removeprefix("sha256:")
        old = fingerprint("KEY_COLLISION", "openai-python-sdk", "gpt-1").removeprefix("sha256:")
        client = FakeIssues([
            {"number": 1, "state": "closed", "closed_at": "2026-10-05T00:00:00Z", "body": f"<!-- ami-exception-fp:{recent} -->", "user": {"login": "github-actions[bot]"}},
            {"number": 2, "state": "closed", "closed_at": "2026-09-01T00:00:00Z", "body": f"<!-- ami-exception-fp:{old} -->", "user": {"login": "github-actions[bot]"}},
        ])
        stats = upsert(client, document, run_id=9, run_succeeded=True, now=self.NOW)
        self.assertEqual(1, stats["reopened"])
        self.assertEqual(1, stats["skipped"])
        self.assertEqual(9, stats["created"])
        self.assertEqual(2, stats["overflow"])
        self.assertTrue(any("overflow" in title for title, _ in client.created))

    def test_auto_close_only_bot_issues_after_successful_run(self) -> None:
        gone = fingerprint("SOURCE_SCHEMA_DRIFT", "openai-python-sdk", "PATH_MISSING").removeprefix("sha256:")
        human = fingerprint("SOURCE_SCHEMA_DRIFT", "anthropic-sdk-python", "PATH_MISSING").removeprefix("sha256:")
        base = [
            {"number": 3, "state": "open", "body": f"<!-- ami-exception-fp:{gone} -->", "user": {"login": "github-actions[bot]"}},
            {"number": 4, "state": "open", "body": f"<!-- ami-exception-fp:{human} -->", "user": {"login": "maintainer"}},
        ]
        document = exceptions_doc([])
        blocked = FakeIssues([dict(item) for item in base])
        upsert(blocked, document, run_id=10, run_succeeded=False, now=self.NOW)
        self.assertEqual([], [update for update in blocked.updates if update[1].get("state") == "closed"])
        succeeded = FakeIssues([dict(item) for item in base])
        upsert(succeeded, document, run_id=11, run_succeeded=True, now=self.NOW)
        self.assertEqual([(3, {"state": "closed"})], [update for update in succeeded.updates if update[1].get("state") == "closed"])


if __name__ == "__main__":
    unittest.main()
