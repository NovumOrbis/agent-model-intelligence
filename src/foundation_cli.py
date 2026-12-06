"""Command-line adapter for the private Foundation query core."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from src.foundation import FoundationError, FoundationQueryCore, FoundationSnapshot


PROHIBITED_INTELLIGENCE_ALIASES = frozenset({
    "best",
    "rank",
    "recommend",
    "recommend-model",
    "task-fit",
    "assign-role",
    "route",
    "winner",
    "top-model",
    "strongest",
    "capability-score",
    "stack",
})
OBSERVATION_FILTER_ARGUMENTS = (
    "model_key", "benchmark", "task_id", "harness_id",
    "aggregate_as_of", "observed_at", "window_start", "window_end", "since",
)
PENDING_FILTER_ARGUMENTS = ("source_id", "benchmark", "task_id", "harness_id")


# Arguments the parser cannot accept are a caller error, not a query result.
# The structured body is still printed; the process status tells a machine
# caller that no query ran. 2 is argparse's own usage-error status.
CLI_USAGE_ERROR_EXIT_CODE = 2


class _CLIParseError(Exception):
    """Structured parser failure instead of argparse's stderr-only exit."""


class _StrictArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise _CLIParseError(message)


def _argument_value(namespace: argparse.Namespace, name: str) -> Any:
    value = getattr(namespace, name)
    return value[-1] if isinstance(value, list) else value


def _duplicate_arguments(namespace: argparse.Namespace, names: tuple[str, ...]) -> list[str]:
    return [name for name in names if isinstance(getattr(namespace, name), list) and len(getattr(namespace, name)) > 1]


def _parser() -> argparse.ArgumentParser:
    parser = _StrictArgumentParser(prog="ami-foundation", description="Factual/evidence Foundation surface")
    parser.add_argument("--snapshot-root", type=Path, action="append", default=None)
    parser.add_argument("--snapshot-id", action="append", default=None)
    parser.add_argument("--snapshot-path", type=Path, action="append", default=None)
    parser.add_argument("--expected-content-digest", action="append", default=None)
    parser.add_argument("--expected-snapshot-digest", action="append", default=None)
    parser.add_argument("--json", action="store_true", dest="as_json")
    commands = parser.add_subparsers(dest="command", required=True)

    models = commands.add_parser("models")
    model_commands = models.add_subparsers(dest="models_command", required=False)
    model_commands.add_parser("list")
    show = model_commands.add_parser("show")
    show.add_argument("model_key")
    compare = model_commands.add_parser("compare")
    compare.add_argument("model_keys", nargs=2)

    model = commands.add_parser("model")
    model.add_argument("model_key")

    observations = commands.add_parser("observations")
    observations.add_argument("target", nargs="?", help="model key shorthand, list, or show")
    observations.add_argument("value", nargs="?", help="observation ID when target is show")
    observation_list = observations
    observation_list.add_argument("--model-key", action="append")
    observation_list.add_argument("--benchmark", action="append")
    observation_list.add_argument("--task-id", "--task", dest="task_id", action="append")
    observation_list.add_argument("--harness-id", "--harness", dest="harness_id", action="append")
    observation_list.add_argument("--aggregate-as-of", action="append")
    observation_list.add_argument("--observed-at", action="append")
    observation_list.add_argument("--window-start", action="append")
    observation_list.add_argument("--window-end", action="append")
    observation_list.add_argument("--since", action="append")

    pending = commands.add_parser("pending-evidence")
    pending_commands = pending.add_subparsers(dest="pending_command", required=True)
    pending_list = pending_commands.add_parser("list")
    pending_list.add_argument("--source-id", action="append")
    pending_list.add_argument("--benchmark", action="append")
    pending_list.add_argument("--task-id", "--task", dest="task_id", action="append")
    pending_list.add_argument("--harness-id", "--harness", dest="harness_id", action="append")
    pending_show = pending_commands.add_parser("show")
    pending_show.add_argument("pending_id")

    provenance = commands.add_parser("provenance")
    provenance.add_argument("provenance_ref", nargs="?")
    conflicts = commands.add_parser("conflicts")
    conflicts.add_argument("conflict_id", nargs="?")
    unresolved = commands.add_parser("unresolved")
    unresolved.add_argument("seen_as", nargs="?")

    snapshot = commands.add_parser("snapshot")
    snapshot_commands = snapshot.add_subparsers(dest="snapshot_command", required=False)
    snapshot_commands.add_parser("info")
    snapshot_commands.add_parser("validate")
    snapshot_commands.add_parser("freshness")
    create = snapshot_commands.add_parser("create")
    create.add_argument("--artifact-dir", type=Path, required=True)
    create.add_argument("--generated-at")
    create.add_argument("--no-current", action="store_true")

    explain = commands.add_parser("explain")
    explain.add_argument("subject", nargs="+")
    freshness = commands.add_parser("freshness")
    freshness.set_defaults(command="freshness")
    for name in sorted(PROHIBITED_INTELLIGENCE_ALIASES):
        blocked = commands.add_parser(name)
        blocked.add_argument("request", nargs="*")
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
    return FoundationSnapshot.resolve(
        snapshot_path=_selector_value(args, "snapshot_path"),
        snapshot_root=_selector_value(args, "snapshot_root"),
        snapshot_id=_selector_value(args, "snapshot_id"),
        expected_content_digest=_selector_value(args, "expected_content_digest"),
        expected_snapshot_digest=_selector_value(args, "expected_snapshot_digest"),
    )


