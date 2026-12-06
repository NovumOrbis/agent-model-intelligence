#!/usr/bin/env python3
"""Deduplicated GitHub issue alerts for AUTO-ONBOARD exceptions (isolated workflow).

Rules:
  * one issue per ALERT fingerprint (hidden marker); an open match is left alone;
  * a closed match is reopened only if it was closed more than 14 days ago;
  * at most 10 new or reopened issues per run; the rest go to one overflow issue;
  * bot-authored open alert issues absent from a *successful* producer run are closed;
  * DIGEST items are rendered into one rolling digest issue, edited only on change.

Input is the schema-validated ``onboarding-exceptions.json``. Subjects are
re-validated by kind: OPAQUE must be a digest, RAW_CLEARED must be an exact
identifier, CODE must be a bounded code. Nothing is passed through a shell.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping, Protocol

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from src.contract_validation import LocalSchemaValidator, strict_json_loads  # noqa: E402

LABEL = "ami-exception"
MARKER = "<!-- ami-exception-fp:{fingerprint} -->"
DIGEST_MARKER = "<!-- ami-exception-digest -->"
OVERFLOW_MARKER = "<!-- ami-exception-overflow -->"
MAX_NEW_PER_RUN = 10
REOPEN_AFTER = timedelta(days=14)
BOT_LOGINS = frozenset({"github-actions[bot]"})
SUBJECT_RULES = {
    "OPAQUE": re.compile(r"^sha256:[0-9a-f]{64}$"),
    "RAW_CLEARED": re.compile(r"^[a-z0-9][a-z0-9._-]{0,127}$"),
    "CODE": re.compile(r"^[A-Za-z0-9_:=,.-]{1,200}$"),
}


class IssuesClient(Protocol):
    def list_issues(self) -> list[dict[str, Any]]: ...
    def create_issue(self, title: str, body: str) -> dict[str, Any]: ...
    def update_issue(self, number: int, **fields: Any) -> None: ...
    def comment(self, number: int, body: str) -> None: ...


def validate_exceptions(document: Any) -> dict[str, Any]:
    if LocalSchemaValidator().validate(document, "onboarding_exceptions.schema.json"):
        raise ValueError("EXCEPTIONS_SCHEMA_INVALID")
    for item in document["items"]:
        rule = SUBJECT_RULES.get(item["subject_kind"])
        if item["subject_kind"] == "NONE":
            if item["subject"] is not None:
                raise ValueError("EXCEPTIONS_SUBJECT_INVALID")
        elif rule is None or not isinstance(item["subject"], str) or not rule.fullmatch(item["subject"]):
            raise ValueError("EXCEPTIONS_SUBJECT_INVALID")
    return document


def _marker(fingerprint: str) -> str:
    return MARKER.format(fingerprint=fingerprint.removeprefix("sha256:"))


def _title(item: Mapping[str, Any]) -> str:
    subject = item["subject"] or ""
    if item["subject_kind"] == "OPAQUE":
        subject = subject[:23]
    suffix = f" — {subject}" if subject else ""
    return f"AMI exception: {item['code']} ({item['source_id'] or 'global'}){suffix}"[:240]


def _body(item: Mapping[str, Any], run_id: int) -> str:
    return (
        f"{_marker(item['fingerprint'])}\n"
        f"**Code:** `{item['code']}`  \n**Source:** `{item['source_id'] or 'global'}`  \n"
        f"**Subject ({item['subject_kind']}):** `{item['subject'] or '-'}`  \n**First seen in run:** {run_id}\n\n"
        "Raised by the AMI Public Reference V3 producer. Unratified identifiers are never shown; "
        "opaque subjects are non-reversible digests used only for deduplication.\n"
    )


def _digest_body(document: Mapping[str, Any], run_id: int) -> str:
    lines = [DIGEST_MARKER, f"Rolling AUTO-ONBOARD digest (latest run {run_id}).", ""]
    for key, value in sorted(document["digest"].items()):
        lines.append(f"- {key}: {value}")
    lines += ["", "| Code | Source | Subject |", "|---|---|---|"]
    for item in document["items"]:
        if item["severity"] == "DIGEST":
            lines.append(f"| {item['code']} | {item['source_id'] or '-'} | {item['subject'] or '-'} |")
    return "\n".join(lines) + "\n"


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def upsert(client: IssuesClient, document: Mapping[str, Any], *, run_id: int, run_succeeded: bool, now: datetime) -> dict[str, int]:
    issues = [issue for issue in client.list_issues() if "pull_request" not in issue]
    by_marker: dict[str, dict[str, Any]] = {}
    for issue in issues:
        body = issue.get("body") or ""
        for match in re.finditer(r"<!-- ami-exception-fp:([0-9a-f]{64}) -->", body):
            current = by_marker.get(match.group(1))
            if current is None or issue.get("number", 0) > current.get("number", 0):
                by_marker[match.group(1)] = issue
    stats = {"created": 0, "reopened": 0, "skipped": 0, "closed": 0, "overflow": 0, "digest_updated": 0}
    alerts = [item for item in document["items"] if item["severity"] == "ALERT"]
    budget = MAX_NEW_PER_RUN
    overflow: list[Mapping[str, Any]] = []
    for item in alerts:
        existing = by_marker.get(item["fingerprint"].removeprefix("sha256:"))
        if existing is not None and existing.get("state") == "open":
            stats["skipped"] += 1
            continue
        if existing is not None:
            closed_at = _parse_time(existing.get("closed_at"))
            if closed_at is not None and now - closed_at < REOPEN_AFTER:
                stats["skipped"] += 1
                continue
        if budget == 0:
            overflow.append(item)
            continue
        budget -= 1
        if existing is not None:
            client.update_issue(existing["number"], state="open")
            client.comment(existing["number"], f"Condition recurred in producer run {run_id}.")
            stats["reopened"] += 1
        else:
            client.create_issue(_title(item), _body(item, run_id))
            stats["created"] += 1
    if overflow:
        overflow_issue = next((issue for issue in issues if OVERFLOW_MARKER in (issue.get("body") or "") and issue.get("state") == "open"), None)
        body = OVERFLOW_MARKER + "\n" + f"{len(overflow)} additional exception(s) in run {run_id} exceeded the per-run cap.\n"
        if overflow_issue is None:
            client.create_issue("AMI exception: overflow", body)
        else:
            client.update_issue(overflow_issue["number"], body=body)
        stats["overflow"] = len(overflow)
    if run_succeeded:
        current = {item["fingerprint"].removeprefix("sha256:") for item in alerts}
        for marker, issue in by_marker.items():
            author = (issue.get("user") or {}).get("login")
            if issue.get("state") == "open" and marker not in current and author in BOT_LOGINS:
                client.comment(issue["number"], f"Condition no longer present in successful producer run {run_id}.")
                client.update_issue(issue["number"], state="closed")
                stats["closed"] += 1
    digest_items = [item for item in document["items"] if item["severity"] == "DIGEST"]
    digest_issue = next((issue for issue in issues if DIGEST_MARKER in (issue.get("body") or "") and issue.get("state") == "open"), None)
    body = _digest_body(document, run_id)
    if digest_issue is None and (digest_items or any(document["digest"].values())):
        client.create_issue("AMI AUTO-ONBOARD digest", body)
        stats["digest_updated"] = 1
    elif digest_issue is not None and _strip_run(digest_issue.get("body") or "") != _strip_run(body):
        client.update_issue(digest_issue["number"], body=body)
        stats["digest_updated"] = 1
    return stats


def _strip_run(body: str) -> str:
    return re.sub(r"latest run \d+", "latest run N", body)


class GitHubIssuesClient:
    def __init__(self, repository: str, token: str):
        self._base = f"https://api.github.com/repos/{repository}"
        self._token = token

    def _request(self, method: str, path: str, payload: Any = None) -> Any:
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(self._base + path, data=data, method=method, headers={
            "Accept": "application/vnd.github+json", "Authorization": f"Bearer {self._token}",
            "User-Agent": "ami-auto-onboard-alerts", "X-GitHub-Api-Version": "2022-11-28",
            **({"Content-Type": "application/json"} if data is not None else {}),
        })
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                body = response.read()
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"ISSUES_HTTP_{exc.code}") from None
        return json.loads(body) if body else None

    def list_issues(self) -> list[dict[str, Any]]:
        issues: list[dict[str, Any]] = []
        for page in range(1, 11):
            query = urllib.parse.urlencode({"labels": LABEL, "state": "all", "per_page": 100, "page": page})
            batch = self._request("GET", f"/issues?{query}")
            issues.extend(batch)
            if len(batch) < 100:
                break
        return issues

    def create_issue(self, title: str, body: str) -> dict[str, Any]:
        return self._request("POST", "/issues", {"title": title, "body": body, "labels": [LABEL]})

    def update_issue(self, number: int, **fields: Any) -> None:
        self._request("PATCH", f"/issues/{int(number)}", fields)

    def comment(self, number: int, body: str) -> None:
        self._request("POST", f"/issues/{int(number)}/comments", {"body": body})


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--exceptions", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        document = validate_exceptions(strict_json_loads(args.exceptions.read_text(encoding="utf-8")))
        run_id = int(os.environ["AMI_PRODUCER_RUN_ID"])
        succeeded = os.environ.get("AMI_PRODUCER_CONCLUSION") == "success"
        client = GitHubIssuesClient(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"])
        stats = upsert(client, document, run_id=run_id, run_succeeded=succeeded, now=datetime.now(timezone.utc))
    except Exception as exc:  # noqa: BLE001 - report only a bounded code
        print(f"AMI_EXCEPTION_ALERTS_FAILED: {type(exc).__name__}: {str(exc)[:80] if isinstance(exc, (ValueError, RuntimeError)) else ''}", file=sys.stderr)
        return 2
    print("AMI_EXCEPTION_ALERTS: " + ",".join(f"{key}={value}" for key, value in sorted(stats.items())))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
