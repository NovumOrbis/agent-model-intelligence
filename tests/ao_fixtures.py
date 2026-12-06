"""Synthetic authoritative-source fixtures for AUTO-ONBOARD-1 tests.

Everything here is authored test data in the exact shapes of the approved SDK
enumeration files. No third-party file content is copied.
"""

from __future__ import annotations

import copy
import hashlib
import json
from typing import Any, Iterable

from src.auto_onboard.license_evidence import normalized_license_digest
from src.auto_onboard.policy import historical_set_sha256
from src.auto_onboard.upstream import FixtureUpstreamClient, git_blob_sha

GRANT = (
    "Permission is hereby granted, free of charge, to any person obtaining a copy of this software, "
    "to deal in the Software without restriction.\n\nTHE SOFTWARE IS PROVIDED \"AS IS\".\n"
)


def license_text(year: int = 2023, holder: str = "Example Vendor, Inc.", grant: str = GRANT) -> str:
    return f"Copyright {year} {holder}\n\n{grant}"


def literal_module(symbol: str, ids: Iterable[str]) -> str:
    body = "".join(f'    "{value}",\n' for value in ids)
    return (
        "# File generated from an OpenAPI spec.\n\n"
        "from typing_extensions import Literal, TypeAlias\n\n"
        f'__all__ = ["{symbol}"]\n\n'
        f"{symbol}: TypeAlias = Literal[\n{body}]\n"
    )


def union_module(symbol: str, ids: Iterable[str]) -> str:
    body = "".join(f'        "{value}",\n' for value in ids)
    return (
        "from typing import Union\n"
        "from typing_extensions import Literal, TypeAlias\n\n"
        f'__all__ = ["{symbol}"]\n\n'
        f"{symbol}: TypeAlias = Union[\n    Literal[\n{body}    ],\n    str,\n]\n"
    )


class RepoBuilder:
    def __init__(self, *, repository_id: int, owner: str, name: str, license_spdx: str = "MIT", node_id: str = "R_test"):
        self.repository = {
            "repository_id": repository_id, "node_id": node_id, "owner": owner, "name": name,
            "archived": False, "license_spdx": license_spdx, "default_branch": "main",
        }
        self.commits: list[dict[str, Any]] = []
        self._counter = 0

    def commit(self, files: dict[str, str | None], *, parent: str | None | object = ...) -> str:
        self._counter += 1
        sha = hashlib.sha1(f"{self.repository['name']}-{self._counter}".encode()).hexdigest()
        if parent is ...:
            parent = self.commits[-1]["sha"] if self.commits else None
        self.commits.append({"sha": sha, "parent": parent, "files": dict(files)})
        return sha

    @property
    def head(self) -> str:
        return self.commits[-1]["sha"]

    def spec(self, *, head: str | None = None, tamper: Iterable[str] = (), repository: dict | None = None) -> dict:
        return {
            "repository": dict(self.repository, **(repository or {})),
            "branches": {"main": head or self.head},
            "commits": copy.deepcopy(self.commits),
            "tamper": list(tamper),
        }

    def client(self, **kwargs: Any) -> FixtureUpstreamClient:
        return FixtureUpstreamClient(self.spec(**kwargs))

    def file_at(self, commit: str, path: str) -> str | None:
        chain = []
        by_sha = {item["sha"]: item for item in self.commits}
        current: str | None = commit
        while current is not None:
            chain.append(by_sha[current])
            current = by_sha[current]["parent"]
        state: dict[str, str] = {}
        for item in reversed(chain):
            for path_name, text in item["files"].items():
                if text is None:
                    state.pop(path_name, None)
                else:
                    state[path_name] = text
        return state.get(path)

    def last_path_commit(self, commit: str, path: str) -> str:
        by_sha = {item["sha"]: item for item in self.commits}
        current: str | None = commit
        while current is not None:
            if path in by_sha[current]["files"]:
                return current
            current = by_sha[current]["parent"]
        raise AssertionError("path never touched")


