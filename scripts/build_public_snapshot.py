#!/usr/bin/env python3
"""Build the public, dated Foundation snapshot from reviewed inputs only.

Inputs are explicit and local:

* one saved Aider Polyglot source run (``daily_source_refresh.py --mode live
  --only-source aider-polyglot --output-dir DIR``);
* a public model registry (``model_records/`` plus its ``provenance/``);
* that registry's rights projection manifest.

The snapshot keeps exactly the registry's models and the Aider observations
whose subject is one of them. Unresolved Aider rows (pending evidence and
unresolved identities) are dropped and counted. Every provenance record must
pass the existing public rights policy before anything is written; the build
fails closed otherwise. No network access happens here.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts.daily_source_refresh import load_source_results  # noqa: E402
from src.canonical_registry import load_canonical_registry  # noqa: E402
from src.foundation import FoundationSnapshot  # noqa: E402
from src.ingest.aider_polyglot import SOURCE_ID as AIDER_SOURCE_ID  # noqa: E402
from src.ingest.openrouter import IngestionArtifact  # noqa: E402
from src.public_data_policy import project_public_candidate  # noqa: E402
from src.public_rights_projection import (  # noqa: E402
    load_and_validate_projection,
    select_projection_model_records,
    validate_projection_coverage,
)


class PublicSnapshotError(RuntimeError):
    pass


def _aider_artifact(source_output_dir: Path) -> tuple[Any, Any]:
    results = load_source_results(source_output_dir)
    if [result.source_id for result in results] != [AIDER_SOURCE_ID]:
        raise PublicSnapshotError("PUBLIC_SNAPSHOT_EXPECTS_ONLY_AIDER")
    result = results[0]
    if result.status != "SUCCESS" or result.artifact is None:
        raise PublicSnapshotError(f"PUBLIC_SNAPSHOT_AIDER_NOT_SUCCESS: {result.status}")
    return result, result.artifact


def build_public_snapshot(
    *,
    source_output_dir: Path,
    model_registry_root: Path,
    provenance_root: Path,
    projection_manifest: Path,
    output_root: Path,
    generated_at: str,
) -> tuple[FoundationSnapshot, dict[str, Any]]:
    registry = load_canonical_registry(model_registry_root.resolve(), provenance_root.resolve())
    grants = load_and_validate_projection(projection_manifest, registry.provenance)
    # The grant set must be exactly what the models with an Aider alias need,
    # field class by field class (the rights preflight makes the same check).
    validate_projection_coverage(grants, registry.model_records, registry.provenance)
    # That check covers only the models with an Aider alias, so nothing else
    # may be exported: a registry model outside that set stops the build.
    covered = {record["model_key"] for record in select_projection_model_records(registry.model_records)}
    outside = sorted(record["model_key"] for record in registry.model_records if record["model_key"] not in covered)
    if outside:
        raise PublicSnapshotError("PUBLIC_SNAPSHOT_MODEL_OUTSIDE_PROJECTION: " + ", ".join(outside))
    result, artifact = _aider_artifact(source_output_dir)

    model_keys = {record["model_key"] for record in registry.model_records}
    observations = [item for item in artifact.observations if item["subject"]["model_key"] in model_keys]
    aider_provenance = {item["provenance_ref"]: item for item in artifact.provenance}
    observation_refs = {item["provenance_ref"] for item in observations}
    missing = sorted(observation_refs - set(aider_provenance))
    if missing:
        raise PublicSnapshotError("PUBLIC_SNAPSHOT_OBSERVATION_PROVENANCE_MISSING: " + ", ".join(missing))
    metadata = artifact.source_metadata.get(AIDER_SOURCE_ID, {})

    # Everything that will be written goes through the one public projection
    # policy, the same one the public reference path uses. It authorises every
    # provenance reference for each field class that cites it, refuses a
    # serving route, a non-curated registry source and a non-public alias
    # source, and leaves out aliases from private sources. This script adds no
    # rights rule of its own.
    projected = project_public_candidate(
        IngestionArtifact(
            model_records=[dict(record) for record in registry.model_records],
            observations=observations,
            provenance=[*registry.provenance, *(aider_provenance[ref] for ref in sorted(observation_refs))],
            source_status={AIDER_SOURCE_ID: artifact.source_status.get(AIDER_SOURCE_ID, "ok")},
            source_metadata={AIDER_SOURCE_ID: dict(metadata)},
        ),
        projection_grants=grants,
    )
    model_records = projected.model_records
    observations = projected.observations
    provenance = projected.provenance
    snapshot = FoundationSnapshot.create(
        output_root=output_root,
        objects={
            "model_records": model_records,
            "observations": observations,
            "provenance": provenance,
        },
        generated_at=generated_at,
        source_status={AIDER_SOURCE_ID: artifact.source_status.get(AIDER_SOURCE_ID, "ok")},
        source_metadata={AIDER_SOURCE_ID: metadata},
    )
    summary = {
        "snapshot_id": snapshot.snapshot_id,
        "content_digest": snapshot.content_digest,
        "generated_at": generated_at,
        "aider_fetched_at": result.fetched_at,
        "aider_source_digest": result.source_digest,
        "model_count": len(model_records),
        "observation_count": len(observations),
        "provenance_count": len(provenance),
        "dropped_aider_observations_outside_registry": len(artifact.observations) - len(observations),
        "dropped_aider_pending_evidence": len(artifact.pending_evidence),
        "dropped_aider_unresolved_identities": len(artifact.unresolved_identities),
    }
    return snapshot, summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--source-output-dir", type=Path, required=True)
    parser.add_argument("--model-registry-root", type=Path, default=PROJECT_ROOT / "data/public-registry")
    parser.add_argument("--provenance-root", type=Path, default=PROJECT_ROOT / "data/public-registry/provenance")
    parser.add_argument(
        "--projection-manifest", type=Path, default=PROJECT_ROOT / "data/public-registry/public-rights-projection.json"
    )
    parser.add_argument("--output-root", type=Path, default=PROJECT_ROOT / "data/foundation")
    parser.add_argument("--generated-at", required=True)
    args = parser.parse_args(argv)
    try:
        _, summary = build_public_snapshot(
            source_output_dir=args.source_output_dir,
            model_registry_root=args.model_registry_root,
            provenance_root=args.provenance_root,
            projection_manifest=args.projection_manifest,
            output_root=args.output_root,
            generated_at=args.generated_at,
        )
    except Exception as exc:  # fail closed with a single machine-readable line
        print(f"PUBLIC_SNAPSHOT_BUILD_FAILED: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(summary, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
