"""Bounded model-handoff JSON envelope formatting for matched patterns."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from .types import Match, PatternRecord


def format_model_handoff(
    match: Match,
    pattern: PatternRecord,
    source_lines: Sequence[str],
    *,
    context_lines: int = 5,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    total = len(source_lines)
    start_line = max(1, match.line - context_lines)
    end_line = min(total, match.end_line + context_lines) if total > 0 else 0
    numbered = [
        f"{lineno}: {source_lines[lineno - 1]}"
        for lineno in range(start_line, end_line + 1)
    ]

    anchor_payload = None
    if match.anchor is not None:
        anchor_payload = {
            "kind": match.anchor.kind,
            "owner": match.anchor.owner,
            "name": match.anchor.name,
            "fingerprint": match.anchor.fingerprint,
        }

    lang_examples = pattern.examples.get(match.language, {})
    examples_payload: dict[str, list[str]] = {}
    for key in ("bad", "good", "non_match"):
        if key in lang_examples:
            examples_payload[key] = [entry["code"] for entry in lang_examples[key]]

    return {
        "schema": 1,
        "match": {
            "pattern_id": match.pattern_id,
            "pattern_version": match.pattern_version,
            "domain": match.domain,
            "polarity": match.polarity,
            "level": match.level,
            "language": match.language,
            "path": match.path,
            "line": match.line,
            "end_line": match.end_line,
            "anchor": anchor_payload,
            "captures": dict(match.captures),
            "suppressed": match.suppression_reason is not None,
            "suppression_reason": match.suppression_reason,
        },
        "snippet": {
            "start_line": start_line,
            "end_line": end_line,
            "numbered_lines": numbered,
        },
        "guidance": {
            "claim": pattern.claim,
            "advisory": pattern.advisory.summary,
            "rework": list(pattern.advisory.rework),
            "gaming": pattern.advisory.gaming,
            "allowed_when": pattern.advisory.allowed_when,
            "epistemic_limit": pattern.epistemic_limit,
        },
        "examples": examples_payload,
        "consumer_context": dict(extra) if extra is not None else {},
    }