def make_source_policy(
    repo: RepoBuilder,
    *,
    source_id: str,
    vendor_name: str,
    namespace: str,
    path: str,
    contract: str,
    symbol: str,
    baseline_commit: str,
    historical_ids: Iterable[str],
    holder: str = "Example Vendor, Inc.",
    max_new: int = 10,
    status: str = "ACTIVE",
) -> dict[str, Any]:
    license_value = repo.file_at(baseline_commit, "LICENSE")
    enumeration = repo.file_at(baseline_commit, path)
    assert license_value is not None and enumeration is not None
    normalized, removed = normalized_license_digest(license_value.encode(), holder)
    historical = sorted(set(historical_ids))
    return {
        "schema_version": "1.0.0",
        "policy_id": f"ami-source-policy-{source_id}",
        "policy_version": "1.0.0",
        "source_id": source_id,
        "status": status,
        "tier": "AUTHORITATIVE_IDENTITY",
        "vendor": {"name": vendor_name, "key_namespace": namespace},
        "repository": {
            "host": "github.com", "owner": repo.repository["owner"], "name": repo.repository["name"],
            "repository_id": repo.repository["repository_id"], "node_id": repo.repository["node_id"],
            "default_branch": "main",
        },
        "approved_path": {"path": path, "parser_contract": contract, "symbol": symbol,
                          "allowed_fields": ["model_id"], "max_bytes": 65536, "max_ids": 500},
        "identity": {
            "identity_scope": f"{namespace}-api-model-id", "id_grammar": "^[a-z0-9][a-z0-9._-]{0,127}$",
            "normalization": "NONE", "model_key_rule": "{key_namespace}/{model_id}",
            "seed_binding": "VENDOR_API_SURFACE_ID_EXACT_SAME_VENDOR", "stability_observations": 1,
            "max_new_ids_per_upstream_commit": max_new, "surface": {"surface_kind": "vendor_api", "surface": "api"},
        },
        "extracted_fact_classes": ["model_id", "vendor_identity", "vendor_api_surface_identity"],
        "never_extract": ["capabilities", "benchmark", "context_window", "pricing", "release_date",
                          "lifecycle", "open_weights", "family", "ranking", "recommendation", "routing"],
        "license_policy": {
            "license_id": repo.repository["license_spdx"], "repository_spdx": repo.repository["license_spdx"],
            "license_path": "LICENSE", "approved_license_blob_shas": [git_blob_sha(license_value.encode())],
            "equivalence": {"mode": "COPYRIGHT_LINE_ONLY", "copyright_holder": holder,
                            "copyright_line_count": removed, "normalized_text_sha256": normalized},
        },
        "rights": {"rights_ref": f"{source_id}-source-policy-v1", "classification": "PUBLIC_PERMISSIVE",
                   "allowed_surface_classes": ["model-metadata", "model-surface-metadata"],
                   "automatic_new_model_eligibility": True},
        "baseline": {
            "repository_commit": baseline_commit,
            "last_path_commit": repo.last_path_commit(baseline_commit, path),
            "approved_path_blob_sha": git_blob_sha(enumeration.encode()),
            "license_blob_sha": git_blob_sha(license_value.encode()),
            "historical_id_set": historical,
            "historical_id_set_sha256": historical_set_sha256(historical),
            "predecessor_paths": [],
        },
    }


OPENAI_PATH = "src/vendor/types/shared/chat_model.py"
ANTHROPIC_PATH = "src/vendor2/types/model.py"


def two_vendor_world(
    *,
    openai_baseline_ids: Iterable[str] = ("gpt-old", "gpt-seed", "gpt-catch"),
    anthropic_baseline_ids: Iterable[str] = ("claude-old", "claude-seed", "claude-catch"),
    openai_history_extra: Iterable[str] = ("gpt-removed-before-baseline",),
) -> dict[str, Any]:
    """Two synthetic vendors with a pre-baseline history and a pinned baseline."""

    openai = RepoBuilder(repository_id=5001, owner="vendor-openai", name="sdk-python", license_spdx="Apache-2.0", node_id="R_openai")
    openai.commit({"LICENSE": license_text(2024, "OpenAI"), OPENAI_PATH: literal_module("ChatModel", [*openai_history_extra, *openai_baseline_ids])})
    openai.commit({OPENAI_PATH: literal_module("ChatModel", list(openai_baseline_ids))})
    openai_baseline = openai.commit({"README.md": "baseline\n"})
    anthropic = RepoBuilder(repository_id=6001, owner="vendor-anthropic", name="sdk-python", license_spdx="MIT", node_id="R_anthropic")
    anthropic.commit({"LICENSE": license_text(2023, "Anthropic, PBC."), ANTHROPIC_PATH: union_module("Model", list(anthropic_baseline_ids))})
    anthropic_baseline = anthropic.head
    openai_policy = make_source_policy(
        openai, source_id="openai-python-sdk", vendor_name="OpenAI", namespace="openai", path=OPENAI_PATH,
        contract="python-typealias-literal/1", symbol="ChatModel", baseline_commit=openai_baseline,
        historical_ids=[*openai_history_extra, *openai_baseline_ids], holder="OpenAI",
    )
    anthropic_policy = make_source_policy(
        anthropic, source_id="anthropic-sdk-python", vendor_name="Anthropic", namespace="anthropic", path=ANTHROPIC_PATH,
        contract="python-typealias-union-literal-str/1", symbol="Model", baseline_commit=anthropic_baseline,
        historical_ids=list(anthropic_baseline_ids), holder="Anthropic, PBC.",
    )
    return {"openai": openai, "anthropic": anthropic, "openai_policy": openai_policy, "anthropic_policy": anthropic_policy}