def _creation_root(args: argparse.Namespace) -> Path:
    snapshot_path = _selector_value(args, "snapshot_path")
    snapshot_id = _selector_value(args, "snapshot_id")
    expected_digest = _selector_value(args, "expected_content_digest")
    expected_snapshot_digest = _selector_value(args, "expected_snapshot_digest")
    if snapshot_path is not None or snapshot_id is not None or expected_digest is not None or expected_snapshot_digest is not None:
        raise FoundationError(
            "SNAPSHOT_INVALID",
            "snapshot create accepts --snapshot-root only; selection selectors are not valid for creation",
        )
    return _selector_value(args, "snapshot_root") or Path("var/foundation")


def _render_human(value: Any, prefix: str = "") -> list[str]:
    if isinstance(value, dict):
        lines: list[str] = []
        for key, child in value.items():
            if isinstance(child, (dict, list)):
                lines.append(f"{prefix}{key}:")
                lines.extend(_render_human(child, prefix + "  "))
            else:
                lines.append(f"{prefix}{key}: {child}")
        return lines
    if isinstance(value, list):
        lines: list[str] = []
        for child in value:
            if isinstance(child, (dict, list)):
                lines.append(f"{prefix}-")
                lines.extend(_render_human(child, prefix + "  "))
            else:
                lines.append(f"{prefix}- {child}")
        return lines
    return [f"{prefix}{value}"]


