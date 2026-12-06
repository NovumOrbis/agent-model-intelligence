"""Validate and expose one AMI Public Reference V3 downloaded artifact."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.contract_validation import LocalSchemaValidator, strict_json_load
from src.reference_export_v3 import ReferenceV3ExportError, validate_models_reference_v3_semantics

REFERENCE_NAME = "models-reference.json"
REFERENCE_SCHEMA = "models_reference_v3.schema.json"


class ReferenceValidationError(ValueError):
    """The downloaded artifact does not contain one valid V3 reference."""


def _walk_artifact(root: Path) -> list[Path]:
    matches: list[Path] = []
    pending = [root]
    while pending:
        current = pending.pop()
        try:
            entries = sorted(os.scandir(current), key=lambda entry: entry.name)
        except OSError as exc:
            raise ReferenceValidationError("downloaded artifact could not be inspected") from exc
        for entry in entries:
            entry_path = Path(entry.path)
            try:
                if entry.is_symlink():
                    raise ReferenceValidationError("downloaded artifact contains a symlink")
                if entry.is_dir(follow_symlinks=False):
                    if entry.name == REFERENCE_NAME:
                        raise ReferenceValidationError("models-reference.json is a directory")
                    pending.append(entry_path)
                    continue
                if not entry.is_file(follow_symlinks=False):
                    raise ReferenceValidationError("downloaded artifact contains a non-regular file")
                resolved = entry_path.resolve(strict=True)
                try:
                    resolved.relative_to(root)
                except ValueError as exc:
                    raise ReferenceValidationError("downloaded artifact path escapes its root") from exc
                if entry.name == REFERENCE_NAME:
                    matches.append(resolved)
            except OSError as exc:
                raise ReferenceValidationError("downloaded artifact could not be inspected") from exc
    return matches


def _load_reference(reference_path: Path) -> dict[str, Any]:
    try:
        with reference_path.open("r", encoding="utf-8") as handle:
            reference = strict_json_load(handle)
    except (OSError, UnicodeError, ValueError) as exc:
        raise ReferenceValidationError("models-reference.json is not valid JSON") from exc
    findings = LocalSchemaValidator().validate(reference, REFERENCE_SCHEMA)
    if findings:
        raise ReferenceValidationError("models-reference.json failed the Public Reference V3 contract")
    try:
        validate_models_reference_v3_semantics(reference)
    except ReferenceV3ExportError as exc:
        raise ReferenceValidationError("models-reference.json failed V3 semantic closure") from exc
    return reference


def _write_outputs(output_file: Path, values: dict[str, str]) -> None:
    if any("\n" in value or "\r" in value for value in values.values()):
        raise ReferenceValidationError("reference output contains an unsafe line break")
    try:
        with output_file.open("a", encoding="utf-8") as handle:
            for name, value in values.items():
                handle.write(f"{name}={value}\n")
    except OSError as exc:
        raise ReferenceValidationError("GitHub output file could not be written") from exc


def validate_reference(artifact_dir: Path, output_file: Path | None = None) -> dict[str, str]:
    artifact_root = Path(artifact_dir)
    if not artifact_root.is_absolute() or artifact_root.is_symlink() or not artifact_root.is_dir():
        raise ReferenceValidationError("downloaded artifact directory is unavailable")
    artifact_root = artifact_root.resolve(strict=True)
    matches = _walk_artifact(artifact_root)
    if len(matches) == 0:
        raise ReferenceValidationError("exactly one models-reference.json is required; none found")
    if len(matches) != 1:
        raise ReferenceValidationError("exactly one models-reference.json is required; multiple found")

    reference_path = matches[0]
    reference = _load_reference(reference_path)
    rights = reference["rights"]
    outputs = {
        "reference-path": str(reference_path),
        "reference-version": str(reference["reference_version"]),
        "candidate-content-digest": str(reference["candidate_content_digest"]),
        "generated-at": str(reference["generated_at"]),
        "rights-policy-id": str(rights["policy_id"]),
        "rights-excluded-model-count": str(rights["excluded_model_count"]),
        "rights-excluded-observation-count": str(rights["excluded_observation_count"]),
        "rights-dynamic-included-model-count": str(rights["dynamic_included_model_count"]),
        "rights-withheld-dynamic-identity-count": str(rights["withheld_dynamic_identity_count"]),
    }
    if output_file is not None:
        _write_outputs(Path(output_file), outputs)
    return outputs


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifact-dir", type=Path, required=True)
    parser.add_argument("--output-file", type=Path)
    args = parser.parse_args(argv)
    try:
        validate_reference(args.artifact_dir, args.output_file)
    except ReferenceValidationError as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
