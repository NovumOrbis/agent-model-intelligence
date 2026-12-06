"""Rights-safe onboarding exceptions and job-summary rendering.

Raw identifiers appear only when the identity fact is rights-cleared
(``RAW_CLEARED``). Unratified discoveries appear only as opaque digests.
Every item carries a deterministic fingerprint used for issue deduplication.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any, Iterable, Mapping

from src.contract_validation import LocalSchemaValidator

ALERT_CODES = frozenset({
    "KEY_COLLISION", "AMBIGUOUS_IDENTITY", "ALIAS_DISAGREEMENT", "BURST_LIMIT", "IDENTITY_EXCEPTION",
    "HUMAN_RECOVERY_REQUIRED", "SOURCE_SCHEMA_DRIFT", "RIGHTS_POLICY_INVALIDATED", "SOURCE_SUSPENDED",
    "AUTHORITATIVE_SOURCE_FAILURE", "STATE_RECOVERY_BLOCKED", "STATE_CONFLICT", "PRODUCER_FAILED",
})


SUBJECT_RULES = {
    "OPAQUE": re.compile(r"^sha256:[0-9a-f]{64}$"),
    "RAW_CLEARED": re.compile(r"^[a-z0-9][a-z0-9._-]{0,127}$"),
    "CODE": re.compile(r"^[A-Za-z0-9_:=,.-]{1,200}$"),
}


def fingerprint(code: str, source_id: str | None, subject: str | None) -> str:
    material = "\x00".join((code, source_id or "*", subject or "*")).encode("utf-8")
    return "sha256:" + hashlib.sha256(material).hexdigest()


def _item(code: str, source_id: str | None, subject_kind: str, subject: str | None) -> dict[str, Any]:
    return {
        "fingerprint": fingerprint(code, source_id, subject),
        "code": code,
        "severity": "ALERT" if code in ALERT_CODES else "DIGEST",
        "source_id": source_id,
        "subject_kind": subject_kind,
        "subject": subject,
    }


def build_exceptions(
    *,
    run: Mapping[str, Any],
    continuity: str,
    continuity_reason: str,
    engine_items: Iterable[Mapping[str, Any]] = (),
    aider_disagreements: Iterable[str] = (),
    aider_ambiguous: Iterable[str] = (),
    digest: Mapping[str, int],
) -> dict[str, Any]:
    items: dict[str, dict[str, Any]] = {}
    for raw in engine_items:
        subject_kind = raw["subject_kind"]
        subject = raw["subject"]
        if subject_kind == "NONE" and subject:
            subject_kind = "CODE"
        entry = _item(raw["code"], raw["source_id"], subject_kind, subject)
        items[entry["fingerprint"]] = entry
    for label in aider_disagreements:
        entry = _item("ALIAS_DISAGREEMENT", "aider-polyglot", "RAW_CLEARED", label)
        items[entry["fingerprint"]] = entry
    for label in aider_ambiguous:
        entry = _item("AMBIGUOUS_IDENTITY", "aider-polyglot", "RAW_CLEARED", label)
        items[entry["fingerprint"]] = entry
    if continuity in {"STATE_RECOVERY_BLOCKED", "STATE_CONFLICT", "STATE_RECOVERED", "PRODUCER_FAILED"}:
        entry = _item(continuity, None, "CODE" if continuity_reason else "NONE", continuity_reason[:200] or None)
        items[entry["fingerprint"]] = entry
    document = {
        "schema_version": "1.0.0",
        "exceptions_kind": "ami-onboarding-exceptions",
        "run": dict(run),
        "continuity": continuity,
        "continuity_reason": continuity_reason[:300],
        "items": sorted(items.values(), key=lambda item: (item["code"], item["source_id"] or "", item["fingerprint"]))[:500],
        "digest": dict(digest),
    }
    findings = LocalSchemaValidator().validate(document, "onboarding_exceptions.schema.json")
    if findings:
        raise ValueError("EXCEPTIONS_SCHEMA_INVALID")
    for item in document["items"]:
        rule = SUBJECT_RULES.get(item["subject_kind"])
        if item["subject_kind"] == "NONE" and item["subject"] is not None:
            raise ValueError("EXCEPTIONS_SUBJECT_INVALID")
        if rule is not None and not (isinstance(item["subject"], str) and rule.fullmatch(item["subject"])):
            raise ValueError("EXCEPTIONS_SUBJECT_INVALID")
    return document


def render_summary(document: Mapping[str, Any], *, public: Mapping[str, Any] | None) -> str:
    lines = [
        "## AMI Public Reference V3 production",
        "",
        f"- Continuity: `{document['continuity']}` ({document['continuity_reason'] or 'n/a'})",
    ]
    if public is not None:
        lines += [
            f"- Public models: {public['included_model_count']} (auto-onboarded: {public['dynamic_included_model_count']})",
            f"- Observations: {public['observation_count']}",
        ]
    digest = document["digest"]
    lines += [
        f"- Withheld dynamic identities: {digest['withheld_dynamic_identity_count']}",
        f"- Pending discoveries: {digest['pending_discovery_count']}",
        f"- Deferred historical identifiers: {digest['deferred_historical_count']}",
        f"- Unresolved Aider labels: {digest['unresolved_aider_label_count']}",
        "",
        "| Code | Source | Subject |",
        "|---|---|---|",
    ]
    for item in document["items"]:
        subject = item["subject"] or ""
        if item["subject_kind"] == "OPAQUE":
            subject = subject[:23] + "…"
        lines.append(f"| {item['code']} | {item['source_id'] or '-'} | {subject or '-'} |")
    return "\n".join(lines) + "\n"
