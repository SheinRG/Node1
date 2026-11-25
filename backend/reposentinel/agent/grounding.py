"""Checks every finding against stored tool output. A code guardrail, with no model involved.

A valid observation id is not enough, because a model can cite a real observation for something it
does not contain. Four checks run on each finding:

1. The cited observation exists and succeeded. Otherwise the finding is dropped.
2. If a file is named, that observation mentions exactly that file. Otherwise it is dropped.
3. If a line is named, that observation places something at that line of that file. Otherwise the
   line is removed and the rest of the finding is kept.
4. The excerpt occurs in the observation. Otherwise it is replaced by text that does.
"""

import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from reposentinel.agent.report import (
    Finding,
    FindingDraft,
    Recommendation,
    RecommendationDraft,
    Severity,
)
from reposentinel.agent.state import Observation, ObservationStore

_FILE_KEYS = ("file", "path", "manifest")
_MIN_EXCERPT = 8
_MAX_EXCERPT = 600


@dataclass(frozen=True)
class DroppedFinding:
    """A finding that was removed, and why."""

    title: str
    evidence_ref: str
    reason: str


@dataclass
class GroundingResult:
    """Findings that survived, and what was changed."""

    findings: list[Finding] = field(default_factory=list)
    dropped: list[DroppedFinding] = field(default_factory=list)
    locations_removed: int = 0
    id_by_number: dict[int, str] = field(default_factory=dict)

    def recommendations(self, drafts: list[RecommendationDraft]) -> list[Recommendation]:
        """Translate positions to ids, leaving out advice that rests only on dropped findings."""
        kept = []
        for draft in drafts:
            ids = [self.id_by_number[n] for n in draft.finding_numbers if n in self.id_by_number]
            if ids or not draft.finding_numbers:
                kept.append(Recommendation(action=draft.action, finding_ids=ids))
        return kept


def ground_findings(drafts: list[FindingDraft], store: ObservationStore) -> GroundingResult:
    """Keep the findings that the evidence supports, most severe first."""
    result = GroundingResult()
    # Positions are taken before sorting, because the model's recommendations refer to them.
    numbered = sorted(enumerate(drafts, start=1), key=lambda item: _rank(item[1].severity))
    for number, draft in numbered:
        observation = store.get(draft.evidence_ref.strip())
        reason = _rejection(draft, observation)
        if reason or observation is None:
            result.dropped.append(DroppedFinding(draft.title, draft.evidence_ref, reason or ""))
            continue
        finding_id = f"F{len(result.findings) + 1}"
        result.id_by_number[number] = finding_id
        result.findings.append(_finalize(finding_id, draft, observation, result))
    return result


def _rank(severity: Severity) -> int:
    return list(Severity).index(severity)


def _rejection(draft: FindingDraft, observation: Observation | None) -> str | None:
    if observation is None:
        return f"{draft.evidence_ref!r} is not an observation of this run"
    if not observation.ok:
        return f"{observation.id} is a failed call and is not evidence about the code"
    if draft.file and not _mentions_file(observation, _clean(draft.file)):
        return f"{observation.id} does not mention {draft.file!r}"
    return None


def _finalize(
    finding_id: str, draft: FindingDraft, observation: Observation, result: GroundingResult
) -> Finding:
    file = _clean(draft.file) if draft.file else None
    line = draft.line if file else None
    if line is not None and not _has_location(observation, file, line):
        line = None
    if draft.line is not None and line is None:
        result.locations_removed += 1
    return Finding(
        **draft.model_dump(exclude={"file", "line", "evidence_ref", "evidence_excerpt"}),
        id=finding_id,
        file=file,
        line=line,
        evidence_ref=observation.id,
        evidence_excerpt=_excerpt(draft.evidence_excerpt, observation, file, line),
    )


def _mentions_file(observation: Observation, file: str) -> bool:
    return any(_clean(text) == file for text in _strings(observation.full))


def _has_location(observation: Observation, file: str | None, line: int) -> bool:
    for record in _dicts(observation.full):
        names = [record[key] for key in _FILE_KEYS if isinstance(record.get(key), str)]
        if not any(_clean(name) == file for name in names):
            continue
        if record.get("line") == line:
            return True
        start, end = record.get("start_line"), record.get("end_line")
        if isinstance(start, int) and isinstance(end, int) and start <= line <= end:
            return True
    return False


def _excerpt(proposed: str, observation: Observation, file: str | None, line: int | None) -> str:
    """Return the proposed excerpt if it really occurs, and otherwise the best matching line."""
    text = proposed.strip()
    if len(text) >= _MIN_EXCERPT and _squash(text) in _squash(observation.summary):
        return text[:_MAX_EXCERPT]
    lines = observation.summary.splitlines()
    needles = [f"{file}:{line}" if file and line else None, file]
    for needle in filter(None, needles):
        match = next((candidate for candidate in lines if needle in candidate), None)
        if match:
            return match[:_MAX_EXCERPT]
    return "\n".join(lines[:2])[:_MAX_EXCERPT]


def _squash(text: str) -> str:
    """Remove whitespace and quoting marks, which models change without changing the meaning."""
    return re.sub(r"[\s`'\"]+", "", text).lower()


def _clean(path: str) -> str:
    return path.strip().strip("`").replace("\\", "/").removeprefix("./")


def _dicts(value: object) -> Iterator[dict[str, Any]]:
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _dicts(child)
    elif isinstance(value, list):
        for child in value:
            yield from _dicts(child)


def _strings(value: object) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for child in value.values():
            yield from _strings(child)
    elif isinstance(value, list):
        for child in value:
            yield from _strings(child)
