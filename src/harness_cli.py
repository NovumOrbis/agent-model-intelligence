"""Harness-neutral JSON adapter for the shared Foundation query surface.

The process is intentionally small: the host selects a validated immutable
snapshot, this module validates one request, and :class:`FoundationSkill`
forwards the request to :class:`FoundationQueryCore`.  No data acquisition,
snapshot creation, or intelligence semantics belong here.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

from src.contract_validation import strict_json_dumps, strict_json_loads
from src.foundation import FoundationError, FoundationQueryCore, FoundationSnapshot
from src.foundation_skill import FoundationSkill


HARNESS_PROTOCOL_VERSION = "0.1.0"
_REQUEST_FIELDS = frozenset({"protocol_version", "request_id", "operation", "arguments"})


class HarnessProtocolError(ValueError):
    """A deterministic machine-protocol validation error."""

    def __init__(self, code: str, message: str):
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


@dataclass(frozen=True)
class _OperationArgumentContract:
    """The machine-boundary argument contract for one Foundation operation."""

    required: frozenset[str] = frozenset()
    optional: frozenset[str] = frozenset()
    string_arguments: frozenset[str] = frozenset()
    string_list_arguments: frozenset[str] = frozenset()

    @property
    def allowed(self) -> frozenset[str]:
        return self.required | self.optional


_OPERATION_ARGUMENT_CONTRACTS = {
    "models.list": _OperationArgumentContract(),
    "models.show": _OperationArgumentContract(
        required=frozenset({"model_key"}),
        string_arguments=frozenset({"model_key"}),
    ),
    "models.compare": _OperationArgumentContract(
        required=frozenset({"model_keys"}),
        string_list_arguments=frozenset({"model_keys"}),
    ),
    "observations.list": _OperationArgumentContract(
        optional=frozenset({
            "model_key", "benchmark", "task_id", "harness_id",
            "aggregate_as_of", "observed_at", "window_start", "window_end",
            "since", "as_of",
        }),
        string_arguments=frozenset({
            "model_key", "benchmark", "task_id", "harness_id",
            "aggregate_as_of", "observed_at", "window_start", "window_end",
            "since", "as_of",
        }),
    ),
    "observations.show": _OperationArgumentContract(
        required=frozenset({"obs_id"}),
        string_arguments=frozenset({"obs_id"}),
    ),
    "pending_evidence.list": _OperationArgumentContract(
        optional=frozenset({"source_id", "benchmark", "task_id", "harness_id"}),
        string_arguments=frozenset({"source_id", "benchmark", "task_id", "harness_id"}),
    ),
    "pending_evidence.show": _OperationArgumentContract(
        required=frozenset({"pending_id"}),
        string_arguments=frozenset({"pending_id"}),
    ),
    "provenance": _OperationArgumentContract(
        optional=frozenset({"provenance_ref"}),
        string_arguments=frozenset({"provenance_ref"}),
    ),
    "conflicts": _OperationArgumentContract(
        optional=frozenset({"conflict_id"}),
        string_arguments=frozenset({"conflict_id"}),
    ),
    "unresolved": _OperationArgumentContract(
        optional=frozenset({"seen_as"}),
        string_arguments=frozenset({"seen_as"}),
    ),
    "explain": _OperationArgumentContract(
        required=frozenset({"subject"}),
        string_arguments=frozenset({"subject"}),
    ),
    "snapshot.info": _OperationArgumentContract(),
    "freshness": _OperationArgumentContract(),
}


def _validate_operation_arguments(operation: str, arguments: dict[str, Any]) -> None:
    """Reject caller-shaped arguments before the Foundation core is called."""

    contract = _OPERATION_ARGUMENT_CONTRACTS.get(operation)
    if contract is None:
        return

    supplied = set(arguments)
    missing = sorted(contract.required - supplied)
    if missing:
        raise HarnessProtocolError(
            "INVALID_ARGUMENTS",
            f"missing required argument(s) for {operation}: {', '.join(missing)}",
        )

    unsupported = sorted(supplied - contract.allowed)
    if unsupported:
        raise HarnessProtocolError(
            "INVALID_ARGUMENTS",
            f"unsupported argument(s) for {operation}: {', '.join(unsupported)}",
        )

    invalid = []
    for name in sorted(contract.string_arguments & supplied):
        value = arguments[name]
        if value is None and name not in contract.required:
            continue
        if not isinstance(value, str) or not value:
            invalid.append(name)
    for name in sorted(contract.string_list_arguments & supplied):
        value = arguments[name]
        if not isinstance(value, list) or not value or not all(isinstance(item, str) and item for item in value):
            invalid.append(name)
    if invalid:
        raise HarnessProtocolError(
            "INVALID_ARGUMENTS",
            f"invalid argument type or value for {operation}: {', '.join(invalid)}",
        )


class _HarnessCLIParseError(ValueError):
    """An argparse failure that must be represented on JSON stdout."""


class _StrictArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise _HarnessCLIParseError(message)


def parse_request(raw: str | bytes) -> dict[str, Any]:
    """Parse and validate exactly one harness request object.

    JSON decoding is strict under the same local helper used by Foundation,
    including rejection of non-finite numeric constants and trailing JSON.
    The returned object is the caller's request shape; no operation or
    argument is normalized here.
    """

    try:
        value = strict_json_loads(raw)
    except (TypeError, UnicodeError, ValueError) as exc:
        raise HarnessProtocolError("INVALID_JSON", "stdin must contain exactly one valid JSON document") from exc
    if not isinstance(value, dict):
        raise HarnessProtocolError("INVALID_REQUEST", "request must be a JSON object")
    unknown_fields = sorted(set(value) - _REQUEST_FIELDS)
    if unknown_fields:
        raise HarnessProtocolError(
            "INVALID_REQUEST",
            "request contains unsupported top-level fields: " + ", ".join(unknown_fields),
        )
    if value.get("protocol_version") != HARNESS_PROTOCOL_VERSION:
        raise HarnessProtocolError(
            "PROTOCOL_VERSION_MISMATCH",
            f"protocol_version must equal {HARNESS_PROTOCOL_VERSION}",
        )
    operation = value.get("operation")
    if not isinstance(operation, str) or not operation:
        raise HarnessProtocolError("INVALID_REQUEST", "operation must be a non-empty string")
    if "arguments" not in value or not isinstance(value["arguments"], dict):
        raise HarnessProtocolError("INVALID_REQUEST", "arguments must be a JSON object")
    if "request_id" in value and (not isinstance(value["request_id"], str) or not value["request_id"]):
        raise HarnessProtocolError("INVALID_REQUEST", "request_id must be a non-empty string when present")
    return value


def _request_context(value: Any) -> dict[str, Any]:
    """Retain only valid envelope context from a partially parsed request."""

    if not isinstance(value, dict):
        return {}
    context: dict[str, Any] = {}
    request_id = value.get("request_id")
    operation = value.get("operation")
    if isinstance(request_id, str) and request_id:
        context["request_id"] = request_id
    if isinstance(operation, str) and operation:
        context["operation"] = operation
    return context


def _success_response(request: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    response: dict[str, Any] = {
        "protocol_version": HARNESS_PROTOCOL_VERSION,
        "operation": request["operation"],
        "result": result,
    }
    if "request_id" in request:
        response["request_id"] = request["request_id"]
    return response


def _error_response(error: HarnessProtocolError | FoundationError, *, context: dict[str, Any] | None = None) -> dict[str, Any]:
    response: dict[str, Any] = {
        "protocol_version": HARNESS_PROTOCOL_VERSION,
        "error": {
            "code": error.code,
            "message": error.message,
        },
    }
    response.update(context or {})
    return response


def handle_request(request: dict[str, Any], core: FoundationQueryCore) -> dict[str, Any]:
    """Return one protocol response using a host-supplied Foundation core."""

    validated = parse_request(strict_json_dumps(request))
    result = FoundationSkill(core).handle(validated)
    return _success_response(validated, result)


def _parser() -> argparse.ArgumentParser:
    parser = _StrictArgumentParser(
        prog="ami-harness",
        description="Harness-neutral JSON protocol for the offline Foundation surface",
        add_help=False,
    )
    parser.add_argument("--snapshot-root", type=Path, action="append", default=None)
    parser.add_argument("--snapshot-id", action="append", default=None)
    parser.add_argument("--snapshot-path", type=Path, action="append", default=None)
    parser.add_argument("--expected-content-digest", action="append", default=None)
    parser.add_argument("--expected-snapshot-digest", action="append", default=None)
    return parser


def _selector_value(args: argparse.Namespace, name: str) -> Any:
    values = getattr(args, name)
    if values is None:
        return None
    if len(values) != 1:
        option = "--" + name.replace("_", "-")
        raise FoundationError("SNAPSHOT_INVALID", f"duplicate selector: {option}")
    return values[0]


def _load_snapshot(args: argparse.Namespace) -> FoundationSnapshot:
    """Bind the host invocation through Foundation's single shared resolver."""

    return FoundationSnapshot.resolve(
        snapshot_path=_selector_value(args, "snapshot_path"),
        snapshot_root=_selector_value(args, "snapshot_root"),
        snapshot_id=_selector_value(args, "snapshot_id"),
        expected_content_digest=_selector_value(args, "expected_content_digest"),
        expected_snapshot_digest=_selector_value(args, "expected_snapshot_digest"),
    )


