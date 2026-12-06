"""Git-bound AUTO-ONBOARD-1 policy loading.

Policy is loaded only from the checked-out repository's ``policy/`` tree. Every
policy document must validate against its schema and match the content digest
recorded in the ratification record. Runtime inputs (state artifacts, upstream
data, CLI output directories) can never supply, extend or override policy.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping

from src.contract_validation import LocalSchemaValidator, strict_json_dumps, strict_json_loads

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_POLICY_ROOT = PROJECT_ROOT / "policy"
RATIFICATION_PATH = "ratification/source-policy-ratification-v1.json"
SOURCE_POLICY_PATHS = (
    "sources/openai-python-sdk.json",
    "sources/anthropic-sdk-python.json",
)
CATCHUP_PATH = "catchup-v1.json"
ACTIVATION_PATH = "activation-v1.json"
EXCEPTIONS_PATH = "identity-exceptions-v1.json"
PREDECESSORS_PATH = "state-predecessors-v1.json"
RECOVERY_PATH = "state-recovery-v1.json"
RATIFIED_PATHS = (*SOURCE_POLICY_PATHS, CATCHUP_PATH, ACTIVATION_PATH, EXCEPTIONS_PATH, PREDECESSORS_PATH, RECOVERY_PATH)
EXPECTED_FILES = frozenset((*RATIFIED_PATHS, RATIFICATION_PATH))


class PolicyError(ValueError):
    """Git-bound policy is missing, malformed, unratified, or out of scope."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}{': ' + detail if detail else ''}")
        self.code = code


def canonical_sha256(value: Any) -> str:
    encoded = strict_json_dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def historical_set_sha256(values: list[str]) -> str:
    encoded = strict_json_dumps(sorted(values), separators=(",", ":")).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True)
class PolicyBundle:
    root: Path
    sources: Mapping[str, Mapping[str, Any]]
    catchup: Mapping[str, Any]
    activation: Mapping[str, Any]
    exceptions: Mapping[str, Any]
    predecessors: Mapping[str, Any]
    recovery: Mapping[str, Any]
    ratification: Mapping[str, Any]
    digests: Mapping[str, str] = field(default_factory=dict)

    def catchup_ids(self, source_policy_id: str) -> frozenset[str]:
        return frozenset(
            entry["official_id"] for entry in self.catchup["entries"] if entry["source_policy_id"] == source_policy_id
        )

    def exception_for(self, source_policy_id: str, official_id: str) -> Mapping[str, Any] | None:
        for entry in self.exceptions["entries"]:
            if entry["source_policy_id"] == source_policy_id and entry["official_id"] == official_id:
                return entry
        return None


def _forbidden_runtime_roots() -> list[Path]:
    roots = [Path(tempfile.gettempdir()).resolve()]
    runner_temp = os.environ.get("RUNNER_TEMP")
    if runner_temp:
        roots.append(Path(runner_temp).resolve())
    return roots


def _validate_root(root: Path, *, allow_temporary_root: bool) -> Path:
    if not root.is_absolute():
        raise PolicyError("POLICY_ROOT_NOT_ABSOLUTE")
    if root.is_symlink() or not root.is_dir():
        raise PolicyError("POLICY_ROOT_INVALID")
    resolved = root.resolve()
    if not allow_temporary_root:
        for forbidden in _forbidden_runtime_roots():
            if resolved == forbidden or forbidden in resolved.parents:
                raise PolicyError("POLICY_ROOT_IS_RUNTIME_LOCATION")
    return resolved


def _read(root: Path, relative: str) -> Any:
    path = root / relative
    if path.is_symlink() or not path.is_file():
        raise PolicyError("POLICY_FILE_MISSING", relative)
    if root not in path.resolve().parents:
        raise PolicyError("POLICY_FILE_ESCAPES_ROOT", relative)
    try:
        return strict_json_loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        raise PolicyError("POLICY_FILE_MALFORMED", relative) from None


def _schema(validator: LocalSchemaValidator, value: Any, schema: str, relative: str) -> None:
    findings = validator.validate(value, schema)
    if findings:
        raise PolicyError("POLICY_SCHEMA_INVALID", f"{relative}: {findings[0].format()}")


def _enumerate_files(root: Path) -> set[str]:
    found: set[str] = set()
    for path in root.rglob("*"):
        if path.is_symlink():
            raise PolicyError("POLICY_SYMLINK_FORBIDDEN")
        if path.is_file():
            found.add(path.relative_to(root).as_posix())
    return found


def _check_source(policy: Mapping[str, Any], relative: str) -> None:
    source_id = policy["source_id"]
    if policy["policy_id"] != f"ami-source-policy-{source_id}":
        raise PolicyError("SOURCE_POLICY_ID_MISMATCH", relative)
    if Path(relative).stem != source_id:
        raise PolicyError("SOURCE_POLICY_PATH_MISMATCH", relative)
    license_policy = policy["license_policy"]
    if license_policy["license_id"] != license_policy["repository_spdx"]:
        raise PolicyError("SOURCE_LICENSE_CLASSIFICATION_MISMATCH", relative)
    if policy["baseline"]["license_blob_sha"] not in license_policy["approved_license_blob_shas"]:
        raise PolicyError("SOURCE_BASELINE_LICENSE_NOT_APPROVED", relative)
    historical = policy["baseline"]["historical_id_set"]
    if historical != sorted(historical):
        raise PolicyError("SOURCE_HISTORICAL_SET_NOT_SORTED", relative)
    if historical_set_sha256(historical) != policy["baseline"]["historical_id_set_sha256"]:
        raise PolicyError("SOURCE_HISTORICAL_SET_DIGEST_MISMATCH", relative)
    if sorted(policy["extracted_fact_classes"]) != ["model_id", "vendor_api_surface_identity", "vendor_identity"]:
        raise PolicyError("SOURCE_FACT_SCOPE_EXPANDED", relative)
    if sorted(policy["rights"]["allowed_surface_classes"]) != ["model-metadata", "model-surface-metadata"]:
        raise PolicyError("SOURCE_SURFACE_SCOPE_EXPANDED", relative)