def _emit(value: Any, as_json: bool) -> None:
    if as_json:
        print(json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2))
    else:
        print("\n".join(_render_human(value)))


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    try:
        args = _parser().parse_args(raw_argv)
    except _CLIParseError as exc:
        _emit(
            {
                "status": "UNSUPPORTED_FOUNDATION_OPERATION",
                "reason_code": "UNSUPPORTED_FOUNDATION_OPERATION",
                "message": f"invalid CLI arguments: {exc}",
            },
            "--json" in raw_argv,
        )
        return CLI_USAGE_ERROR_EXIT_CODE
    try:
        if args.command == "snapshot" and args.snapshot_command == "create":
            snapshot = FoundationSnapshot.from_artifact_directory(
                artifact_root=args.artifact_dir,
                output_root=_creation_root(args),
                generated_at=args.generated_at,
                set_current=not args.no_current,
            )
            _emit({"status": "OK", **snapshot.info()}, args.as_json)
            return 0
        snapshot = _load_snapshot(args)
        if args.command == "snapshot":
            if args.snapshot_command == "freshness":
                result = FoundationQueryCore(snapshot).dispatch("freshness")
            elif args.snapshot_command in {None, "info", "validate"}:
                result = FoundationQueryCore(snapshot).dispatch("snapshot.info")
            else:
                result = FoundationQueryCore(snapshot).dispatch("unsupported")
        else:
            core = FoundationQueryCore(snapshot)
            if args.command == "models":
                if args.models_command in {None, "list"}:
                    result = core.dispatch("models.list")
                elif args.models_command == "show":
                    result = core.dispatch("models.show", model_key=args.model_key)
                else:
                    result = core.dispatch("models.compare", model_keys=args.model_keys)
            elif args.command == "model":
                result = core.dispatch("models.show", model_key=args.model_key)
            elif args.command == "observations":
                target = args.target
                duplicate_arguments = _duplicate_arguments(args, OBSERVATION_FILTER_ARGUMENTS)
                if duplicate_arguments:
                    operation = "observations.show" if target == "show" else "observations.list"
                    duplicate_kwargs = {"duplicate_arguments": duplicate_arguments}
                    if operation == "observations.show" and args.value:
                        duplicate_kwargs["obs_id"] = args.value
                    result = core.dispatch(operation, **duplicate_kwargs)
                elif target == "show":
                    if not args.value:
                        result = core.dispatch("unsupported")
                    else:
                        list_filters = {
                            name: _argument_value(args, name)
                            for name in OBSERVATION_FILTER_ARGUMENTS
                        }
                        if any(value is not None for value in list_filters.values()):
                            result = core.dispatch("observations.show", obs_id=args.value, **list_filters)
                        else:
                            result = core.dispatch("observations.show", obs_id=args.value)
                else:
                    model_key = args.model_key
                    if target == "list" and args.value is not None:
                        result = core.dispatch("observations.list", unexpected_positionals=[args.value])
                    elif target == "list":
                        result = core.dispatch(
                            "observations.list",
                            **{name: _argument_value(args, name) for name in OBSERVATION_FILTER_ARGUMENTS},
                        )
                    elif target not in {None, "list"}:
                        if args.value is not None or model_key is not None:
                            result = core.dispatch("unsupported")
                        else:
                            model_key = target
                        if args.value is None and args.model_key is None and model_key == target:
                            shorthand_filters = {
                                name: _argument_value(args, name)
                                for name in OBSERVATION_FILTER_ARGUMENTS
                            }
                            shorthand_filters["model_key"] = model_key
                            result = core.dispatch(
                                "observations.list",
                                **shorthand_filters,
                            )
                    else:
                        result = core.dispatch(
                            "observations.list",
                            **{name: _argument_value(args, name) for name in OBSERVATION_FILTER_ARGUMENTS},
                        )
            elif args.command == "pending-evidence":
                if args.pending_command == "show":
                    result = core.dispatch("pending_evidence.show", pending_id=args.pending_id)
                else:
                    duplicate_arguments = _duplicate_arguments(args, PENDING_FILTER_ARGUMENTS)
                    if duplicate_arguments:
                        result = core.dispatch("pending_evidence.list", duplicate_arguments=duplicate_arguments)
                    else:
                        result = core.dispatch(
                            "pending_evidence.list",
                            **{name: _argument_value(args, name) for name in PENDING_FILTER_ARGUMENTS},
                        )
            elif args.command == "provenance":
                result = core.dispatch("provenance", provenance_ref=args.provenance_ref)
            elif args.command == "conflicts":
                result = core.dispatch("conflicts", conflict_id=args.conflict_id)
            elif args.command == "unresolved":
                result = core.dispatch("unresolved", seen_as=args.seen_as)
            elif args.command == "explain":
                result = core.dispatch("explain", subject=" ".join(args.subject))
            elif args.command == "freshness":
                result = core.dispatch("freshness")
            elif args.command in PROHIBITED_INTELLIGENCE_ALIASES:
                result = core.dispatch("unsupported")
            else:
                result = core.dispatch(args.command)
        _emit(result, args.as_json)
        return 0
    except FoundationError as exc:
        result = {"status": exc.code, "reason_code": exc.code, "message": exc.message}
        _emit(result, args.as_json)
        return 0 if exc.code in {"INSUFFICIENT_EVIDENCE", "MODEL_NOT_FOUND", "EVIDENCE_NOT_FOUND", "IDENTITY_UNRESOLVED"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
