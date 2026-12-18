"""Self-verification runner executing every pattern against its own examples."""

from __future__ import annotations

from collections.abc import Collection

from .languages import language_spec, parse_source
from .registry import PatternRegistry
from .scanner import match_file
from .suppressions import AllowConfig
from .types import PatternRecord, VerificationFailure, VerificationReport


def _verify_single_language(
    pattern: PatternRecord,
    language: str,
) -> list[VerificationFailure]:
    failures: list[VerificationFailure] = []
    matcher = pattern.matchers[language]
    if matcher.get("declared_only") is True:
        return failures

    single_registry = PatternRegistry((pattern,))
    lang_examples = pattern.examples.get(language, {})

    if pattern.polarity in ("bad", "advisory"):
        pos_key, neg_key = "bad", "good"
    else:
        pos_key, neg_key = "good", "non_match"

    positives = lang_examples.get(pos_key, [])
    negatives = lang_examples.get(neg_key, [])

    first_pos_code = None
    first_pos_line = None
    first_pos_config = None

    for idx, sample in enumerate(positives):
        code = sample["code"]
        try:
            parsed = parse_source(code, language, path=f"{pattern.id}:{language}:{pos_key}[{idx}]")
        except Exception as exc:
            failures.append(VerificationFailure(pattern.id, language, f"matcher/grammar error: {exc}"))
            return failures
        if parsed.parse_errors:
            failures.append(
                VerificationFailure(
                    pattern.id,
                    language,
                    f"{pos_key}[{idx}] has syntax error(s) at line {parsed.parse_errors[0].line}",
                )
            )
            continue
        try:
            result = match_file(parsed, single_registry, allow_config=AllowConfig(
                timeout_callees=tuple(sample.get("timeout_callees", ())),
            ))
        except Exception as exc:
            failures.append(VerificationFailure(pattern.id, language, f"matcher error: {exc}"))
            return failures
        if not result.matches:
            failures.append(
                VerificationFailure(
                    pattern.id,
                    language,
                    f"{pos_key}[{idx}] expected >= 1 match, got 0",
                )
            )
            continue
        if first_pos_code is None:
            first_pos_code = code
            first_pos_line = result.matches[0].line
            first_pos_config = AllowConfig(timeout_callees=tuple(sample.get("timeout_callees", ())))

        if "expect_lines" in sample:
            got_lines = sorted({m.line for m in result.matches})
            want_lines = sorted(sample["expect_lines"])
            if got_lines != want_lines:
                failures.append(
                    VerificationFailure(
                        pattern.id,
                        language,
                        f"{pos_key}[{idx}] expected lines {want_lines}, got {got_lines}",
                    )
                )
        if "expect_captures" in sample:
            got_caps = result.matches[0].captures
            for key, want_val in sample["expect_captures"].items():
                if got_caps.get(key) != want_val:
                    failures.append(
                        VerificationFailure(
                            pattern.id,
                            language,
                            f"{pos_key}[{idx}] capture {key!r}: expected {want_val!r}, got {got_caps.get(key)!r}",
                        )
                    )

    for idx, sample in enumerate(negatives):
        code = sample["code"]
        try:
            parsed = parse_source(code, language, path=f"{pattern.id}:{language}:{neg_key}[{idx}]")
        except Exception as exc:
            failures.append(VerificationFailure(pattern.id, language, f"matcher/grammar error: {exc}"))
            return failures
        if parsed.parse_errors:
            failures.append(
                VerificationFailure(
                    pattern.id,
                    language,
                    f"{neg_key}[{idx}] has syntax error(s) at line {parsed.parse_errors[0].line}",
                )
            )
            continue
        try:
            result = match_file(parsed, single_registry, allow_config=AllowConfig(
                timeout_callees=tuple(sample.get("timeout_callees", ())),
            ))
        except Exception as exc:
            failures.append(VerificationFailure(pattern.id, language, f"matcher error: {exc}"))
            return failures
        if result.matches:
            lines = [m.line for m in result.matches]
            failures.append(
                VerificationFailure(
                    pattern.id,
                    language,
                    f"{neg_key}[{idx}] expected 0 matches, got {len(result.matches)} at lines {lines}",
                )
            )

    if pattern.polarity in ("bad", "advisory") and first_pos_code is not None and first_pos_line is not None:
        prefix = language_spec(language).line_comment_prefix
        lines = first_pos_code.splitlines(keepends=True)
        target_line = lines[first_pos_line - 1]
        indent = target_line[: len(target_line) - len(target_line.lstrip(" \t"))]
        allow_line = f"{indent}{prefix} pattern-core: allow {pattern.id} verified inline suppression behavior\n"
        injected = "".join(lines[: first_pos_line - 1] + [allow_line] + lines[first_pos_line - 1 :])
        parsed_sup = parse_source(injected, language, path=f"{pattern.id}:{language}:suppression")
        if parsed_sup.parse_errors:
            failures.append(
                VerificationFailure(
                    pattern.id,
                    language,
                    f"suppression check produced syntax error at line {parsed_sup.parse_errors[0].line}",
                )
            )
        else:
            sup_res = match_file(parsed_sup, single_registry, allow_config=first_pos_config)
            if not sup_res.suppressed or sup_res.diagnostics:
                failures.append(
                    VerificationFailure(
                        pattern.id,
                        language,
                        "suppression check expected >=1 suppressed match and 0 diagnostics, "
                        f"got suppressed={len(sup_res.suppressed)} diagnostics={len(sup_res.diagnostics)}",
                    )
                )

    return failures


def verify_registry(
    registry: PatternRegistry,
    *,
    languages: Collection[str] | None = None,
) -> VerificationReport:
    lang_filter = {lang.lower() for lang in languages} if languages is not None else None
    failures: list[VerificationFailure] = []
    checked = 0

    for pattern in registry.patterns:
        for lang in sorted(pattern.matchers.keys()):
            if lang_filter is not None and lang not in lang_filter:
                continue
            checked += 1
            failures.extend(_verify_single_language(pattern, lang))

    return VerificationReport(checked=checked, failures=tuple(failures))