def _emit(value: dict[str, Any], stdout: TextIO) -> None:
    """Emit one deterministic JSON document and nothing else on stdout."""

    stdout.write(strict_json_dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
    stdout.write("\n")


def main(
    argv: list[str] | None = None,
    *,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """Run one request/response exchange.

    Protocol and snapshot failures still produce exactly one JSON response.
    The process returns ``0`` for a dispatched Foundation result and ``1`` for
    malformed protocol, CLI, or snapshot-binding input.
    """

    del stderr  # Reserved for future diagnostics; JSON stdout stays uncontaminated.
    input_stream = sys.stdin if stdin is None else stdin
    output_stream = sys.stdout if stdout is None else stdout
    raw_argv = list(sys.argv[1:] if argv is None else argv)

    request_value: Any = None
    try:
        raw_request = input_stream.read()
        request_value = strict_json_loads(raw_request)
        request = parse_request(raw_request)
        _validate_operation_arguments(request["operation"], request["arguments"])
    except HarnessProtocolError as exc:
        _emit(_error_response(exc, context=_request_context(request_value)), output_stream)
        return 1
    except (TypeError, UnicodeError, ValueError) as exc:
        error = HarnessProtocolError("INVALID_JSON", "stdin must contain exactly one valid JSON document")
        _emit(_error_response(error), output_stream)
        return 1
    except OSError:
        error = HarnessProtocolError("INPUT_ERROR", "stdin could not be read")
        _emit(_error_response(error), output_stream)
        return 1

    try:
        args = _parser().parse_args(raw_argv)
        snapshot = _load_snapshot(args)
        response = handle_request(request, FoundationQueryCore(snapshot))
    except _HarnessCLIParseError as exc:
        response = _error_response(
            HarnessProtocolError("INVALID_CLI_ARGUMENTS", str(exc)),
            context=_request_context(request),
        )
        _emit(response, output_stream)
        return 1
    except FoundationError as exc:
        response = _error_response(exc, context=_request_context(request))
        _emit(response, output_stream)
        return 1
    _emit(response, output_stream)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
