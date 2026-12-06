"""License evidence verdicts for approved authoritative sources.

The primary check is an exact Git blob SHA allowlist. The only bounded
equivalence is ``COPYRIGHT_LINE_ONLY``: remove exactly the pinned number of
copyright-notice lines naming the exact pinned holder, then require the
remaining bytes to match the pinned SHA-256. Any other change is UNAPPROVED.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any, Mapping

LICENSE_EXACT = "EXACT"
LICENSE_EQUIVALENT = "EQUIVALENT"
LICENSE_UNAPPROVED = "UNAPPROVED"
APPROVED_VERDICTS = frozenset({LICENSE_EXACT, LICENSE_EQUIVALENT})


def _copyright_pattern(holder: str) -> re.Pattern[str]:
    return re.compile(
        r"^\s*Copyright (?:19|20)[0-9]{2}(?:\s*-\s*(?:19|20)[0-9]{2})? " + re.escape(holder) + r"\s*$"
    )


def normalized_license_digest(data: bytes, holder: str) -> tuple[str, int]:
    """Return (sha256 of text without holder copyright lines, removed line count)."""

    text = data.decode("utf-8")
    pattern = _copyright_pattern(holder)
    kept: list[str] = []
    removed = 0
    for line in text.split("\n"):
        if pattern.fullmatch(line):
            removed += 1
            continue
        kept.append(line)
    normalized = "\n".join(kept).encode("utf-8")
    return "sha256:" + hashlib.sha256(normalized).hexdigest(), removed


def license_verdict(data: bytes, blob_sha: str, license_policy: Mapping[str, Any]) -> str:
    if blob_sha in set(license_policy.get("approved_license_blob_shas", [])):
        return LICENSE_EXACT
    equivalence = license_policy.get("equivalence")
    if not isinstance(equivalence, Mapping) or equivalence.get("mode") != "COPYRIGHT_LINE_ONLY":
        return LICENSE_UNAPPROVED
    try:
        digest, removed = normalized_license_digest(data, str(equivalence["copyright_holder"]))
    except (UnicodeError, KeyError):
        return LICENSE_UNAPPROVED
    if removed != equivalence.get("copyright_line_count"):
        return LICENSE_UNAPPROVED
    if digest != equivalence.get("normalized_text_sha256"):
        return LICENSE_UNAPPROVED
    return LICENSE_EQUIVALENT
