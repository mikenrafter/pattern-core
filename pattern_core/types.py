"""Core immutable data models and error types for pattern-core."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal


Domain = Literal["code", "test"]
Polarity = Literal["good", "bad", "advisory"]
Level = Literal["error", "advisory", "info"]
AnchorStatus = Literal["resolved", "missing", "ambiguous", "unparseable", "unreadable"]
DiagnosticCode = Literal["parse-error", "invalid-suppression", "unused-suppression"]


class PatternCoreError(Exception):
    """Base error for pattern-core failures."""


class GrammarMismatchError(PatternCoreError):
    """Raised when a tree-sitter grammar fails its AST-shape smoke check or is missing."""


class PatternValidationError(PatternCoreError):
    """Raised when one or more pattern records violate schema or semantic rules."""

    def __init__(self, problems: list[str]) -> None:
        self.problems = tuple(problems)
        super().__init__("\n".join(problems))


class SnapshotError(PatternCoreError):
    """Raised when a Git or worktree snapshot cannot be opened or read."""


class ConfigError(PatternCoreError):
    """Raised when a project .pattern-core.json configuration is invalid."""


@dataclass(frozen=True)
class Comment:
    line: int
    end_line: int
    column: int
    text: str
    standalone: bool = True


@dataclass(frozen=True)
class ParseErrorSpan:
    line: int
    end_line: int
    text: str


@dataclass(frozen=True)
class ParsedFile:
    path: str
    language: str
    source: str
    root: Any
    comments: tuple[Comment, ...]
    parse_errors: tuple[ParseErrorSpan, ...] = ()


@dataclass(frozen=True)
class Declaration:
    path: str
    language: str
    kind: str
    owner: str | None
    name: str
    parameters: tuple[str, ...] | None
    start: int
    end: int
    text: str
    fingerprint: str


@dataclass(frozen=True)
class Selector:
    path: str
    symbol: str
    kind: str | None = None
    owner: str | None = None
    parameters: tuple[str, ...] | None = None


@dataclass(frozen=True)
class AnchorResult:
    status: AnchorStatus
    declaration: Declaration | None
    issue: str | None = None


@dataclass(frozen=True)
class Advisory:
    summary: str
    rework: tuple[str, ...]
    gaming: str | None = None
    allowed_when: str | None = None


@dataclass(frozen=True)
class RoleSpec:
    name: str
    does: str
    note: str | None = None


@dataclass(frozen=True)
class PatternRecord:
    id: str
    version: int
    name: str
    domain: Domain
    polarity: Polarity
    default_level: Level
    tags: tuple[str, ...]
    claim: str
    rationale: str | None
    source_meta: str | None
    epistemic_limit: str
    advisory: Advisory
    roles: tuple[RoleSpec, ...]
    matchers: dict[str, dict[str, Any]]
    examples: dict[str, dict[str, Any]]
    dictionary: str
    source: str
    ra: dict[str, Any] | None = None
    tq: dict[str, Any] | None = None


@dataclass(frozen=True)
class Match:
    pattern_id: str
    pattern_version: int
    name: str
    domain: Domain
    polarity: Polarity
    level: Level
    language: str
    dictionary: str
    source: str
    variant: str
    path: str
    line: int
    end_line: int
    text: str
    captures: dict[str, str | list[str]]
    roles: dict[str, tuple[int, str]]
    anchor: Declaration | None
    suppression_reason: str | None = None


@dataclass(frozen=True)
class Diagnostic:
    code: DiagnosticCode
    level: Level
    path: str
    line: int
    message: str


@dataclass(frozen=True)
class SkippedFile:
    path: str
    reason: str


@dataclass(frozen=True)
class ScanResult:
    matches: tuple[Match, ...]
    suppressed: tuple[Match, ...]
    diagnostics: tuple[Diagnostic, ...]
    skipped: tuple[SkippedFile, ...]


@dataclass(frozen=True)
class VerificationFailure:
    pattern_id: str
    language: str
    detail: str


@dataclass(frozen=True)
class VerificationReport:
    checked: int
    failures: tuple[VerificationFailure, ...]

    @property
    def ok(self) -> bool:
        return not self.failures
