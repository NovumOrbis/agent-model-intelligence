"""Offline JSON-Schema subset validation and frozen-contract linting.

The package intentionally has no third-party runtime dependency. It implements the
small, explicit JSON-Schema 2020-12 vocabulary used by the checked-in schemas and
resolves only local references. That keeps validation deterministic and makes an
accidental network lookup impossible.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from datetime import date, datetime
from importlib import resources
from pathlib import Path
from typing import Any, Iterable


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCHEMA_PACKAGE = "schemas"
SCHEMA_ROOT = resources.files(SCHEMA_PACKAGE)
FIXTURE_ROOT = PROJECT_ROOT / "fixtures" / "schema"

CANONICAL_SCHEMAS = {
    "ModelRecord": "model_record.schema.json",
    "SurfaceEntry": "surface_entry.schema.json",
    "Observation": "observation.schema.json",
    "BenchmarkSemantics": "benchmark_semantics.schema.json",
    "MappingRule": "mapping_rule.schema.json",
    "CapabilityEvidence": "capability_evidence.schema.json",
    "Conflict": "conflict.schema.json",
    "UnresolvedIdentity": "unresolved_identity.schema.json",
    "WeightRecord": "weight_record.schema.json",
    "PendingEvidence": "pending_evidence.schema.json",
}

SUPPORTING_SCHEMAS = {
    "AgentStack": "agent_stack.schema.json",
    "SnapshotManifest": "snapshot_manifest.schema.json",
    "ChannelPointer": "channel_pointer.schema.json",
    "Provenance": "provenance.schema.json",
}

ALL_SCHEMAS = {**CANONICAL_SCHEMAS, **SUPPORTING_SCHEMAS}


@dataclass(frozen=True)
class Finding:
    path: str
    code: str
    message: str

    def format(self) -> str:
        return f"{self.path}: {self.code}: {self.message}"


@dataclass(frozen=True)
class PendingCanonicalization:
    """Deterministic PendingEvidence records after duplicate/collision review."""

    records: tuple[dict[str, Any], ...]
    collisions: tuple[str, ...]


def _reject_nonfinite_json_constant(value: str) -> float:
    raise ValueError(f"non-finite JSON constant is not allowed: {value}")


def _parse_finite_json_float(value: str) -> float:
    parsed = float(value)
    if not math.isfinite(parsed):
        raise ValueError(f"JSON number is non-finite after parsing: {value}")
    return parsed


def strict_json_loads(value: str | bytes, **kwargs: Any) -> Any:
    """Load JSON while rejecting non-standard constants and float overflow."""

    options = dict(kwargs)
    options["parse_constant"] = _reject_nonfinite_json_constant
    options["parse_float"] = _parse_finite_json_float
    return json.loads(value, **options)


def strict_json_load(handle: Any, **kwargs: Any) -> Any:
    """Load JSON from a text or binary file-like object under JSON-3 policy."""

    return strict_json_loads(handle.read(), **kwargs)


def strict_json_dumps(value: Any, **kwargs: Any) -> str:
    """Serialize JSON with the existing options and a non-finite firewall."""

    options = dict(kwargs)
    options["allow_nan"] = False
    return json.dumps(value, **options)


def strict_json_dump(value: Any, handle: Any, **kwargs: Any) -> None:
    """Write JSON with the shared non-finite serialization policy."""

    handle.write(strict_json_dumps(value, **kwargs))


def finite_numeric_findings(value: Any, path: str = "$") -> list[Finding]:
    """Find non-finite floats recursively without converting arbitrary integers."""

    findings: list[Finding] = []
    if isinstance(value, bool):
        return findings
    if isinstance(value, float):
        if not math.isfinite(value):
            findings.append(Finding(path, "NONFINITE_NUMBER", "numeric values must be finite"))
        return findings
    if isinstance(value, dict):
        for key, child in value.items():
            findings.extend(finite_numeric_findings(child, f"{path}.{key}"))
    elif isinstance(value, (list, tuple)):
        for index, child in enumerate(value):
            findings.extend(finite_numeric_findings(child, f"{path}[{index}]"))
    return findings


def stable_json(value: Any) -> str:
    """Canonical compact JSON used for identities and digests across AMI.

    The exact options (``ensure_ascii=False``, sorted keys, compact
    separators, non-finite firewall) are part of every digest computed with
    it; changing them changes snapshot and observation identities.
    """

    return strict_json_dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


_stable_json = stable_json


def canonicalize_pending_evidence(
    pending_evidence: Iterable[dict[str, Any]],
) -> PendingCanonicalization:
    """Apply the shared PendingEvidence identity and duplicate policy."""

    grouped: dict[str, dict[str, list[dict[str, Any]]]] = {}
    invalid_identity: list[dict[str, Any]] = []
    for pending in pending_evidence:
        pending_id = pending.get("pending_id")
        if not isinstance(pending_id, str):
            invalid_identity.append(pending)
            continue
        semantic = _stable_json({key: value for key, value in pending.items() if key != "fetched_at"})
        grouped.setdefault(pending_id, {}).setdefault(semantic, []).append(pending)

    canonical = list(invalid_identity)
    collisions: list[str] = []
    for pending_id in sorted(grouped):
        semantic_groups = grouped[pending_id]
        if len(semantic_groups) > 1:
            collisions.append(pending_id)
            continue
        representatives = next(iter(semantic_groups.values()))
        canonical.append(min(representatives, key=_stable_json))

    canonical.sort(key=lambda item: (item.get("pending_id", ""), _stable_json(item)))
    return PendingCanonicalization(tuple(canonical), tuple(collisions))


class SchemaError(Exception):
    """Raised for malformed local schemas or unresolved local references."""


class InstanceValidationError(Exception):
    """Raised internally for one deterministic validation failure."""

    def __init__(self, path: str, message: str):
        self.path = path
        self.message = message
        super().__init__(f"{path}: {message}")


class LocalSchemaValidator:
    """A deliberately small, offline validator for the checked-in schema vocabulary."""

    def __init__(self, schema_root: Path | None = None):
        # The default is package-resource based so an installed wheel is
        # independent of both the repository root and the current directory.
        self.schema_root = (schema_root or SCHEMA_ROOT)
        if isinstance(self.schema_root, Path):
            self.schema_root = self.schema_root.resolve()
        self._cache: dict[str, Any] = {}

    def _schema_resource(self, schema_name: str):
        candidate = Path(schema_name)
        if candidate.is_absolute() or candidate.name != schema_name or schema_name in {".", ".."}:
            raise SchemaError(f"schema escapes schema root: {schema_name}")
        if isinstance(self.schema_root, Path):
            path = (self.schema_root / schema_name).resolve()
            if self.schema_root not in path.parents:
                raise SchemaError(f"schema escapes schema root: {schema_name}")
            return path
        return self.schema_root.joinpath(schema_name)

    def load_schema(self, schema_name: str) -> tuple[Any, Any]:
        resource = self._schema_resource(schema_name)
        if schema_name not in self._cache:
            try:
                with resource.open(encoding="utf-8") as handle:
                    self._cache[schema_name] = strict_json_load(handle)
            except FileNotFoundError as exc:
                raise SchemaError(f"schema not found: {schema_name}") from exc
            except (json.JSONDecodeError, ValueError) as exc:
                raise SchemaError(f"schema is not valid JSON: {schema_name}: {exc}") from exc
        return resource, self._cache[schema_name]

    def validate(self, instance: Any, schema_name: str) -> list[Finding]:
        path, schema = self.load_schema(schema_name)
        finite_findings = finite_numeric_findings(instance)
        if finite_findings:
            return finite_findings
        try:
            self._validate(instance, schema, "$", path)
        except InstanceValidationError as exc:
            return [Finding(exc.path, "SCHEMA", exc.message)]
        return []

    def assert_local_references(self) -> None:
        """Resolve every `$ref` in every local schema without network access."""
        if isinstance(self.schema_root, Path):
            schema_names = (path.name for path in self.schema_root.glob("*.schema.json"))
        else:
            schema_names = (
                path.name
                for path in self.schema_root.iterdir()
                if path.name.endswith(".schema.json")
            )
        for schema_name in sorted(schema_names):
            resource, schema = self.load_schema(schema_name)
            self._check_references(schema, resource, "$" )

    def _resolve_ref(self, ref: str, current_resource: Any) -> tuple[Any, Any]:
        if ref.startswith("http://") or ref.startswith("https://"):
            raise SchemaError(f"network reference is forbidden: {ref}")
        document, _, fragment = ref.partition("#")
        if document:
            target_name = Path(document).name
            if Path(document).is_absolute() or target_name != document:
                raise SchemaError(f"reference escapes schema root: {ref}")
            target_resource, target = self.load_schema(target_name)
        else:
            target_resource = current_resource
            target_name = Path(str(current_resource)).name
            target = self._cache.get(target_name)
            if target is None:
                _, target = self.load_schema(target_name)
        if not fragment:
            return target_resource, target
        if not fragment.startswith("/"):
            raise SchemaError(f"unsupported schema fragment: {ref}")
        value = target
        for token in fragment.lstrip("/").split("/"):
            token = token.replace("~1", "/").replace("~0", "~")
            if not isinstance(value, dict) or token not in value:
                raise SchemaError(f"unresolved schema fragment: {ref}")
            value = value[token]
        return target_resource, value

    def _check_references(self, schema: Any, current_resource: Any, path: str) -> None:
        if isinstance(schema, dict):
            if "$ref" in schema:
                target_resource, target = self._resolve_ref(schema["$ref"], current_resource)
                self._check_references(target, target_resource, f"{path}.$ref")
            for key, value in schema.items():
                if key != "$ref":
                    self._check_references(value, current_resource, f"{path}.{key}")
        elif isinstance(schema, list):
            for index, value in enumerate(schema):
                self._check_references(value, current_resource, f"{path}[{index}]")

    def _validate(self, instance: Any, schema: Any, path: str, current_resource: Any) -> None:
        if not isinstance(schema, dict):
            raise SchemaError(f"schema at {path} is not an object")

        if "$ref" in schema:
            target_resource, target = self._resolve_ref(schema["$ref"], current_resource)
            self._validate(instance, target, path, target_resource)
            sibling_schema = {key: value for key, value in schema.items() if key != "$ref"}
            if sibling_schema:
                self._validate(instance, sibling_schema, path, current_resource)
            return

        if "allOf" in schema:
            for subschema in schema["allOf"]:
                self._validate(instance, subschema, path, current_resource)
        if "anyOf" in schema:
            errors = []
            for subschema in schema["anyOf"]:
                try:
                    self._validate(instance, subschema, path, current_resource)
                    break
                except InstanceValidationError as exc:
                    errors.append(exc.message)
            else:
                raise InstanceValidationError(path, "does not satisfy anyOf branches")
        if "oneOf" in schema:
            successes = 0
            for subschema in schema["oneOf"]:
                try:
                    self._validate(instance, subschema, path, current_resource)
                    successes += 1
                except InstanceValidationError:
                    pass
            if successes != 1:
                raise InstanceValidationError(path, f"matches {successes} oneOf branches; expected exactly one")
        if "not" in schema:
            try:
                self._validate(instance, schema["not"], path, current_resource)
            except InstanceValidationError:
                pass
            else:
                raise InstanceValidationError(path, "matches a forbidden schema")

        if "type" in schema and not self._matches_type(instance, schema["type"]):
            raise InstanceValidationError(path, f"expected type {schema['type']}")
        if "const" in schema and instance != schema["const"]:
            raise InstanceValidationError(path, f"must equal {schema['const']!r}")
        if "enum" in schema and instance not in schema["enum"]:
            raise InstanceValidationError(path, f"must be one of {schema['enum']!r}")

        if isinstance(instance, dict):
            required = schema.get("required", [])
            for key in required:
                if key not in instance:
                    raise InstanceValidationError(path, f"missing required property {key!r}")
            properties = schema.get("properties", {})
            additional = schema.get("additionalProperties", True)
            for key, value in instance.items():
                child_path = f"{path}.{key}"
                if key in properties:
                    self._validate(value, properties[key], child_path, current_resource)
                elif additional is False:
                    raise InstanceValidationError(child_path, "undocumented property")
                elif isinstance(additional, dict):
                    self._validate(value, additional, child_path, current_resource)
            if "minProperties" in schema and len(instance) < schema["minProperties"]:
                raise InstanceValidationError(path, "has fewer properties than minProperties")
            if "maxProperties" in schema and len(instance) > schema["maxProperties"]:
                raise InstanceValidationError(path, "has more properties than maxProperties")

        if isinstance(instance, list):
            if "minItems" in schema and len(instance) < schema["minItems"]:
                raise InstanceValidationError(path, "has fewer items than minItems")
            if "maxItems" in schema and len(instance) > schema["maxItems"]:
                raise InstanceValidationError(path, "has more items than maxItems")
            if schema.get("uniqueItems") and len({json.dumps(item, sort_keys=True) for item in instance}) != len(instance):
                raise InstanceValidationError(path, "items must be unique")
            if "items" in schema:
                for index, value in enumerate(instance):
                    self._validate(value, schema["items"], f"{path}[{index}]", current_resource)

        if isinstance(instance, str):
            if "minLength" in schema and len(instance) < schema["minLength"]:
                raise InstanceValidationError(path, "is shorter than minLength")
            if "maxLength" in schema and len(instance) > schema["maxLength"]:
                raise InstanceValidationError(path, "is longer than maxLength")
            if "pattern" in schema and re.search(schema["pattern"], instance) is None:
                raise InstanceValidationError(path, f"does not match pattern {schema['pattern']!r}")
            if "format" in schema:
                self._validate_format(instance, schema["format"], path)

        if self._is_number(instance):
            if "minimum" in schema and instance < schema["minimum"]:
                raise InstanceValidationError(path, "is below minimum")
            if "maximum" in schema and instance > schema["maximum"]:
                raise InstanceValidationError(path, "is above maximum")

        if "if" in schema:
            try:
                self._validate(instance, schema["if"], path, current_resource)
            except InstanceValidationError:
                branch = schema.get("else")
            else:
                branch = schema.get("then")
            if branch is not None:
                self._validate(instance, branch, path, current_resource)

    @staticmethod
    def _is_number(value: Any) -> bool:
        if isinstance(value, bool):
            return False
        if isinstance(value, int):
            return True
        return isinstance(value, float) and math.isfinite(value)

    @classmethod
    def _matches_type(cls, value: Any, expected: Any) -> bool:
        expected_types = expected if isinstance(expected, list) else [expected]
        for type_name in expected_types:
            if type_name == "object" and isinstance(value, dict):
                return True
            if type_name == "array" and isinstance(value, list):
                return True
            if type_name == "string" and isinstance(value, str):
                return True
            if type_name == "number" and cls._is_number(value):
                return True
            if type_name == "integer" and isinstance(value, int) and not isinstance(value, bool):
                return True
            if type_name == "boolean" and isinstance(value, bool):
                return True
            if type_name == "null" and value is None:
                return True
        return False

    @staticmethod
    def _validate_format(value: str, format_name: str, path: str) -> None:
        try:
            if format_name == "date":
                date.fromisoformat(value)
            elif format_name == "date-time":
                parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
                if parsed.tzinfo is None:
                    raise ValueError("date-time must include a timezone")
        except ValueError as exc:
            raise InstanceValidationError(path, f"invalid {format_name} format") from exc


PROHIBITED_FIELDS = frozenset(
    {
        "model_score",
        "overall",
        "tier_label",
        "capability_notes",
        "rankings",
        "composite_rank",
        "composite_score",
        "universal_score",
        "universal_rank",
        "rank",
        "ranking",
        "recommended_primary",
        "task_fit_score",
        "score_100",
        "skill_output",
        "staleness_threshold",
        "stale_after_days",
        "access_surfaces",
        "not_found",
        "open_weight_models",
    }
)
JOIN_FIELD_NAMES = frozenset({"join_key", "join_by", "join_on", "authoritative_join"})
DISPLAY_JOIN_VALUES = frozenset({"display_name", "label", "product_label", "name"})


def lint_prohibited_fields(value: Any) -> list[Finding]:
    """Find legacy/prohibited semantics before schema validation or publication."""

    findings: list[Finding] = []

    def walk(node: Any, path: str) -> None:
        if isinstance(node, dict):
            for key, child in node.items():
                child_path = f"{path}.{key}"
                normalized = key.lower()
                if normalized in PROHIBITED_FIELDS:
                    findings.append(Finding(child_path, "PROHIBITED_FIELD", f"{key!r} is not canonical V0 semantics"))
                if "composite" in normalized and ("rank" in normalized or "score" in normalized):
                    findings.append(Finding(child_path, "PROHIBITED_COMPOSITE", "composite ranks/scores are not canonical V0 semantics"))
                if normalized == "key":
                    findings.append(Finding(child_path, "LEGACY_IDENTITY", "legacy single-string key must become model_key"))
                if normalized in JOIN_FIELD_NAMES:
                    values = child if isinstance(child, list) else [child]
                    if any(isinstance(item, str) and item.lower() in DISPLAY_JOIN_VALUES for item in values):
                        findings.append(Finding(child_path, "DISPLAY_JOIN", "display labels/names cannot be authoritative join keys"))
                if normalized in {"skill", "skill_result", "skill_local_output"}:
                    findings.append(Finding(child_path, "SKILL_LOCAL_INTELLIGENCE", "Skill-local intelligence output is outside V0"))
                walk(child, child_path)
        elif isinstance(node, list):
            for index, child in enumerate(node):
                walk(child, f"{path}[{index}]")

    walk(value, "$")
    return findings


def lint_mapping_against_semantics(mapping: dict[str, Any], semantics: dict[str, Any]) -> list[Finding]:
    """Enforce the frozen does_not_measure guard across two mapping artifacts."""

    if mapping.get("benchmark_id") != semantics.get("benchmark_id"):
        return []
    if mapping.get("capability") in set(semantics.get("does_not_measure", [])):
        return [
            Finding(
                "$.capability",
                "DOES_NOT_MEASURE",
                "mapping rule targets a capability explicitly listed in benchmark does_not_measure",
            )
        ]
    return []


def validate_file(path: Path, schema_name: str, validator: LocalSchemaValidator | None = None) -> list[Finding]:
    validator = validator or LocalSchemaValidator()
    try:
        with path.open(encoding="utf-8") as handle:
            value = strict_json_load(handle)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        return [Finding("$", "JSON", str(exc))]
    findings = [*validator.validate(value, schema_name), *lint_prohibited_fields(value)]
    if schema_name in {"observation.schema.json", "pending_evidence.schema.json"}:
        findings.extend(lint_execution_observation(value, pending=schema_name == "pending_evidence.schema.json"))
    return findings


def _is_known_value(value: Any) -> bool:
    return isinstance(value, str) and value not in {"", "unknown", "UNKNOWN"}


def lint_execution_observation(value: Any, *, pending: bool = False) -> list[Finding]:
    """Check additive execution-observation invariants not expressible in JSON Schema."""

    if not isinstance(value, dict):
        return []
    findings: list[Finding] = []
    task_ref = value.get("task_ref")
    if isinstance(task_ref, dict):
        state = task_ref.get("identity_state")
        if state in {"canonical", "source_local"} and not _is_known_value(task_ref.get("task_id")):
            findings.append(Finding("$.task_ref.task_id", "TASK_ID_REQUIRED", f"task_id is required for identity_state {state!r}"))

    metric = value.get("metric")
    if isinstance(metric, dict) and metric.get("kind") == "source_defined" and not _is_known_value(metric.get("source_label")):
        findings.append(Finding("$.metric.source_label", "SOURCE_METRIC_LABEL_REQUIRED", "source_defined metrics require the exact source metric name"))

    harness_ref = value.get("harness_ref")
    invocation = value.get("invocation_profile")
    benchmark = value.get("benchmark")
    if isinstance(harness_ref, dict):
        canonical_id = harness_ref.get("harness_id")
        canonical_version = harness_ref.get("harness_version")
        legacy_values = (
            ("$.invocation_profile.harness", invocation.get("harness") if isinstance(invocation, dict) else None),
            ("$.benchmark.harness", benchmark.get("harness") if isinstance(benchmark, dict) else None),
        )
        for path, legacy_id in legacy_values:
            if _is_known_value(canonical_id) and _is_known_value(legacy_id) and canonical_id != legacy_id:
                findings.append(Finding(path, "HARNESS_CONTRADICTION", "legacy harness identity contradicts canonical harness_ref.harness_id"))
        legacy_version = invocation.get("harness_version") if isinstance(invocation, dict) else None
        if _is_known_value(canonical_version) and _is_known_value(legacy_version) and canonical_version != legacy_version:
            findings.append(Finding("$.invocation_profile.harness_version", "HARNESS_VERSION_CONTRADICTION", "legacy harness version contradicts canonical harness_ref.harness_version"))

    temporal = value.get("temporal")
    if isinstance(temporal, dict):
        start = temporal.get("window_start")
        end = temporal.get("window_end")
        if isinstance(start, str) and isinstance(end, str):
            try:
                start_dt = datetime.fromisoformat(start.replace("Z", "+00:00"))
                end_dt = datetime.fromisoformat(end.replace("Z", "+00:00"))
                if start_dt > end_dt:
                    findings.append(Finding("$.temporal", "TEMPORAL_ORDER", "window_start must not be after window_end"))
            except ValueError:
                pass

    if pending and any(key in value for key in ("subject", "model_key")):
        findings.append(Finding("$", "PENDING_CANONICAL_MODEL", "PendingEvidence must not contain a canonical subject.model_key"))
    return findings


def sorted_findings(findings: Iterable[Finding]) -> list[Finding]:
    return sorted(findings, key=lambda finding: (finding.path, finding.code, finding.message))
