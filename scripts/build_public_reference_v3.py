#!/usr/bin/env python3
"""Build AMI Public Reference V3 (AUTO-ONBOARD-1 producer entry point).

Modes:
  production  GitHub Actions only: main branch, schedule/workflow_dispatch, self
              trust check against reference/producer-trust-v3.json, trust-verified
              previous state from Actions artifacts, live read-only upstream.
  local       Read-only dry run (validation): live upstream, no Actions state; an
              optional local previous-state file is schema/digest verified only.

Policy is always the repository's Git-bound ``policy/`` tree and
``public/public-reference-v3-policy.json``; no argument can override them.
Outputs: <output-root>/{public,state,evidence,exceptions}/<single file>.
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from scripts.validate_public_rights_ratification import (  # noqa: E402
    load_ratification_dossier,
    validate_ratification_package,
)
from src.auto_onboard.continuity import LoadedArtifact, ScanResult  # noqa: E402
from src.auto_onboard.github_state import GitHubActionsClient, scan_previous_state  # noqa: E402
from src.auto_onboard.policy import load_policy_bundle  # noqa: E402
from src.auto_onboard.producer import (  # noqa: E402
    ProducerError,
    ProducerInputs,
    load_trust_manifest,
    produce,
    self_trust_check,
    write_outputs,
)
from src.auto_onboard.state import validate_state  # noqa: E402
from src.auto_onboard.upstream import GitHubUpstreamClient  # noqa: E402
from src.canonical_registry import load_canonical_registry  # noqa: E402
from src.contract_validation import strict_json_loads  # noqa: E402
from src.ingest.aider_polyglot import acquire_replay, load_fixture  # noqa: E402
from src.public_reference_v3 import build_seed_plan, load_v3_policy  # noqa: E402
from src.public_rights_projection import load_and_validate_projection  # noqa: E402

TRUST_MANIFEST_PATH = PROJECT_ROOT / "reference" / "producer-trust-v3.json"
V3_POLICY_PATH = PROJECT_ROOT / "public" / "public-reference-v3-policy.json"
WORKFLOW_FILE = "public-reference-v3.yml"
ALLOWED_EVENTS = frozenset({"schedule", "workflow_dispatch"})


def _now(value: str | None) -> datetime:
    if value:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
    return datetime.now(timezone.utc).replace(microsecond=0)


def _iso(value: datetime) -> str:
    return value.strftime("%Y-%m-%dT%H:%M:%SZ")


def _production_env(manifest: dict) -> dict:
    env = os.environ
    if env.get("GITHUB_ACTIONS") != "true":
        raise ProducerError("PRODUCTION_REQUIRES_GITHUB_ACTIONS")
    if env.get("GITHUB_REPOSITORY") != manifest["repository"]:
        raise ProducerError("PRODUCTION_REPOSITORY_MISMATCH")
    if env.get("GITHUB_REF") != "refs/heads/main":
        raise ProducerError("PRODUCTION_REQUIRES_MAIN")
    if env.get("GITHUB_EVENT_NAME") not in ALLOWED_EVENTS:
        raise ProducerError("PRODUCTION_EVENT_NOT_ALLOWED")
    if not env.get("GITHUB_TOKEN"):
        raise ProducerError("PRODUCTION_TOKEN_MISSING")
    return {
        "run_id": int(env["GITHUB_RUN_ID"]),
        "run_attempt": int(env.get("GITHUB_RUN_ATTEMPT", "1")),
        "event": env["GITHUB_EVENT_NAME"],
        "head_sha": env["GITHUB_SHA"],
    }


def build_inputs(args: argparse.Namespace) -> ProducerInputs:
    bundle = load_policy_bundle()
    manifest = load_trust_manifest(TRUST_MANIFEST_PATH)
    v3 = load_v3_policy(V3_POLICY_PATH)
    scope = v3["seed_scope"]
    registry_root = PROJECT_ROOT / scope["model_registry_root"]
    provenance_root = PROJECT_ROOT / scope["canonical_provenance_root"]
    projection_manifest = PROJECT_ROOT / scope["projection_manifest"]
    dossier_path = PROJECT_ROOT / scope["ratification_dossier"]
    validate_ratification_package(
        model_registry_root=registry_root, canonical_provenance_root=provenance_root,
        projection_manifest=projection_manifest, ratification_dossier=dossier_path,
    )
    registry = load_canonical_registry(registry_root, provenance_root)
    grants = load_and_validate_projection(projection_manifest, registry.provenance, require_nonempty=True)
    blocked = load_ratification_dossier(dossier_path)["blocked_provenance_refs"]
    seed_plan = build_seed_plan(model_records=registry.model_records, canonical_provenance=registry.provenance,
                                grants=grants, blocked_refs=blocked, policy=v3)
    now = _now(args.now if args.mode == "local" else None)
    token = os.environ.get("GITHUB_TOKEN")
    clients = {source_id: GitHubUpstreamClient(token) for source_id in bundle.sources}
    fetched_at = args.fetched_at or _iso(now)
    if args.mode == "production":
        run = _production_env(manifest)
        workflow_blob = self_trust_check(PROJECT_ROOT, manifest)
        owner, repo = manifest["repository"].split("/")
        scan = scan_previous_state(
            GitHubActionsClient(owner, repo, token), manifest=manifest, predecessors=bundle.predecessors,
            activation=bundle.activation, repository=manifest["repository"], workflow_file=WORKFLOW_FILE,
            now=now, current_run_id=run["run_id"],
        )
        producer = {"repository": manifest["repository"], "trust_id": manifest["trust_id"],
                    "workflow_blob_sha": workflow_blob, **run}

        def aider_source():
            return acquire_replay(fetched_at=fetched_at)
    else:
        producer = {"repository": manifest["repository"], "run_id": 0, "run_attempt": 0, "event": "local",
                    "head_sha": "local", "trust_id": manifest["trust_id"], "workflow_blob_sha": "local"}
        scan = ScanResult()
        if args.previous_state:
            payload = strict_json_loads(Path(args.previous_state).read_text(encoding="utf-8"))
            validate_state(payload)
            previous = payload["producer"]
            scan = ScanResult(states=(LoadedArtifact(previous["run_id"], previous["head_sha"], previous["trust_id"],
                                                     _iso(now), payload),), prior_trusted_success=True)
        if args.aider_fixture_dir:
            fixture_dir = Path(args.aider_fixture_dir).resolve()

            def aider_source():
                return load_fixture(fixture_dir, fetched_at=fetched_at)
        else:
            def aider_source():
                return acquire_replay(fetched_at=fetched_at)
    return ProducerInputs(
        bundle=bundle, seed_registry=registry, seed_model_record_paths=sorted((registry_root / "model_records").glob("*.json")),
        seed_plan=seed_plan, clients=clients, scan=scan, aider_source=aider_source, trust_id=manifest["trust_id"],
        producer=producer, now=now, fetched_at=fetched_at, generated_at=args.generated_at or fetched_at,
    )


def _emit_failure(output_root: Path, code: str) -> None:
    """Best effort: every failed run leaves a rights-safe exceptions artifact for alerting."""

    from src.auto_onboard.exceptions import build_exceptions, render_summary
    from src.auto_onboard.guard import DurableOutputGuard

    env = os.environ
    head = env.get("GITHUB_SHA", "local")
    run = {
        "run_id": int(env.get("GITHUB_RUN_ID", "0") or 0),
        "head_sha": head if len(head) == 40 else "local",
        "event": env.get("GITHUB_EVENT_NAME", "local") if env.get("GITHUB_EVENT_NAME", "local").replace("_", "").isalpha() else "local",
    }
    safe_code = "".join(character for character in code if character.isalnum() or character in "_:=,.-")[:200]
    try:
        document = build_exceptions(run=run, continuity="PRODUCER_FAILED", continuity_reason=safe_code,
                                    digest={"unresolved_aider_label_count": 0, "pending_discovery_count": 0,
                                            "withheld_dynamic_identity_count": 0, "deferred_historical_count": 0})
        directory = output_root / "exceptions"
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / "onboarding-exceptions.json"
        if not target.exists():
            DurableOutputGuard().write_json(target, document, indent=2)
        if env.get("GITHUB_STEP_SUMMARY"):
            DurableOutputGuard().write_text(Path(env["GITHUB_STEP_SUMMARY"]), render_summary(document, public=None), append=True)
    except Exception:  # noqa: BLE001 - alerting is best effort; the job still fails
        pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--mode", required=True, choices=("production", "local"))
    parser.add_argument("--output-root", required=True, type=Path)
    parser.add_argument("--fetched-at", default=None)
    parser.add_argument("--generated-at", default=None)
    parser.add_argument("--previous-state", default=None, help="local mode only")
    parser.add_argument("--aider-fixture-dir", default=None, help="local mode only")
    parser.add_argument("--now", default=None, help="local mode only")
    args = parser.parse_args(argv)
    if args.mode == "production" and (args.previous_state or args.aider_fixture_dir or args.now):
        print("V3_PRODUCER_FAILED: LOCAL_OPTIONS_IN_PRODUCTION", file=sys.stderr)
        return 2
    try:
        inputs = build_inputs(args)
        result = produce(inputs)
        summary_path = Path(os.environ["GITHUB_STEP_SUMMARY"]) if os.environ.get("GITHUB_STEP_SUMMARY") else None
        write_outputs(result, args.output_root.resolve(), step_summary=summary_path)
    except ProducerError as exc:
        print(f"V3_PRODUCER_FAILED: {exc.code}", file=sys.stderr)
        _emit_failure(args.output_root.resolve(), exc.code)
        return 2
    except Exception as exc:  # never echo upstream-derived messages
        code = getattr(exc, "code", None)
        label = f"{type(exc).__name__}{':' + code if isinstance(code, str) else ''}"
        print(f"V3_PRODUCER_FAILED: {label}", file=sys.stderr)
        _emit_failure(args.output_root.resolve(), label)
        return 2
    print(f"V3_PRODUCER_RESULT: continuity={result.continuity} exit={result.exit_code} outputs={','.join(sorted(result.texts))}")
    return result.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
