"""Generic local snapshot candidate construction and publication.

This module is deliberately source-agnostic.  Adapters provide canonical
Layer-1 objects and source summaries; Foundation remains the owner of object
canonicalization, schema validation, cross-object validation, and the
schema-version-specific snapshot digest.

The publisher only writes inside the caller-provided local root.  It stages a
candidate, validates and reloads it, moves the immutable snapshot into place,
and updates ``channels/latest.json`` as the final atomic operation.  A failed
candidate never changes the previous latest pointer.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping

from src.contract_validation import (
    stable_json as _stable_json,
    LocalSchemaValidator,
    canonicalize_pending_evidence,
    finite_numeric_findings,
    strict_json_dumps,
    strict_json_loads,
)
from src.foundation import (
    FoundationError,
    FoundationSnapshot,
    OBJECT_DIRS,
    POINTER_SCHEMA,
    SCHEMA_VERSION,
)


_COLLECTION_ALIASES: dict[str, tuple[str, ...]] = {
    "model_records": ("model_records", "models"),
    "observations": ("observations",),
    "provenance": ("provenance",),
    "conflicts": ("conflicts",),
    "unresolved_identities": ("unresolved_identities", "unresolved"),
    "pending_evidence": ("pending_evidence", "pending"),
}
_SOURCE_STATUS_FIELDS = ("source_status", "source_statuses")
_SOURCE_METADATA_FIELDS = ("source_metadata", "sources_metadata")
_DRIFT_FIELDS = ("source_drift", "source_drift_signal", "drift_signals")
_FATAL_ERROR_FIELDS = ("fatal_errors", "fatal_contract_errors")
_CONTRACT_ERROR_FIELDS = ("contract_errors",)
_ALLOWED_SOURCE_STATUSES = frozenset({"ok", "partial", "failed", "stale_carried"})
_RESULT_STATUS_FIELDS = ("status", "result_status", "outcome")
_SUCCESS_RESULT_STATUSES = frozenset({"ok", "success", "succeeded", "complete", "completed"})
_FAILED_RESULT_STATUSES = frozenset({"failed"})
_MISSING = object()


class PublicationError(Exception):
    """A candidate failed a publication stage and was not promoted."""


@dataclass(frozen=True)
class PublicationResult:
    """Result of a local candidate publication attempt."""

    status: str
    snapshot_id: str | None
    content_digest: str | None
    previous_snapshot_id: str | None
    previous_content_digest: str | None
    snapshot_dir: Path | None
    pointer_path: Path
    snapshot_digest: str | None = None
    previous_snapshot_digest: str | None = None
    diff: dict[str, Any] | None = None
    error: str | None = None


@dataclass(frozen=True)
class _CanonicalInput:
    objects: dict[str, list[dict[str, Any]]]
    source_status: dict[str, str]
    source_metadata: dict[str, dict[str, Any]]
    expected_content_digest: str | None
    expected_snapshot_digest: str | None


def _field(value: Any, names: Iterable[str], default: Any = None) -> Any:
    if isinstance(value, Mapping):
        for name in names:
            if name in value:
                return value[name]
        return default
    for name in names:
        if hasattr(value, name):
            return getattr(value, name)
    return default


def _present_field(value: Any, name: str) -> tuple[bool, Any]:
    """Read one field while preserving the distinction between absent and null."""

    if isinstance(value, Mapping):
        return (name in value, value.get(name))
    try:
        result = getattr(value, name)
    except AttributeError:
        return False, _MISSING
    return True, result


def _mapping_input(value: Any) -> Any:
    """Unwrap a conventional ``canonical`` adapter result when present."""

    canonical = _field(value, ("canonical", "canonical_objects"))
    if canonical is not None and isinstance(canonical, Mapping):
        # Metadata is commonly carried beside canonical objects.  Keep it on
        # the outer result while using the nested object collections.
        if isinstance(value, Mapping):
            merged = dict(value)
            merged.update(canonical)
            return merged
        return canonical
    return value


def _as_collection(value: Any, name: str) -> list[dict[str, Any]]:
    if value is None:
        return []
    if isinstance(value, (str, bytes, Mapping)):
        raise PublicationError(f"{name} must be an iterable of canonical objects")
    try:
        values = list(value)
    except TypeError as exc:
        raise PublicationError(f"{name} must be an iterable of canonical objects") from exc
    if any(not isinstance(item, dict) for item in values):
        raise PublicationError(f"{name} contains a non-object canonical value")
    return [dict(item) for item in values]


def _canonical_input(value: Any) -> _CanonicalInput:
    value = _mapping_input(value)
    objects: dict[str, list[dict[str, Any]]] = {}
    for name in OBJECT_DIRS:
        collection = _field(value, _COLLECTION_ALIASES[name], [])
        objects[name] = _as_collection(collection, name)

    source_status_value = _field(value, _SOURCE_STATUS_FIELDS, {})
    if source_status_value is None:
        source_status_value = {}
    if not isinstance(source_status_value, Mapping):
        raise PublicationError("source_status must be an object")
    source_status = {str(key): status for key, status in source_status_value.items()}
    invalid_statuses = sorted({str(status) for status in source_status.values() if not isinstance(status, str) or status not in _ALLOWED_SOURCE_STATUSES})
    if invalid_statuses:
        raise PublicationError("unsupported source status: " + ", ".join(map(str, invalid_statuses)))
    failed_statuses = sorted(
        source_id for source_id, status in source_status.items()
        if isinstance(status, str) and status.strip().lower() in _FAILED_RESULT_STATUSES
    )
    if failed_statuses:
        raise PublicationError("failed source status: " + ", ".join(failed_statuses))

    source_metadata_value = _field(value, _SOURCE_METADATA_FIELDS, {})
    if source_metadata_value is None:
        source_metadata_value = {}
    if not isinstance(source_metadata_value, Mapping):
        raise PublicationError("source_metadata must be an object")
    source_metadata: dict[str, dict[str, Any]] = {}
    for source_id, metadata in source_metadata_value.items():
        if not isinstance(metadata, Mapping):
            raise PublicationError(f"source_metadata[{source_id}] must be an object")
        source_metadata[str(source_id)] = dict(metadata)

    expected_content_digest = _field(value, ("expected_content_digest",))
    expected_snapshot_digest = _field(value, ("expected_snapshot_digest",))
    if expected_content_digest is not None and not isinstance(expected_content_digest, str):
        raise PublicationError("expected content digest must be a string")
    if expected_snapshot_digest is not None and not isinstance(expected_snapshot_digest, str):
        raise PublicationError("expected snapshot digest must be a string")
    return _CanonicalInput(
        objects,
        source_status,
        source_metadata,
        expected_content_digest,
        expected_snapshot_digest,
    )


def _truthy_signal(value: Any) -> bool:
    if value is None or value is False:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (Mapping, list, tuple, set, frozenset)):
        return bool(value)
    return bool(value)


def _result_state_signals(value: Any) -> list[str]:
    signals: list[str] = []
    envelopes: list[tuple[str, Any]] = [("outer", value)]
    for wrapper_name in ("canonical", "canonical_objects"):
        present, wrapper = _present_field(value, wrapper_name)
        if present and isinstance(wrapper, Mapping):
            envelopes.append((wrapper_name, wrapper))

    for envelope_name, envelope in envelopes:
        for field_name in _RESULT_STATUS_FIELDS:
            present, result_status = _present_field(envelope, field_name)
            if not present:
                continue
            label = field_name if envelope_name == "outer" else f"{envelope_name}.{field_name}"
            if not isinstance(result_status, str):
                signals.append(f"{label}: unsupported result status: {_stable_json(result_status)}")
                continue
            normalized = result_status.strip().lower()
            if normalized in _FAILED_RESULT_STATUSES:
                signals.append(f"{label}: failed")
            elif normalized not in _SUCCESS_RESULT_STATUSES:
                signals.append(f"{label}: unsupported result status: {result_status}")

    return signals


def _validate_publication_result_state(value: Any) -> None:
    """Fail closed on every present status in the supported result envelopes.

    Only the outer result and the explicitly supported canonical wrapper are
    inspected.  This is intentionally not a recursive walk: status fields in
    source payloads and canonical collection records are source-domain data.
    """

    signals = _result_state_signals(value)
    if signals:
        raise PublicationError("candidate rejected before staging: " + " | ".join(signals))


def _failure_signals(value: Any) -> list[str]:
    """Return non-state failure signals from the supported outer result."""

    signals: list[str] = []

    source_status_value = _field(value, _SOURCE_STATUS_FIELDS)
    if isinstance(source_status_value, Mapping):
        for source_id, status in sorted(source_status_value.items(), key=lambda item: str(item[0])):
            if isinstance(status, str) and status.strip().lower() in _FAILED_RESULT_STATUSES:
                signals.append(f"source_status[{source_id}]: failed")
    elif isinstance(source_status_value, str) and source_status_value.strip().lower() in _FAILED_RESULT_STATUSES:
        signals.append("source_status: failed")

    for field_name in _DRIFT_FIELDS:
        signal = _field(value, (field_name,))
        if _truthy_signal(signal):
            if isinstance(signal, str):
                signals.append(f"{field_name}: {signal}")
            else:
                signals.append(f"{field_name}: {_stable_json(signal)}")
    for field_name in _FATAL_ERROR_FIELDS:
        errors = _field(value, (field_name,))
        if _truthy_signal(errors):
            if isinstance(errors, (list, tuple)):
                signals.extend(f"{field_name}: {error}" for error in errors)
            else:
                signals.append(f"{field_name}: {_stable_json(errors)}")
    for field_name in _CONTRACT_ERROR_FIELDS:
        errors = _field(value, (field_name,))
        if not _truthy_signal(errors):
            continue
        values = errors if isinstance(errors, (list, tuple)) else [errors]
        for error in values:
            fatal = (
                not isinstance(error, Mapping)
                or error.get("fatal") is True
                or str(error.get("severity", "")).lower() == "fatal"
            )
            if fatal:
                signals.append(f"{field_name}: {error if isinstance(error, str) else _stable_json(error)}")
    return signals


def _identity_for(collection: str, item: Mapping[str, Any]) -> str:
    if collection == "unresolved_identities":
        return "|".join(str(item.get(key, "")) for key in ("appeared_in", "surface", "seen_as"))
    identity_fields = {
        "model_records": "model_key",
        "observations": "obs_id",
        "provenance": "provenance_ref",
        "conflicts": "id",
        "pending_evidence": "pending_id",
    }
    return str(item.get(identity_fields[collection], ""))


def _collection_diff(
    previous: Iterable[Mapping[str, Any]], current: Iterable[Mapping[str, Any]], collection: str,
) -> dict[str, list[str]]:
    previous_by_id = {_identity_for(collection, item): item for item in previous}
    current_by_id = {_identity_for(collection, item): item for item in current}
    previous_ids = set(previous_by_id)
    current_ids = set(current_by_id)
    return {
        "added": sorted(current_ids - previous_ids),
        "changed": sorted(
            identity for identity in previous_ids & current_ids
            if _stable_json(previous_by_id[identity]) != _stable_json(current_by_id[identity])
        ),
        "removed": sorted(previous_ids - current_ids),
    }


def _source_diff(previous: FoundationSnapshot | None, current: FoundationSnapshot) -> dict[str, Any]:
    previous_sources = {
        source["source_id"]: source for source in previous.manifest["sources"]
    } if previous else {}
    current_sources = {source["source_id"]: source for source in current.manifest["sources"]}
    status_changes = []
    summary_changes = []
    for source_id in sorted(set(previous_sources) | set(current_sources)):
        before = previous_sources.get(source_id)
        after = current_sources.get(source_id)
        if before is None or after is None:
            status_changes.append({"source_id": source_id, "previous": before and before.get("status"), "current": after and after.get("status")})
            summary_changes.append({"source_id": source_id, "previous": before, "current": after})
            continue
        if before.get("status") != after.get("status"):
            status_changes.append({"source_id": source_id, "previous": before.get("status"), "current": after.get("status")})
        changed_fields = sorted(
            field for field in set(before) | set(after)
            if before.get(field) != after.get(field)
        )
        if changed_fields:
            summary_changes.append({
                "source_id": source_id,
                "changed_fields": changed_fields,
                "previous": before,
                "current": after,
            })

    previous_schema = previous.manifest.get("schema_version") if previous else None
    current_schema = current.manifest.get("schema_version")
    return {
        "schema_version_changed": previous is not None and previous_schema != current_schema,
        "previous_schema_version": previous_schema,
        "current_schema_version": current_schema,
        "source_ids_added": sorted(set(current_sources) - set(previous_sources)),
        "source_ids_removed": sorted(set(previous_sources) - set(current_sources)),
        "source_status_changes": status_changes,
        "source_summary_changes": summary_changes,
    }


def snapshot_diff(previous: FoundationSnapshot | None, current: FoundationSnapshot) -> dict[str, Any]:
    """Return a deterministic, factual comparison of two snapshot artifacts."""

    empty: dict[str, list[dict[str, Any]]] = {name: [] for name in OBJECT_DIRS}
    previous_objects = previous.objects if previous else empty
    source_changes = _source_diff(previous, current)
    canonical_content_changed = previous is None or previous.content_digest != current.content_digest
    snapshot_state_changed = previous is None or _stable_json(previous.no_change_state) != _stable_json(current.no_change_state)
    source_summary_changed = previous is None or _stable_json(previous.manifest.get("sources", [])) != _stable_json(current.manifest.get("sources", []))
    return {
        "previous_snapshot_id": previous.snapshot_id if previous else None,
        "previous_content_digest": previous.content_digest if previous else None,
        "previous_snapshot_digest": previous.snapshot_digest if previous else None,
        "current_snapshot_id": current.snapshot_id,
        "current_content_digest": current.content_digest,
        "current_snapshot_digest": current.snapshot_digest,
        "canonical_content_changed": canonical_content_changed,
        "snapshot_state_changed": snapshot_state_changed,
        "source_summary_changed": source_summary_changed,
        "models": _collection_diff(previous_objects["model_records"], current.objects["model_records"], "model_records"),
        "observations": _collection_diff(previous_objects["observations"], current.objects["observations"], "observations"),
        "unresolved": _collection_diff(previous_objects["unresolved_identities"], current.objects["unresolved_identities"], "unresolved_identities"),
        "pending_evidence": _collection_diff(previous_objects["pending_evidence"], current.objects["pending_evidence"], "pending_evidence"),
        "source_status_changes": source_changes["source_status_changes"],
        "schema_source_drift": source_changes,
    }


class LocalSnapshotPublisher:
    """Build and publish generic canonical source output to local storage only."""

    def __init__(self, root: Path, validator: LocalSchemaValidator | None = None):
        self.root = Path(root)
        self.snapshots = self.root / "snapshots"
        self.channel_dir = self.root / "channels"
        self.latest = self.channel_dir / "latest.json"
        self.validator = validator or LocalSchemaValidator()

    @staticmethod
    def _contained_path(path: Path, root: Path, label: str) -> Path:
        try:
            resolved_root = root.resolve()
            resolved_path = path.resolve()
            resolved_path.relative_to(resolved_root)
        except (OSError, RuntimeError, ValueError) as exc:
            raise PublicationError(f"{label} escapes publication root") from exc
        return resolved_path

    def _validate_publication_roots(self, staging_root: Path | None = None) -> None:
        """Validate fixed publication-owned directories before they are used."""

        resolved_root = self.root.resolve()
        self._contained_path(self.snapshots, resolved_root, "snapshots root")
        self._contained_path(self.channel_dir, resolved_root, "channels root")
        if staging_root is not None:
            self._contained_path(staging_root, resolved_root, "staging root")

    def _load_latest(self) -> FoundationSnapshot | None:
        self._validate_publication_roots()
        pointer_path = self.latest if self.latest.exists() or self.latest.is_symlink() else self.root / "CURRENT.json"
        if not pointer_path.exists() and not pointer_path.is_symlink():
            return None
        try:
            pointer_path = self._contained_path(pointer_path, self.root, "latest pointer")
        except PublicationError:
            raise
        try:
            pointer = strict_json_loads(pointer_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
            raise PublicationError("latest pointer cannot be read") from exc
        findings = self.validator.validate(pointer, POINTER_SCHEMA)
        if findings:
            raise PublicationError("latest pointer failed validation: " + " | ".join(f.format() for f in findings))
        snapshot_dir = self._contained_snapshot_dir(pointer["snapshot_id"])
        try:
            snapshot = FoundationSnapshot.load(snapshot_dir, self.validator)
        except FoundationError as exc:
            raise PublicationError(f"latest snapshot is invalid: {exc}") from exc
        if snapshot.content_digest != pointer["content_digest"]:
            raise PublicationError("latest pointer digest does not match snapshot")
        pointer_snapshot_digest = pointer.get("snapshot_digest")
        if snapshot.snapshot_digest is None:
            if pointer_snapshot_digest is not None:
                raise PublicationError("legacy latest pointer must not claim snapshot_digest")
        elif pointer_snapshot_digest != snapshot.snapshot_digest:
            raise PublicationError("latest pointer snapshot_digest does not match snapshot")
        if snapshot.manifest.get("schema_version") != pointer["schema_version"]:
            raise PublicationError("latest pointer schema_version does not match snapshot")
        return snapshot

    def _contained_snapshot_dir(self, snapshot_id: Any) -> Path:
        """Resolve a channel identifier without allowing filesystem escape."""

        if not isinstance(snapshot_id, str) or not snapshot_id:
            raise PublicationError("latest pointer snapshot_id escapes publication root")
        try:
            identifier = Path(snapshot_id)
            if identifier.is_absolute() or len(identifier.parts) != 1:
                raise PublicationError("latest pointer snapshot_id escapes publication root")
            snapshots_root = self._contained_path(self.snapshots, self.root, "snapshots root")
            snapshot_dir = self._contained_path(self.snapshots / identifier, snapshots_root, "snapshot directory")
        except PublicationError:
            raise
        except (OSError, RuntimeError, ValueError) as exc:
            raise PublicationError("latest pointer snapshot_id escapes publication root") from exc
        return snapshot_dir

    @staticmethod
    def _validate_source_metadata(source_metadata: Mapping[str, Mapping[str, Any]]) -> None:
        for source_id, metadata in source_metadata.items():
            for field_name in ("attribution", "rights_ref"):
                value = metadata.get(field_name)
                if value is not None and (not isinstance(value, str) or not value):
                    raise PublicationError(f"source_metadata[{source_id}].{field_name} must be a non-empty string")
            as_of = metadata.get("as_of")
            if as_of is not None and (not isinstance(as_of, str) or not as_of):
                raise PublicationError(f"source_metadata[{source_id}].as_of must be an ISO-8601 date-time or null")
            for field_name in ("adapter_version",):
                value = metadata.get(field_name)
                if value is not None and (not isinstance(value, str) or not value):
                    raise PublicationError(f"source_metadata[{source_id}].{field_name} must be a non-empty string")
            for field_name in ("record_count", "pending_count"):
                value = metadata.get(field_name)
                if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 0):
                    raise PublicationError(f"source_metadata[{source_id}].{field_name} must be a non-negative integer")
            payload_digest = metadata.get("payload_digest")
            if payload_digest is not None and (
                not isinstance(payload_digest, str)
                or not payload_digest.startswith("sha256:")
                or len(payload_digest) != len("sha256:") + 64
                or any(character not in "0123456789abcdef" for character in payload_digest.removeprefix("sha256:"))
            ):
                raise PublicationError(f"source_metadata[{source_id}].payload_digest is invalid")

    @staticmethod
    def _make_immutable(snapshot_dir: Path) -> None:
        """Prevent the publisher from rewriting a finalized snapshot in place."""

        for path in sorted(snapshot_dir.rglob("*")):
            if path.is_file():
                path.chmod(0o444)
        for path in sorted((path for path in snapshot_dir.rglob("*") if path.is_dir()), reverse=True):
            path.chmod(0o555)
        snapshot_dir.chmod(0o555)

    def _write_latest(self, snapshot: FoundationSnapshot, *, published_at: str | None = None) -> None:
        self._validate_publication_roots()
        pointer = {
            "channel": "stable",
            "snapshot_id": snapshot.snapshot_id,
            "content_digest": snapshot.content_digest,
            "published_at": published_at or snapshot.manifest["generated_at"],
            "schema_version": snapshot.manifest.get("schema_version", SCHEMA_VERSION),
        }
        if snapshot.snapshot_digest is not None:
            pointer["snapshot_digest"] = snapshot.snapshot_digest
        findings = self.validator.validate(pointer, POINTER_SCHEMA)
        if findings:
            raise PublicationError("latest pointer failed validation: " + " | ".join(f.format() for f in findings))
        self.channel_dir.mkdir(parents=True, exist_ok=True)
        temporary = self.channel_dir / f".latest.json.{os.getpid()}.tmp"
        try:
            temporary.write_text(_stable_json(pointer) + "\n", encoding="utf-8", newline="\n")
            os.replace(temporary, self.latest)
        except OSError as exc:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
            raise PublicationError("could not atomically update latest pointer") from exc

    def publish(
        self,
        source_result: Any,
        *,
        generated_at: str | None = None,
        published_at: str | None = None,
        commit_sha: str | None = None,
    ) -> PublicationResult:
        """Build, validate, finalize, and locally promote one candidate.

        ``source_result`` may be an ``IngestionArtifact`` or any mapping/object
        exposing the generic canonical collection names.  No network, GitHub,
        branch, tag, release, or remote/channel outside ``root`` is touched.
        """

        pointer_path = self.latest
        _validate_publication_result_state(source_result)
        failure_signals = _failure_signals(source_result)
        if failure_signals:
            raise PublicationError("candidate rejected before staging: " + " | ".join(failure_signals))

        candidate = _canonical_input(source_result)
        self._validate_source_metadata(candidate.source_metadata)
        finite_findings = finite_numeric_findings(
            {
                "objects": candidate.objects,
                "source_status": candidate.source_status,
                "source_metadata": candidate.source_metadata,
            }
        )
        if finite_findings:
            raise PublicationError(
                "candidate rejected before staging: "
                + " | ".join(f.format() for f in finite_findings)
            )
        pending = canonicalize_pending_evidence(candidate.objects["pending_evidence"])
        if pending.collisions:
            raise PublicationError("pending evidence identity collision: " + ", ".join(pending.collisions))
        candidate.objects["pending_evidence"] = list(pending.records)

        self._validate_publication_roots()
        self.root.mkdir(parents=True, exist_ok=True)
        previous = self._load_latest()
        previous_snapshot_id = previous.snapshot_id if previous else None
        previous_digest = previous.content_digest if previous else None
        previous_snapshot_digest = previous.snapshot_digest if previous else None

        staging_root: Path | None = None
        staged_snapshot: FoundationSnapshot | None = None
        try:
            staging_root = Path(tempfile.mkdtemp(prefix=".snapshot-candidate-", dir=self.root))
            self._validate_publication_roots(staging_root)
            try:
                staged_snapshot = FoundationSnapshot.create(
                    output_root=staging_root,
                    objects=candidate.objects,
                    generated_at=generated_at,
                    source_status=candidate.source_status,
                    source_metadata=candidate.source_metadata,
                    prev_snapshot_id=previous_snapshot_id,
                    commit_sha=commit_sha,
                    validator=self.validator,
                    set_current=False,
                )
                # Reload is the candidate's final schema, graph, count, and
                # digest check.  This catches a stage/write mismatch before
                # anything enters the finalized snapshots directory.
                staged_snapshot = FoundationSnapshot.load(staged_snapshot.root, self.validator)
            except (FoundationError, OSError) as exc:
                raise PublicationError(f"candidate validation failed: {exc}") from exc

            if (
                candidate.expected_content_digest is not None
                and staged_snapshot.content_digest != candidate.expected_content_digest
            ):
                raise PublicationError(
                    "candidate digest inconsistency: "
                    f"expected content digest {candidate.expected_content_digest}, got {staged_snapshot.content_digest}"
                )
            if (
                candidate.expected_snapshot_digest is not None
                and staged_snapshot.snapshot_digest != candidate.expected_snapshot_digest
            ):
                raise PublicationError(
                    "candidate digest inconsistency: "
                    f"expected {candidate.expected_snapshot_digest}, got {staged_snapshot.snapshot_digest}"
                )

            diff = snapshot_diff(previous, staged_snapshot)
            final_dir = self.snapshots / staged_snapshot.snapshot_id
            self._contained_snapshot_dir(staged_snapshot.snapshot_id)
            self.snapshots.mkdir(parents=True, exist_ok=True)

            if previous is not None and _stable_json(previous.no_change_state) == _stable_json(staged_snapshot.no_change_state):
                return PublicationResult(
                    status="NO_CHANGE",
                    snapshot_id=previous.snapshot_id,
                    content_digest=previous.content_digest,
                    previous_snapshot_id=previous_snapshot_id,
                    previous_content_digest=previous_digest,
                    snapshot_dir=previous.root,
                    pointer_path=pointer_path,
                    snapshot_digest=previous.snapshot_digest,
                    previous_snapshot_digest=previous_snapshot_digest,
                    diff=diff,
                )

            result_status = "PROMOTED"
            if final_dir.exists():
                try:
                    finalized = FoundationSnapshot.load(final_dir, self.validator)
                except FoundationError as exc:
                    raise PublicationError(f"existing immutable snapshot is invalid: {exc}") from exc
                if (
                    finalized.snapshot_id != staged_snapshot.snapshot_id
                    or finalized.snapshot_digest != staged_snapshot.snapshot_digest
                    or finalized.content_digest != staged_snapshot.content_digest
                    or _stable_json(finalized.no_change_state) != _stable_json(staged_snapshot.no_change_state)
                    or _stable_json(finalized.manifest) != _stable_json(staged_snapshot.manifest)
                ):
                    raise PublicationError("snapshot identity collision at finalized path")
                result_status = "REUSE_EXISTING"
            else:
                os.replace(staged_snapshot.root, final_dir)
                self._make_immutable(final_dir)

            finalized = FoundationSnapshot.load(final_dir, self.validator)
            self._write_latest(finalized, published_at=published_at)
            return PublicationResult(
                status=result_status,
                snapshot_id=finalized.snapshot_id,
                content_digest=finalized.content_digest,
                previous_snapshot_id=previous_snapshot_id,
                previous_content_digest=previous_digest,
                snapshot_dir=final_dir,
                pointer_path=pointer_path,
                snapshot_digest=finalized.snapshot_digest,
                previous_snapshot_digest=previous_snapshot_digest,
                diff=diff,
            )
        except PublicationError:
            raise
        except OSError as exc:
            raise PublicationError(f"candidate promotion failed: {exc}") from exc
        finally:
            if staging_root is not None and staging_root.exists():
                shutil.rmtree(staging_root, ignore_errors=True)


# Descriptive alias for callers that want to name the orchestration explicitly.
SnapshotPublicationPipeline = LocalSnapshotPublisher


__all__ = [
    "LocalSnapshotPublisher",
    "PublicationError",
    "PublicationResult",
    "SnapshotPublicationPipeline",
    "snapshot_diff",
]
