"""Project allow configuration and inline suppression parsing and validation."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from fnmatch import fnmatch
import json
from pathlib import Path
import re
from typing import Any

from .registry import PatternRegistry
from .types import Comment, ConfigError, Diagnostic, Level, Match


_VALID_LEVELS = frozenset({"off", "error", "advisory", "info"})
_DOWNGRADE_LEVELS = frozenset({"off", "advisory"})
_ALPHA_WORD_RE = re.compile(r"[A-Za-z]+")


def _strip_comment_delimiters(text: str) -> str:
    body = text.strip()
    if body.startswith("///"):
        return body[3:].strip()
    if body.startswith("//"):
        return body[2:].strip()
    if body.startswith("#"):
        return body[1:].strip()
    if body.startswith("/*") and body.endswith("*/"):
        return body[2:-2].strip()
    return body


def _glob_matches(path: str, pattern: str) -> bool:
    if fnmatch(path, pattern):
        return True
    if pattern.startswith("**/") and fnmatch(path, pattern[3:]):
        return True
    return False


@dataclass(frozen=True)
class AllowConfig:
    exclude_globs: tuple[str, ...] = ()
    lexicon_files: tuple[str, ...] = ("docs/lexicon.md", "LEXICON.md")
    rule_levels: dict[str, str] | None = None
    rule_reasons: dict[str, str] | None = None
    allow_paths: dict[str, tuple[str, ...]] | None = None

    @classmethod
    def load(cls, path: Path | str) -> AllowConfig:
        p = Path(path)
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ConfigError(f"{p}: failed to read config ({exc})") from exc
        if not isinstance(raw, dict) or raw.get("schema") != 1:
            raise ConfigError(f"{p}: config must be a JSON object with schema=1")

        allowed_top = {"schema", "exclude_globs", "lexicon_files", "rules", "allow_paths"}
        unknown = set(raw.keys()) - allowed_top
        if unknown:
            raise ConfigError(f"{p}: unexpected config keys {sorted(unknown)}")

        exclude = tuple(raw.get("exclude_globs", ()))
        if not all(isinstance(g, str) and g for g in exclude):
            raise ConfigError(f"{p}: exclude_globs must contain non-empty strings")

        lexicons = tuple(raw.get("lexicon_files", ("docs/lexicon.md", "LEXICON.md")))
        if not all(isinstance(f, str) and f for f in lexicons):
            raise ConfigError(f"{p}: lexicon_files must contain non-empty strings")

        rule_levels: dict[str, str] = {}
        rule_reasons: dict[str, str] = {}
        raw_rules = raw.get("rules", {})
        if not isinstance(raw_rules, dict):
            raise ConfigError(f"{p}: rules must be a JSON object")
        for rule_id, entry in raw_rules.items():
            if not isinstance(entry, dict):
                raise ConfigError(f"{p}: rules.{rule_id} must be an object")
            level = entry.get("level")
            if level not in _VALID_LEVELS:
                raise ConfigError(f"{p}: rules.{rule_id}.level must be one of {sorted(_VALID_LEVELS)}")
            reason = entry.get("reason")
            if level in _DOWNGRADE_LEVELS and (not isinstance(reason, str) or not reason.strip()):
                raise ConfigError(
                    f"{p}: rules.{rule_id} downgrades level to {level!r} without a non-empty reason"
                )
            rule_levels[rule_id] = level
            if isinstance(reason, str) and reason.strip():
                rule_reasons[rule_id] = reason.strip()

        allow_paths: dict[str, tuple[str, ...]] = {}
        raw_allow_paths = raw.get("allow_paths", {})
        if not isinstance(raw_allow_paths, dict):
            raise ConfigError(f"{p}: allow_paths must be a JSON object")
        for rule_id, globs in raw_allow_paths.items():
            if not isinstance(globs, list) or not all(isinstance(g, str) and g for g in globs):
                raise ConfigError(f"{p}: allow_paths.{rule_id} must be an array of non-empty path globs")
            allow_paths[rule_id] = tuple(globs)

        return cls(
            exclude_globs=exclude,
            lexicon_files=lexicons,
            rule_levels=rule_levels,
            rule_reasons=rule_reasons,
            allow_paths=allow_paths,
        )

    def is_excluded(self, path: str) -> bool:
        return any(_glob_matches(path, g) for g in self.exclude_globs)

    def level_override(self, pattern_id: str) -> str | None:
        if not self.rule_levels:
            return None
        return self.rule_levels.get(pattern_id)

    def rule_reason(self, pattern_id: str) -> str | None:
        if not self.rule_reasons:
            return None
        return self.rule_reasons.get(pattern_id)

    def is_path_allowed(self, pattern_id: str, path: str) -> bool:
        if not self.allow_paths:
            return False
        globs = self.allow_paths.get(pattern_id, ())
        return any(_glob_matches(path, g) for g in globs)


@dataclass(frozen=True)
class InlineSuppression:
    pattern_id: str
    reason: str
    line: int
    end_line: int
    prefix: str


def _parse_directives(
    comments: Sequence[Comment],
    path: str,
    registry: PatternRegistry,
    legacy_prefixes: Sequence[str],
) -> tuple[list[InlineSuppression], list[Diagnostic]]:
    prefixes = ("pattern-core", *legacy_prefixes)
    prefix_alt = "|".join(re.escape(p) for p in prefixes)
    directive_re = re.compile(rf"^(?P<prefix>{prefix_alt}):\s*allow(?:\s+(?P<rest>.*))?\Z", re.DOTALL)

    valid: list[InlineSuppression] = []
    diagnostics: list[Diagnostic] = []

    for comment in comments:
        body = _strip_comment_delimiters(comment.text)
        m = directive_re.match(body)
        if not m:
            continue
        rest = (m.group("rest") or "").strip()
        if "\n" in rest:
            diagnostics.append(
                Diagnostic(
                    code="invalid-suppression",
                    level="error",
                    path=path,
                    line=comment.line,
                    message="inline suppression reason must be single-line",
                )
            )
            continue
        parts = rest.split(None, 1)
        if not parts:
            diagnostics.append(
                Diagnostic(
                    code="invalid-suppression",
                    level="error",
                    path=path,
                    line=comment.line,
                    message="inline suppression is missing pattern id and reason",
                )
            )
            continue
        pattern_id = parts[0]
        reason = parts[1].strip() if len(parts) > 1 else ""
        if pattern_id == "parse-error":
            diagnostics.append(
                Diagnostic(
                    code="invalid-suppression",
                    level="error",
                    path=path,
                    line=comment.line,
                    message="parse-error cannot be suppressed",
                )
            )
            continue
        if pattern_id not in registry:
            diagnostics.append(
                Diagnostic(
                    code="invalid-suppression",
                    level="error",
                    path=path,
                    line=comment.line,
                    message=f"unknown pattern id {pattern_id!r} in inline suppression",
                )
            )
            continue
        words = _ALPHA_WORD_RE.findall(reason)
        if len(words) < 3:
            diagnostics.append(
                Diagnostic(
                    code="invalid-suppression",
                    level="error",
                    path=path,
                    line=comment.line,
                    message=(
                        f"suppression reason for {pattern_id!r} must contain at least three "
                        f"alphabetic words, got {reason!r}"
                    ),
                )
            )
            continue
        valid.append(
            InlineSuppression(
                pattern_id=pattern_id,
                reason=reason,
                line=comment.line,
                end_line=comment.end_line,
                prefix=m.group("prefix"),
            )
        )

    return valid, diagnostics


def apply_suppressions(
    matches: Sequence[Match],
    comments: Sequence[Comment],
    path: str,
    registry: PatternRegistry,
    *,
    allow_config: AllowConfig | None = None,
    legacy_prefixes: Sequence[str] = ("tq",),
) -> tuple[list[Match], list[Match], list[Diagnostic]]:
    valid_directives, diagnostics = _parse_directives(comments, path, registry, legacy_prefixes)
    used_indices: set[int] = set()
    kept: list[Match] = []
    suppressed: list[Match] = []

    for match in matches:
        # Config-level rule "off" or path allowlist moves matches to suppressed with explicit provenance.
        if allow_config is not None:
            level_override = allow_config.level_override(match.pattern_id)
            if level_override == "off":
                reason = allow_config.rule_reason(match.pattern_id) or "disabled by .pattern-core.json"
                suppressed.append(_with_suppression(match, reason))
                continue
            if allow_config.is_path_allowed(match.pattern_id, path):
                suppressed.append(_with_suppression(match, f"allowed by .pattern-core.json allow_paths for {path}"))
                continue
            if level_override in ("error", "advisory", "info"):
                match = _with_level(match, level_override)  # type: ignore[arg-type]

        matched_idx = None
        for idx, directive in enumerate(valid_directives):
            if directive.pattern_id != match.pattern_id:
                continue
            if directive.line == match.line or directive.end_line == match.line - 1:
                matched_idx = idx
                break
        if matched_idx is not None:
            used_indices.add(matched_idx)
            suppressed.append(_with_suppression(match, valid_directives[matched_idx].reason))
        else:
            kept.append(match)

    for idx, directive in enumerate(valid_directives):
        if idx not in used_indices:
            diagnostics.append(
                Diagnostic(
                    code="unused-suppression",
                    level="advisory",
                    path=path,
                    line=directive.line,
                    message=f"unused suppression for {directive.pattern_id!r}",
                )
            )

    return kept, suppressed, diagnostics


def _with_suppression(match: Match, reason: str) -> Match:
    return Match(
        pattern_id=match.pattern_id,
        pattern_version=match.pattern_version,
        name=match.name,
        domain=match.domain,
        polarity=match.polarity,
        level=match.level,
        language=match.language,
        dictionary=match.dictionary,
        source=match.source,
        variant=match.variant,
        path=match.path,
        line=match.line,
        end_line=match.end_line,
        text=match.text,
        captures=match.captures,
        roles=match.roles,
        anchor=match.anchor,
        suppression_reason=reason,
    )


def _with_level(match: Match, level: Level) -> Match:
    return Match(
        pattern_id=match.pattern_id,
        pattern_version=match.pattern_version,
        name=match.name,
        domain=match.domain,
        polarity=match.polarity,
        level=level,
        language=match.language,
        dictionary=match.dictionary,
        source=match.source,
        variant=match.variant,
        path=match.path,
        line=match.line,
        end_line=match.end_line,
        text=match.text,
        captures=match.captures,
        roles=match.roles,
        anchor=match.anchor,
        suppression_reason=match.suppression_reason,
    )
