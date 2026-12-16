"""AST rule matching and repository scanning over pinned or working-tree snapshots."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
import re
from typing import Any

from .languages import (
    index_declarations,
    language_for_path,
    language_spec,
    line_range,
    parse_source,
)
from .registry import PatternRegistry
from .snapshots import GitSnapshot, WorktreeSnapshot
from .suppressions import AllowConfig, apply_suppressions
from .types import (
    Diagnostic,
    Match,
    ParsedFile,
    PatternRecord,
    ScanResult,
    SkippedFile,
    SnapshotError,
)


_CAPTURE_RE = re.compile(r"(\${1,3})([A-Z][A-Z0-9_]*)")


def _query_strings(value: Any):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, inner in value.items():
            if key in ("pattern", "context") and isinstance(inner, str):
                yield inner
            elif not isinstance(inner, str):
                yield from _query_strings(inner)
    elif isinstance(value, list):
        for inner in value:
            yield from _query_strings(inner)


def _metavariables_in(config: dict[str, Any]) -> tuple[tuple[str, str], ...]:
    found = (
        match
        for text in _query_strings(config)
        for match in _CAPTURE_RE.findall(text)
    )
    return tuple(dict.fromkeys(found))


def _matcher_configs(matcher: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    if matcher.get("declared_only") is True:
        return []
    if "variants" in matcher:
        configs: list[tuple[str, dict[str, Any]]] = []
        for variant in matcher["variants"]:
            configs.append((variant["id"], _single_config(variant)))
        return configs
    return [("default", _single_config(matcher))]


def _single_config(spec: dict[str, Any]) -> dict[str, Any]:
    rule = {"pattern": spec["pattern"]} if "pattern" in spec else spec["rule"]
    cfg: dict[str, Any] = {"rule": rule}
    if "constraints" in spec:
        cfg["constraints"] = spec["constraints"]
    if "utils" in spec:
        cfg["utils"] = spec["utils"]
    return cfg


def _extract_captures(
    node: Any,
    metavars: tuple[tuple[str, str], ...],
) -> tuple[dict[str, str | list[str]], dict[str, tuple[int, str]]]:
    captures: dict[str, str | list[str]] = {}
    role_spans: dict[str, tuple[int, str]] = {}
    for prefix, name in metavars:
        if prefix == "$$$":
            parts = node.get_multiple_matches(name)
            captures[name] = [p.text() for p in parts]
            if parts:
                role_spans[name] = (line_range(parts[0])[0], ", ".join(p.text() for p in parts))
        else:
            hit = node.get_match(name)
            if hit is not None:
                captures[name] = hit.text()
                role_spans[name] = (line_range(hit)[0], hit.text())
    return captures, role_spans


def _match_pattern(
    parsed: ParsedFile,
    pattern: PatternRecord,
    get_decl_index: Any,
) -> list[Match]:
    matcher = pattern.matchers.get(parsed.language)
    if matcher is None:
        return []
    role_names = {r.name for r in pattern.roles}
    out: list[Match] = []
    for variant_id, cfg in _matcher_configs(matcher):
        metavars = _metavariables_in(cfg)
        try:
            nodes = parsed.root.find_all(config=cfg)
        except (ValueError, RuntimeError) as exc:
            raise ValueError(f"{pattern.dictionary} pattern {pattern.id} ({parsed.language}): {exc}") from exc
        for node in nodes:
            start, end = line_range(node)
            captures, role_spans = _extract_captures(node, metavars)
            roles = {k: v for k, v in role_spans.items() if k in role_names}
            anchor = get_decl_index().enclosing(start, end)
            out.append(
                Match(
                    pattern_id=pattern.id,
                    pattern_version=pattern.version,
                    name=pattern.name,
                    domain=pattern.domain,
                    polarity=pattern.polarity,
                    level=pattern.default_level,
                    language=parsed.language,
                    dictionary=pattern.dictionary,
                    source=pattern.source,
                    variant=variant_id,
                    path=parsed.path,
                    line=start,
                    end_line=end,
                    text=node.text(),
                    captures=captures,
                    roles=roles,
                    anchor=anchor,
                )
            )
    return out


def match_file(
    parsed: ParsedFile,
    registry: PatternRegistry,
    *,
    allow_config: AllowConfig | None = None,
    legacy_prefixes: Sequence[str] = ("tq",),
) -> ScanResult:
    diagnostics: list[Diagnostic] = [
        Diagnostic(
            code="parse-error",
            level="error",
            path=parsed.path,
            line=err.line,
            message=f"syntax error near {err.text!r}",
        )
        for err in parsed.parse_errors
    ]

    patterns = registry.for_language(parsed.language)
    cached_index = None

    def get_decl_index():
        nonlocal cached_index
        if cached_index is None:
            cached_index = index_declarations(parsed)
        return cached_index

    raw_matches: list[Match] = []
    for pattern in patterns:
        raw_matches.extend(_match_pattern(parsed, pattern, get_decl_index))

    raw_matches.sort(key=lambda m: (m.line, m.end_line, m.pattern_id, m.variant))
    kept, suppressed, supp_diags = apply_suppressions(
        raw_matches,
        parsed.comments,
        parsed.path,
        registry,
        allow_config=allow_config,
        legacy_prefixes=legacy_prefixes,
    )
    diagnostics.extend(supp_diags)
    diagnostics.sort(key=lambda d: (d.line, d.code))
    return ScanResult(
        matches=tuple(kept),
        suppressed=tuple(suppressed),
        diagnostics=tuple(diagnostics),
        skipped=(),
    )


def _matches_path_filter(path: str, filters: Collection[str]) -> bool:
    for f in filters:
        norm = f.strip("/")
        if not norm or path == norm or path.startswith(norm + "/"):
            return True
    return False


def scan(
    target: GitSnapshot | WorktreeSnapshot,
    registry: PatternRegistry,
    *,
    paths: Collection[str] | None = None,
    changed_lines: Mapping[str, set[int]] | None = None,
    allow_config: AllowConfig | None = None,
    legacy_prefixes: Sequence[str] = ("tq",),
) -> ScanResult:
    active_languages = {lang for p in registry.patterns for lang in p.matchers}
    all_paths = sorted(target.paths)
    selected: list[str] = []
    skipped: list[SkippedFile] = []

    for path in all_paths:
        if paths is not None and not _matches_path_filter(path, paths):
            continue
        if changed_lines is not None and path not in changed_lines:
            continue
        if allow_config is not None and allow_config.is_excluded(path):
            skipped.append(SkippedFile(path=path, reason="excluded by .pattern-core.json"))
            continue
        lang = language_for_path(path)
        if lang is None or lang not in active_languages:
            continue
        selected.append(path)

    target.preload(selected)

    matches: list[Match] = []
    suppressed: list[Match] = []
    diagnostics: list[Diagnostic] = []

    for path in selected:
        lang = language_for_path(path)
        assert lang is not None
        try:
            blob = target.read_bytes(path)
            source = language_spec(lang).decode(blob)
        except (OSError, UnicodeDecodeError, SnapshotError) as exc:
            skipped.append(SkippedFile(path=path, reason=f"unreadable: {exc}"))
            continue
        parsed = parse_source(source, lang, path=path)
        file_result = match_file(
            parsed,
            registry,
            allow_config=allow_config,
            legacy_prefixes=legacy_prefixes,
        )
        line_filter = changed_lines.get(path) if changed_lines is not None else None
        if line_filter is not None:
            matches.extend(
                m for m in file_result.matches if any(m.line <= ln <= m.end_line for ln in line_filter)
            )
            suppressed.extend(
                m for m in file_result.suppressed if any(m.line <= ln <= m.end_line for ln in line_filter)
            )
        else:
            matches.extend(file_result.matches)
            suppressed.extend(file_result.suppressed)
        diagnostics.extend(file_result.diagnostics)

    return ScanResult(
        matches=tuple(matches),
        suppressed=tuple(suppressed),
        diagnostics=tuple(diagnostics),
        skipped=tuple(skipped),
    )
