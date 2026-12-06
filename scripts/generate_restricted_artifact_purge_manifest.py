#!/usr/bin/env python3
"""Generate a deterministic, inventory-only AMI publicization cleanup manifest."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any, Mapping

TARGET_ARTIFACT_POLICY = {
    "ami-v0-artificial-analysis": {
        "classification": "PRIVATE_RESTRICTED_SOURCE_ARTIFACT",
        "reason": "private_restricted_source",
    },
    "ami-v0-swe-bench": {
        "classification": "PUBLIC_NONCOMMERCIAL_LEADERBOARD_ARTIFACT",
        "reason": "noncommercial_leaderboard_source",
    },
    "ami-v0-daily-source-refresh": {
        "classification": "MIXED_LEGACY_AGGREGATE_ARTIFACT",
        "reason": "historical_aggregate_may_contain_restricted_candidate_evidence",
    },
    "ami-v0-aider": {
        "classification": "PUBLIC_PERMISSIVE_NONMINIMAL_LEGACY_ARTIFACT",
        "reason": "legacy_nonminimal_source_artifact",
    },
}
TARGET_ARTIFACT_PREFIX_POLICY = {
    "ami-v0-openrouter": {
        "classification": "PRIVATE_RESTRICTED_SOURCE_ARTIFACT",
        "reason": "private_restricted_source",
    }
}


class PurgeManifestError(ValueError):
    pass


def _policy(name: str) -> Mapping[str, str] | None:
    direct = TARGET_ARTIFACT_POLICY.get(name)
    if direct is not None:
        return direct
    for prefix, policy in TARGET_ARTIFACT_PREFIX_POLICY.items():
        if name.startswith(prefix):
            return policy
    return None


def _run_metadata(payload: Any) -> dict[int, Mapping[str, Any]]:
    if not isinstance(payload, Mapping):
        return {}
    runs = payload.get("runs")
    if runs is None:
        return {}
    if not isinstance(runs, list) or any(not isinstance(item, Mapping) for item in runs):
        raise PurgeManifestError("runs must be an array of objects")
    result: dict[int, Mapping[str, Any]] = {}
    for run in runs:
        run_id = run.get("id")
        if isinstance(run_id, bool) or not isinstance(run_id, int) or run_id <= 0:
            raise PurgeManifestError("run id must be a positive integer")
        if run_id in result:
            raise PurgeManifestError(f"duplicate run id: {run_id}")
        result[run_id] = run
    return result


def build_purge_manifest(payload: Any, *, input_sha256: str) -> dict[str, Any]:
    artifacts = payload.get("artifacts") if isinstance(payload, Mapping) else payload
    if not isinstance(artifacts, list) or any(not isinstance(item, Mapping) for item in artifacts):
        raise PurgeManifestError("input must be an artifact array or object with artifacts array")
    run_metadata = _run_metadata(payload)

    targets = []
    seen_ids: set[int] = set()
    for artifact in artifacts:
        artifact_id = artifact.get("id")
        name = artifact.get("name")
        if isinstance(artifact_id, bool) or not isinstance(artifact_id, int) or artifact_id <= 0:
            raise PurgeManifestError("artifact id must be a positive integer")
        if artifact_id in seen_ids:
            raise PurgeManifestError(f"duplicate artifact id: {artifact_id}")
        seen_ids.add(artifact_id)
        if not isinstance(name, str) or not name:
            raise PurgeManifestError(f"artifact {artifact_id} has invalid name")

        policy = _policy(name)
        if policy is None:
            continue

        run = artifact.get("workflow_run")
        if not isinstance(run, Mapping) or not isinstance(run.get("id"), int):
            raise PurgeManifestError(f"purge target artifact {artifact_id} lacks workflow run metadata")
        run_id = run["id"]
        richer_run = run_metadata.get(run_id, {})
        if run_metadata and not richer_run:
            raise PurgeManifestError(
                f"purge target artifact {artifact_id} references run {run_id} absent from runs inventory"
            )

        targets.append({
            "artifact_id": artifact_id,
            "name": name,
            "run_id": run_id,
            "run_number": richer_run.get("run_number"),
            "run_event": richer_run.get("event"),
            "run_conclusion": richer_run.get("conclusion"),
            "head_sha": run.get("head_sha", richer_run.get("head_sha")),
            "head_branch": run.get("head_branch", richer_run.get("head_branch")),
            "created_at": artifact.get("created_at"),
            "expires_at": artifact.get("expires_at"),
            "expired": artifact.get("expired"),
            "digest": artifact.get("digest"),
            "classification": policy["classification"],
            "reason": policy["reason"],
            "action": "REVIEW_FOR_LATER_DELETION",
        })

    targets.sort(key=lambda item: (item["run_id"], item["artifact_id"]))
    counts: dict[str, int] = {}
    for item in targets:
        classification = item["classification"]
        counts[classification] = counts.get(classification, 0) + 1

    return {
        "schema_version": "1.1.0",
        "mode": "INVENTORY_ONLY",
        "destructive_actions_performed": False,
        "visibility_change_performed": False,
        "input_sha256": input_sha256,
        "scope": {
            "workflow": ".github/workflows/daily-source-refresh.yml",
            "artifact_policy": "all legacy daily artifact surfaces, including permissive-but-nonminimal Aider outputs",
        },
        "target_count": len(targets),
        "target_count_by_classification": dict(sorted(counts.items())),
        "git_history": {
            "category": "SEPARATE_REVIEW_REQUIRED",
            "history_rewrite_performed": False,
        },
        "actions_artifacts": targets,
        "other_persisted_surfaces": {
            "release_assets": "NOT_SCANNED_BY_THIS_TOOL",
            "workflow_caches": "NOT_SCANNED_BY_THIS_TOOL",
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate AMI publicization cleanup artifact inventory")
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    raw = args.input.read_bytes()
    try:
        payload = json.loads(raw)
        manifest = build_purge_manifest(
            payload,
            input_sha256="sha256:" + hashlib.sha256(raw).hexdigest(),
        )
    except (json.JSONDecodeError, PurgeManifestError, OSError) as exc:
        print(f"PURGE_MANIFEST_FAILED: {type(exc).__name__}: {exc}")
        return 2
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
    print(json.dumps({
        "status": "PASS",
        "purge_target_count": len(manifest["actions_artifacts"]),
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
