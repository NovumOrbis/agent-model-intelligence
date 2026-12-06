"""Static parser contracts for approved SDK model-identifier enumerations.

Upstream Python is never imported, compiled to bytecode, or executed. The module
is parsed with :func:`ast.parse` and only a whitelisted statement shape is
accepted. Error codes are bounded and never include upstream text, so a
rejected file cannot leak an unratified identifier through an error message.
"""

from __future__ import annotations

import ast
import hashlib
import json
import re

CONTRACT_LITERAL = "python-typealias-literal/1"
CONTRACT_UNION_LITERAL_STR = "python-typealias-union-literal-str/1"
SUPPORTED_CONTRACTS = frozenset({CONTRACT_LITERAL, CONTRACT_UNION_LITERAL_STR})
ALLOWED_IMPORT_MODULES = frozenset({"typing", "typing_extensions"})
ID_GRAMMAR = re.compile(r"^[a-z0-9][a-z0-9._-]{0,127}$")


class SdkParseError(Exception):
    """Contract violation identified only by a bounded reason code."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def contract_fingerprint(contract: str, symbol: str) -> str:
    material = json.dumps(
        {
            "contract": contract,
            "symbol": symbol,
            "allowed_imports": sorted(ALLOWED_IMPORT_MODULES),
            "statement_whitelist": ["ImportFrom", "Assign(__all__)", "AnnAssign(symbol: TypeAlias)"],
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(material).hexdigest()


def _string_elements(node: ast.AST) -> list[str]:
    elements = node.elts if isinstance(node, ast.Tuple) else [node]
    values: list[str] = []
    for element in elements:
        if not isinstance(element, ast.Constant) or not isinstance(element.value, str):
            raise SdkParseError("SHAPE_NON_STRING_LITERAL")
        values.append(element.value)
    return values


def _literal_values(node: ast.AST) -> list[str]:
    if not (
        isinstance(node, ast.Subscript)
        and isinstance(node.value, ast.Name)
        and node.value.id == "Literal"
    ):
        raise SdkParseError("SHAPE_LITERAL_EXPECTED")
    return _string_elements(node.slice)


def _typealias_value(node: ast.AST, contract: str) -> list[str]:
    if contract == CONTRACT_LITERAL:
        return _literal_values(node)
    if not (
        isinstance(node, ast.Subscript)
        and isinstance(node.value, ast.Name)
        and node.value.id == "Union"
        and isinstance(node.slice, ast.Tuple)
        and len(node.slice.elts) == 2
        and isinstance(node.slice.elts[1], ast.Name)
        and node.slice.elts[1].id == "str"
    ):
        raise SdkParseError("SHAPE_UNION_LITERAL_STR_EXPECTED")
    return _literal_values(node.slice.elts[0])


def parse_model_ids(
    data: bytes,
    *,
    contract: str,
    symbol: str,
    max_bytes: int,
    max_ids: int,
) -> tuple[str, ...]:
    """Return the exact literal identifiers in source order or raise a bounded code."""

    if contract not in SUPPORTED_CONTRACTS:
        raise SdkParseError("CONTRACT_UNSUPPORTED")
    if len(data) > max_bytes:
        raise SdkParseError("SHAPE_OVERSIZE")
    try:
        text = data.decode("utf-8")
    except UnicodeError:
        raise SdkParseError("SHAPE_NOT_UTF8") from None
    try:
        module = ast.parse(text, mode="exec")
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        raise SdkParseError("SHAPE_SYNTAX") from None

    found: list[str] | None = None
    for index, statement in enumerate(module.body):
        if (
            index == 0
            and isinstance(statement, ast.Expr)
            and isinstance(statement.value, ast.Constant)
            and isinstance(statement.value.value, str)
        ):
            continue  # module docstring
        if isinstance(statement, ast.ImportFrom):
            if statement.module not in ALLOWED_IMPORT_MODULES or statement.level != 0:
                raise SdkParseError("SHAPE_IMPORT_NOT_ALLOWED")
            continue
        if isinstance(statement, ast.Assign):
            if (
                len(statement.targets) == 1
                and isinstance(statement.targets[0], ast.Name)
                and statement.targets[0].id == "__all__"
                and isinstance(statement.value, (ast.List, ast.Tuple))
            ):
                if _string_elements(ast.Tuple(elts=statement.value.elts)) != [symbol]:
                    raise SdkParseError("SHAPE_EXPORT_MISMATCH")
                continue
            raise SdkParseError("SHAPE_STATEMENT_NOT_ALLOWED")
        if isinstance(statement, ast.AnnAssign):
            if not (
                isinstance(statement.target, ast.Name)
                and statement.target.id == symbol
                and isinstance(statement.annotation, ast.Name)
                and statement.annotation.id == "TypeAlias"
                and statement.value is not None
            ):
                raise SdkParseError("SHAPE_STATEMENT_NOT_ALLOWED")
            if found is not None:
                raise SdkParseError("SHAPE_DUPLICATE_SYMBOL")
            found = _typealias_value(statement.value, contract)
            continue
        raise SdkParseError("SHAPE_STATEMENT_NOT_ALLOWED")

    if found is None:
        raise SdkParseError("SHAPE_SYMBOL_MISSING")
    if not found:
        raise SdkParseError("SHAPE_EMPTY")
    if len(found) > max_ids:
        raise SdkParseError("SHAPE_TOO_MANY_IDS")
    if len(set(found)) != len(found):
        raise SdkParseError("SHAPE_DUPLICATE_ID")
    return tuple(found)


def lenient_literal_strings(data: bytes) -> set[str]:
    """AO-0 tooling only: collect every string inside any ``Literal[...]``.

    Used solely to build the Git-pinned historical ID set, where over-inclusion
    is safe (it can only defer more identifiers). Never used for admission.
    """

    module = ast.parse(data.decode("utf-8"), mode="exec")
    values: set[str] = set()
    for node in ast.walk(module):
        if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name) and node.value.id == "Literal":
            for child in ast.walk(node.slice):
                if isinstance(child, ast.Constant) and isinstance(child.value, str):
                    values.add(child.value)
    return values


def id_grammar_ok(value: str) -> bool:
    return isinstance(value, str) and value.isascii() and ID_GRAMMAR.fullmatch(value) is not None