def dumps(value: Any) -> str:
    return json.dumps(value, sort_keys=True)


def synthetic_bundle(
    world: dict[str, Any],
    *,
    catchup: dict[str, list[str]] | None = None,
    activation: dict[str, Any] | None = None,
    exceptions: list[dict[str, Any]] | None = None,
    predecessors: list[dict[str, Any]] | None = None,
    recovery: list[dict[str, Any]] | None = None,
):
    """A PolicyBundle over the synthetic two-vendor world (bypasses the Git loader)."""

    from pathlib import Path

    from src.auto_onboard.policy import PolicyBundle, canonical_sha256

    sources = {"openai-python-sdk": world["openai_policy"], "anthropic-sdk-python": world["anthropic_policy"]}
    catchup = catchup if catchup is not None else {"openai-python-sdk": ["gpt-catch"], "anthropic-sdk-python": ["claude-catch"]}
    catchup_doc = {
        "schema_version": "1.0.0", "policy_kind": "CATCHUP", "policy_id": "ami-catchup-v1", "status": "FROZEN",
        "decision": "HD_4=APPROVED_REVIEWED_CATCHUP_PLUS_FUTURE_AUTO",
        "baselines": {source_id: policy["baseline"]["repository_commit"] for source_id, policy in sources.items()},
        "entries": [{"source_policy_id": sources[source_id]["policy_id"], "official_id": value}
                    for source_id, values in catchup.items() for value in values],
    }
    activation_doc = {
        "schema_version": "1.0.0", "policy_kind": "ACTIVATION", "policy_id": "ami-auto-onboard-activation-v1",
        "bootstrap_generation": "ao1-gen-1", "genesis_authorized": True, "initial_trust_id": "trust-v3-test",
        "genesis_window_not_before": "2026-09-01T00:00:00Z", "genesis_window_not_after": "2026-12-31T23:59:59Z",
        "state_artifact_retention_days": 90, "state_search_window_days": 91, "state_run_scan_hard_cap": 400,
        **(activation or {}),
    }
    exceptions_doc = {"schema_version": "1.0.0", "policy_kind": "IDENTITY_EXCEPTIONS", "policy_id": "ami-identity-exceptions-v1",
                      "entries": exceptions or []}
    predecessors_doc = {"schema_version": "1.0.0", "policy_kind": "STATE_PREDECESSORS", "policy_id": "ami-state-predecessors-v1",
                        "purpose": "STATE_MIGRATION_ONLY", "predecessors": predecessors or []}
    recovery_doc = {"schema_version": "1.0.0", "policy_kind": "STATE_RECOVERY", "policy_id": "ami-state-recovery-v1",
                    "authorizations": recovery or []}
    documents = [*sources.values(), catchup_doc, activation_doc, exceptions_doc, predecessors_doc, recovery_doc]
    return PolicyBundle(
        root=Path("/synthetic"), sources=sources, catchup=catchup_doc, activation=activation_doc,
        exceptions=exceptions_doc, predecessors=predecessors_doc, recovery=recovery_doc, ratification={},
        digests={document["policy_id"]: canonical_sha256(document) for document in documents},
    )


def world_clients(world: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
    return {
        "openai-python-sdk": world["openai"].client(**kwargs.get("openai", {})),
        "anthropic-sdk-python": world["anthropic"].client(**kwargs.get("anthropic", {})),
    }
