"""Aider observation attachment by exact authoritative identifier (HD-2).

Aider is an observation source, never an identity authority. For every raw
parsed Aider ``model`` string:

* Case B  — an existing curated seed ``aider-polyglot`` alias exists: attach as before.
* Case B′ — curated alias and a unique exact authoritative match disagree: keep the
            curated attachment and emit ``ALIAS_DISAGREEMENT``.
* Case A  — the string byte-equals exactly one ACTIVE rights-cleared authoritative
            official identifier: attach automatically.
* Case D  — the string equals identifiers of more than one canonical identity:
            no attachment, ``AMBIGUOUS_IDENTITY``.
* Case C  — anything else: unresolved (PendingEvidence), unchanged behavior.

No normalization of any kind is applied to either side.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Mapping

from src.ingest.aider_polyglot import SOURCE_ID as AIDER_SOURCE_ID
from src.ingest.openrouter import IdentityBinding, IdentityIndex


@dataclass
class AttachReport:
    curated: dict[str, str] = field(default_factory=dict)      # label -> seed key (Case B / B')
    exact: dict[str, str] = field(default_factory=dict)        # label -> key (Case A)
    ambiguous: list[str] = field(default_factory=list)         # labels (Case D)
    disagreements: list[str] = field(default_factory=list)     # labels (Case B')
    unresolved: list[str] = field(default_factory=list)        # labels (Case C)

    def labels_for_key(self) -> dict[str, tuple[str, ...]]:
        mapping: dict[str, list[str]] = {}
        for label, key in self.exact.items():
            mapping.setdefault(key, []).append(label)
        return {key: tuple(sorted(values)) for key, values in mapping.items()}

    def summary(self) -> dict[str, int]:
        return {
            "curated_attach_count": len(self.curated),
            "exact_attach_count": len(self.exact),
            "unresolved_label_count": len(self.unresolved),
            "ambiguous_label_count": len(self.ambiguous),
            "alias_disagreement_count": len(self.disagreements),
        }


def build_attachment_index(
    *,
    seed_model_record_paths: Iterable[Path],
    labels: Iterable[str],
    active_exact_ids: Mapping[str, set[str]],
    identity_vendor: Mapping[str, str],
) -> tuple[IdentityIndex, AttachReport]:
    """Return the runtime Aider identity index and a per-label attachment report.

    ``active_exact_ids`` maps an exact official identifier to the model keys of
    ACTIVE rights-cleared authoritative identities (seed-bound or auto-created).
    """

    index = IdentityIndex.from_model_records(seed_model_record_paths)
    report = AttachReport()
    for label in sorted(set(labels)):
        curated = index.resolve(AIDER_SOURCE_ID, label)
        exact_keys = set(active_exact_ids.get(label, set()))
        if curated is not None:
            report.curated[label] = curated.model_key
            if exact_keys and exact_keys != {curated.model_key}:
                report.disagreements.append(label)
            continue
        if len(exact_keys) == 1:
            key = next(iter(exact_keys))
            index.add(AIDER_SOURCE_ID, label, IdentityBinding(
                model_key=key, vendor=identity_vendor.get(key, ""), family="", mapping_basis="exact_id", confidence="HIGH",
            ))
            report.exact[label] = key
        elif len(exact_keys) > 1:
            report.ambiguous.append(label)
        else:
            report.unresolved.append(label)
    return index, report