def _parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def load_policy_bundle(policy_root: Path | None = None, *, allow_temporary_root: bool = False) -> PolicyBundle:
    """Load and fully validate the Git-bound policy tree.

    ``allow_temporary_root`` exists only for unit tests that construct policy
    trees on disk; the production entry point never passes it.
    """

    root = _validate_root(policy_root or DEFAULT_POLICY_ROOT, allow_temporary_root=allow_temporary_root)
    present = _enumerate_files(root)
    if present != EXPECTED_FILES:
        raise PolicyError(
            "POLICY_TREE_NOT_EXACT",
            f"missing={sorted(EXPECTED_FILES - present)} unexpected={sorted(present - EXPECTED_FILES)}",
        )
    validator = LocalSchemaValidator()

    ratification = _read(root, RATIFICATION_PATH)
    _schema(validator, ratification, "auto_onboard_policy.schema.json", RATIFICATION_PATH)
    if ratification.get("policy_kind") != "RATIFICATION":
        raise PolicyError("RATIFICATION_KIND_MISMATCH")
    ratified = {entry["path"]: entry for entry in ratification["policies"]}
    if set(ratified) != {f"policy/{path}" for path in RATIFIED_PATHS}:
        raise PolicyError("RATIFICATION_SCOPE_MISMATCH")

    documents: dict[str, Any] = {}
    digests: dict[str, str] = {}
    for relative in RATIFIED_PATHS:
        value = _read(root, relative)
        schema = "source_policy.schema.json" if relative.startswith("sources/") else "auto_onboard_policy.schema.json"
        _schema(validator, value, schema, relative)
        digest = canonical_sha256(value)
        entry = ratified[f"policy/{relative}"]
        if entry["policy_sha256"] != digest:
            raise PolicyError("POLICY_DIGEST_MISMATCH", relative)
        if entry["policy_id"] != value.get("policy_id"):
            raise PolicyError("RATIFICATION_POLICY_ID_MISMATCH", relative)
        documents[relative] = value
        digests[value["policy_id"]] = digest

    sources: dict[str, Mapping[str, Any]] = {}
    scopes: set[str] = set()
    for relative in SOURCE_POLICY_PATHS:
        policy = documents[relative]
        _check_source(policy, relative)
        if policy["source_id"] in sources:
            raise PolicyError("SOURCE_POLICY_DUPLICATE", relative)
        if policy["identity"]["identity_scope"] in scopes:
            raise PolicyError("SOURCE_SCOPE_DUPLICATE", relative)
        scopes.add(policy["identity"]["identity_scope"])
        sources[policy["source_id"]] = policy

    expected_kinds = {
        CATCHUP_PATH: "CATCHUP",
        ACTIVATION_PATH: "ACTIVATION",
        EXCEPTIONS_PATH: "IDENTITY_EXCEPTIONS",
        PREDECESSORS_PATH: "STATE_PREDECESSORS",
        RECOVERY_PATH: "STATE_RECOVERY",
    }
    for relative, kind in expected_kinds.items():
        if documents[relative].get("policy_kind") != kind:
            raise PolicyError("POLICY_KIND_MISMATCH", relative)

    by_policy_id = {policy["policy_id"]: policy for policy in sources.values()}
    catchup = documents[CATCHUP_PATH]
    if set(catchup["baselines"]) != set(sources):
        raise PolicyError("CATCHUP_BASELINE_SCOPE_MISMATCH")
    for source_id, commit in catchup["baselines"].items():
        if sources[source_id]["baseline"]["repository_commit"] != commit:
            raise PolicyError("CATCHUP_BASELINE_MISMATCH", source_id)
    for entry in catchup["entries"]:
        policy = by_policy_id.get(entry["source_policy_id"])
        if policy is None:
            raise PolicyError("CATCHUP_UNKNOWN_SOURCE")
        if entry["official_id"] not in set(policy["baseline"]["historical_id_set"]):
            raise PolicyError("CATCHUP_ID_NOT_HISTORICAL")

    exceptions = documents[EXCEPTIONS_PATH]
    for entry in exceptions["entries"]:
        if entry["source_policy_id"] not in by_policy_id:
            raise PolicyError("EXCEPTION_UNKNOWN_SOURCE")
        if (entry["action"] == "BIND_TO_EXISTING_KEY") != ("target_model_key" in entry):
            raise PolicyError("EXCEPTION_TARGET_INVALID")

    activation = documents[ACTIVATION_PATH]
    if _parse_time(activation["genesis_window_not_before"]) >= _parse_time(activation["genesis_window_not_after"]):
        raise PolicyError("ACTIVATION_WINDOW_INVALID")

    return PolicyBundle(
        root=root,
        sources=sources,
        catchup=catchup,
        activation=activation,
        exceptions=exceptions,
        predecessors=documents[PREDECESSORS_PATH],
        recovery=documents[RECOVERY_PATH],
        ratification=ratification,
        digests=digests,
    )
