"""Command-line interface for pattern-core: list, verify, and scan."""

from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import sys
from typing import Sequence

from .handoff import format_model_handoff
from .languages import language_for_path, language_spec
from .registry import load_registry
from .scanner import scan
from .snapshots import GitSnapshot, WorktreeSnapshot
from .suppressions import AllowConfig
from .types import Match, PatternCoreError


def _add_registry_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--project", action="append", type=Path, help="Project pattern file, bundle, or directory")
    parser.add_argument("--personal", action="append", type=Path, help="Personal pattern file, bundle, or directory")
    parser.add_argument("--no-builtin", action="store_true", help="Do not load built-in patterns")
    parser.add_argument("--domain", action="append", dest="domains", choices=["code", "test"])
    parser.add_argument("--polarity", action="append", dest="polarities", choices=["good", "bad", "advisory"])
    parser.add_argument("--lang", action="append", dest="languages")


def _load_from_args(args: argparse.Namespace):
    return load_registry(
        builtin=not args.no_builtin,
        project=args.project,
        personal=args.personal,
        domains=args.domains,
        polarities=args.polarities,
        languages=args.languages,
    )


def _match_to_dict(m: Match) -> dict:
    return {
        "pattern_id": m.pattern_id,
        "pattern_version": m.pattern_version,
        "name": m.name,
        "domain": m.domain,
        "polarity": m.polarity,
        "level": m.level,
        "language": m.language,
        "dictionary": m.dictionary,
        "source": m.source,
        "variant": m.variant,
        "path": m.path,
        "line": m.line,
        "end_line": m.end_line,
        "text": m.text,
        "captures": m.captures,
        "anchor": None
        if m.anchor is None
        else {
            "kind": m.anchor.kind,
            "owner": m.anchor.owner,
            "name": m.anchor.name,
            "fingerprint": m.anchor.fingerprint,
        },
        "suppression_reason": m.suppression_reason,
    }


def _cmd_list(args: argparse.Namespace) -> int:
    registry = _load_from_args(args)
    if args.json:
        payload = [
            {
                "id": p.id,
                "version": p.version,
                "name": p.name,
                "domain": p.domain,
                "polarity": p.polarity,
                "default_level": p.default_level,
                "languages": sorted(p.matchers.keys()),
                "dictionary": p.dictionary,
            }
            for p in registry.patterns
        ]
        print(json.dumps(payload, indent=2))
        return 0
    for p in registry.patterns:
        langs = ",".join(sorted(p.matchers.keys()))
        print(f"{p.id:34s} {p.domain:4s} {p.polarity:8s} {p.default_level:8s} [{langs}] ({p.dictionary})")
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    from .verify import verify_registry

    registry = _load_from_args(args)
    report = verify_registry(registry, languages=args.languages)
    if args.json:
        print(
            json.dumps(
                {
                    "ok": report.ok,
                    "checked": report.checked,
                    "failures": [
                        {"pattern_id": f.pattern_id, "language": f.language, "detail": f.detail}
                        for f in report.failures
                    ],
                },
                indent=2,
            )
        )
    elif report.ok:
        print(f"OK: verified {report.checked} pattern-language matchers across {len(registry.patterns)} patterns.")
    else:
        for f in report.failures:
            print(f"FAIL {f.pattern_id} [{f.language}]: {f.detail}")
    return 0 if report.ok else 1


def _cmd_scan(args: argparse.Namespace) -> int:
    registry = _load_from_args(args)
    target_path = Path(args.target)
    snapshot = GitSnapshot(target_path, args.rev) if args.rev else WorktreeSnapshot(target_path, paths=args.paths)

    allow_config = None
    if args.config is not None:
        allow_config = AllowConfig.load(args.config)
    elif args.rev is None and target_path.is_dir():
        default_cfg = target_path / ".pattern-core.json"
        if default_cfg.is_file():
            allow_config = AllowConfig.load(default_cfg)

    result = scan(
        snapshot,
        registry,
        paths=args.paths,
        allow_config=allow_config,
    )

    if args.format == "json":
        print(
            json.dumps(
                {
                    "matches": [_match_to_dict(m) for m in result.matches],
                    "suppressed": [_match_to_dict(m) for m in result.suppressed],
                    "diagnostics": [
                        {
                            "code": d.code,
                            "level": d.level,
                            "path": d.path,
                            "line": d.line,
                            "message": d.message,
                        }
                        for d in result.diagnostics
                    ],
                    "skipped": [{"path": s.path, "reason": s.reason} for s in result.skipped],
                    "counts": dict(Counter(m.pattern_id for m in result.matches)),
                },
                indent=2,
            )
        )
    elif args.format == "handoff":
        lines_cache: dict[str, list[str]] = {}
        handoffs = []
        for m in result.matches:
            if m.path not in lines_cache:
                lang = language_for_path(m.path)
                raw = snapshot.read_bytes(m.path)
                lines_cache[m.path] = (language_spec(lang).decode(raw) if lang else raw.decode("utf-8")).splitlines()
            handoffs.append(
                format_model_handoff(
                    m,
                    registry.get(m.pattern_id),
                    lines_cache[m.path],
                    context_lines=args.context_lines,
                )
            )
        print(
            json.dumps(
                {
                    "schema": 1,
                    "handoffs": handoffs,
                    "suppressed_count": len(result.suppressed),
                    "diagnostics": [
                        {"code": d.code, "level": d.level, "path": d.path, "line": d.line, "message": d.message}
                        for d in result.diagnostics
                    ],
                },
                indent=2,
            )
        )
    else:
        for m in result.matches:
            print(f"{m.path}:{m.line}: [{m.level}] {m.pattern_id} - {m.name}")
        for d in result.diagnostics:
            print(f"{d.path}:{d.line}: [{d.level}] {d.code} - {d.message}")
        counts = Counter(m.pattern_id for m in result.matches)
        summary = ", ".join(f"{k}={v}" for k, v in sorted(counts.items())) or "none"
        print(
            f"Summary: matches={len(result.matches)} suppressed={len(result.suppressed)} "
            f"diagnostics={len(result.diagnostics)} ({summary})"
        )

    has_error = any(m.level == "error" for m in result.matches) or any(
        d.level == "error" for d in result.diagnostics
    )
    return 1 if has_error else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pattern-core", description="Shared AST scanner and pattern repository")
    sub = parser.add_subparsers(dest="command", required=True)

    p_list = sub.add_parser("list", help="List loaded patterns")
    _add_registry_args(p_list)
    p_list.add_argument("--json", action="store_true", help="Emit JSON output")
    p_list.set_defaults(func=_cmd_list)

    p_verify = sub.add_parser("verify", help="Verify every pattern against its own examples")
    _add_registry_args(p_verify)
    p_verify.add_argument("--json", action="store_true", help="Emit JSON output")
    p_verify.set_defaults(func=_cmd_verify)

    p_scan = sub.add_parser("scan", help="Scan a git revision or working tree")
    p_scan.add_argument("target", help="Repository or directory to scan")
    p_scan.add_argument("--rev", help="Git revision to scan instead of working tree")
    p_scan.add_argument("--path", action="append", dest="paths", help="Restrict scan to path or prefix")
    p_scan.add_argument("--config", type=Path, help="Path to .pattern-core.json config")
    p_scan.add_argument("--format", choices=["text", "json", "handoff"], default="text")
    p_scan.add_argument("--context-lines", type=int, default=5, help="Context lines for handoff snippets")
    _add_registry_args(p_scan)
    p_scan.set_defaults(func=_cmd_scan)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except PatternCoreError as exc:
        print(f"pattern-core: {exc}", file=sys.stderr)
        return 2
