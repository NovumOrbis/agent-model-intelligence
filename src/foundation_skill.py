"""Thin Skill-facing adapter for the shared Foundation core.

The Skill has no embedded records, scoring, browsing, identity joins, or
mapping logic. Hosts provide a :class:`FoundationQueryCore` bound to an
immutable snapshot and this adapter forwards structured requests to it.
"""

from __future__ import annotations

from typing import Any, Mapping

from src.foundation import FoundationQueryCore


class FoundationSkill:
    """Translate a small structured Skill request into the shared core."""

    def __init__(self, core: FoundationQueryCore):
        self.core = core

    def handle(self, request: Mapping[str, Any] | str) -> dict[str, Any]:
        if isinstance(request, str):
            normalized = request.strip()
            if any(model["model_key"] == normalized for model in self.core.snapshot.objects["model_records"]):
                return self.core.dispatch("explain", subject=normalized)
            return self.core.dispatch("unsupported", request=normalized)
        operation = request.get("operation")
        if not isinstance(operation, str) or not operation:
            return self.core.dispatch("unsupported", request="missing operation")
        arguments = request.get("arguments", {})
        if not isinstance(arguments, Mapping):
            return self.core.dispatch("unsupported", request="invalid arguments")
        return self.core.dispatch(operation, **dict(arguments))
