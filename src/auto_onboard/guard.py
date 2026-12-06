"""Durable-output confidentiality guard.

Invariant (executable)::

    RAW_DYNAMIC_ID_DURABLE_PERSISTENCE_ALLOWED  ⇔  PUBLIC_RIGHTS_FOR_IDENTITY_FACT = VALID

Every durable or external output (dynamic state, onboarding evidence, onboarding
exceptions, Public Reference, job summaries, annotations, issue payloads and
controlled log lines) is serialized through one guard that knows the in-memory
set of unratified raw identifiers. Any occurrence fails the run before anything
is written. Violation messages never contain the offending token.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any, Iterable, TextIO

from src.contract_validation import strict_json_dumps

OPAQUE_IDENTITY_DOMAIN = b"ami-opaque-identity-v1"
OPAQUE_EVIDENCE_DOMAIN = b"ami-opaque-evidence-v1"


class ConfidentialityViolation(Exception):
    code = "CONFIDENTIALITY_VIOLATION"

    def __init__(self) -> None:
        super().__init__(self.code)


def opaque_identity_digest(source_policy_id: str, raw_id: str) -> str:
    """Deterministic, secret-free, non-reversible identifier for dedup/count only.

    Model identifiers are low-entropy; anyone can confirm a *guessed* identifier.
    The guarantee is that AMI never redistributes the unratified exact fact.
    """

    material = OPAQUE_IDENTITY_DOMAIN + b"\x00" + source_policy_id.encode("utf-8") + b"\x00" + raw_id.encode("utf-8")
    return "sha256:" + hashlib.sha256(material).hexdigest()


def opaque_evidence_digest(source_policy_id: str, commit: str, path_blob_sha: str, license_blob_sha: str) -> str:
    material = b"\x00".join(
        [OPAQUE_EVIDENCE_DOMAIN, *(value.encode("ascii") for value in (source_policy_id, commit, path_blob_sha, license_blob_sha))]
    )
    return "sha256:" + hashlib.sha256(material).hexdigest()


class DurableOutputGuard:
    def __init__(self, forbidden_raw_identifiers: Iterable[str] = ()):
        self._forbidden = frozenset(value for value in forbidden_raw_identifiers if isinstance(value, str) and value)
        self._patterns = [
            # A token is embedded unless it is directly continued by identifier
            # characters. A '.' continues it only when followed by an
            # alphanumeric (``gpt-7.5``); sentence punctuation does not.
            re.compile(r"(?<![A-Za-z0-9_-])" + re.escape(token) + r"(?![A-Za-z0-9_-]|\.[A-Za-z0-9])")
            for token in sorted(self._forbidden)
        ]

    @property
    def forbidden_count(self) -> int:
        return len(self._forbidden)

    def _check_string(self, value: str) -> None:
        if value in self._forbidden:
            raise ConfidentialityViolation()
        for pattern in self._patterns:
            if pattern.search(value):
                raise ConfidentialityViolation()

    def check(self, value: Any) -> None:
        if isinstance(value, str):
            self._check_string(value)
        elif isinstance(value, dict):
            for key, child in value.items():
                self._check_string(str(key))
                self.check(child)
        elif isinstance(value, (list, tuple)):
            for child in value:
                self.check(child)

    def check_text(self, text: str) -> None:
        self._check_string(text)

    def dumps(self, value: Any, *, indent: int | None = None) -> str:
        self.check(value)
        if indent is None:
            text = strict_json_dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        else:
            text = strict_json_dumps(value, ensure_ascii=False, sort_keys=True, indent=indent)
        self.check_text(text)
        return text

    def write_json(self, path: Path, value: Any, *, indent: int | None = None) -> None:
        text = self.dumps(value, indent=indent) + "\n"
        path.write_text(text, encoding="utf-8")

    def write_text(self, path: Path, text: str, *, append: bool = False) -> None:
        self.check_text(text)
        with path.open("a" if append else "w", encoding="utf-8") as handle:
            handle.write(text)

    def emit(self, stream: TextIO, text: str) -> None:
        self.check_text(text)
        stream.write(text if text.endswith("\n") else text + "\n")
