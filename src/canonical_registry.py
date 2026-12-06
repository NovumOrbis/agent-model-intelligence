"""Explicit repository-contained canonical ModelRecord/Provenance binding.

The canonical registry is deliberately narrower than the repository.  Callers
must name the selected ModelRecord snapshot root and the accepted durable
Provenance root independently.  The loader reads only direct JSON children of
those two explicit directories; it never searches the repository, consults the
working directory, or falls back to a sibling directory.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from src.contract_validation import (
    LocalSchemaValidator,
    finite_numeric_findings,
    lint_prohibited_fields,
    strict_json_loads,
)


class CanonicalRegistryError(ValueError):
    """The explicit canonical registry contract could not be materialized."""


@dataclass(frozen=True)
class CanonicalRegistry:
    """The two canonical collections obtained from one explicit binding."""

    model_records: tuple[dict[str, Any], ...]
    provenance: tuple[dict[str, Any], ...]
    model_registry_root: Path
    provenance_root: Path


def _explicit_directory(value: Path, label: str) -> Path:
    path = Path(value)
    if not path.is_absolute():
        raise CanonicalRegistryError(f"{label} must be an absolute path")
    resolved = path.resolve()
    if not resolved.is_dir():
        raise CanonicalRegistryError(f"{label} is not a directory: {resolved}")
    return resolved


def _direct_json_files(root: Path, label: str) -> list[Path]:
    """Return only the deterministic direct JSON collection under ``root``."""

    try:
        paths = sorted(
            item for item in root.iterdir()
            if item.is_file() and item.suffix == ".json"
        )
    except OSError as exc:
        raise CanonicalRegistryError(f"cannot enumerate {label}: {root}") from exc
    if not paths:
        raise CanonicalRegistryError(f"no canonical {label} JSON files found under {root}")
    return paths


def _read_json(path: Path, label: str) -> Any:
    try:
        return strict_json_loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        raise CanonicalRegistryError(f"cannot read canonical {label}: {path}") from exc


def _validated_collection(paths: list[Path], *, schema_name: str, identity_field: str, label: str) -> tuple[dict[str, Any], ...]:
    validator = LocalSchemaValidator()
    values: list[dict[str, Any]] = []
    seen: set[str] = set()
    for path in paths:
        value = _read_json(path, label)
        if not isinstance(value, dict):
            raise CanonicalRegistryError(f"canonical {label} must be an object: {path}")
        findings = [
            *finite_numeric_findings(value),
            *validator.validate(value, schema_name),
            *lint_prohibited_fields(value),
        ]
        if findings:
            detail = " | ".join(finding.format() for finding in findings)
            raise CanonicalRegistryError(f"canonical {label} failed validation at {path}: {detail}")
        identity = value.get(identity_field)
        if not isinstance(identity, str) or not identity:
            raise CanonicalRegistryError(
                f"canonical {label} has an invalid {identity_field}: {identity!r} ({path})"
            )
        if identity in seen:
            raise CanonicalRegistryError(f"duplicate canonical {identity_field}: {identity}")
        seen.add(identity)
        values.append(dict(value))
    return tuple(sorted(values, key=lambda item: item[identity_field]))


def load_canonical_registry(model_registry_root: Path, provenance_root: Path) -> CanonicalRegistry:
    """Load the selected ModelRecord snapshot and durable Provenance store.

    ``model_registry_root`` must be the explicit parent directory containing
    exactly the selected ``model_records/`` collection.  ``provenance_root``
    must be the separately explicit accepted canonical Provenance directory.
    Both arguments must be absolute paths so a caller's current working
    directory cannot change registry selection.
    """

    selected_root = _explicit_directory(model_registry_root, "model registry root")
    model_records_root = selected_root / "model_records"
    if not model_records_root.is_dir():
        raise CanonicalRegistryError(
            f"model registry root must contain an explicit model_records directory: {selected_root}"
        )
    selected_provenance_root = _explicit_directory(provenance_root, "canonical Provenance root")

    model_records = _validated_collection(
        _direct_json_files(model_records_root, "ModelRecord"),
        schema_name="model_record.schema.json",
        identity_field="model_key",
        label="ModelRecord",
    )
    provenance = _validated_collection(
        _direct_json_files(selected_provenance_root, "Provenance"),
        schema_name="provenance.schema.json",
        identity_field="provenance_ref",
        label="Provenance",
    )
    return CanonicalRegistry(
        model_records=model_records,
        provenance=provenance,
        model_registry_root=selected_root,
        provenance_root=selected_provenance_root,
    )
