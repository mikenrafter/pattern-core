"""Command-line interface for pattern-core: list, verify, and scan."""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import asdict, is_dataclass
import json
from pathlib import Path
import sys
from typing import Any, Sequence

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


def _to_json(value: Any) -> Any:
    if isinstance(value, Match):
        data = asdict(value)
        data.pop("roles", None)
        if value.anchor is not None:
            data["anchor"] = {
                "kind": value.anchor.kind,
                "owner": value.anchor.owner,
                "name": value.anchor.name,
                "fingerprint": value.anchor.fingerprint,
            }
        return data
    if is_dataclass(value) and not isinstance(value, type):
        return asdict(value)
    if isinstance(value, (list, tuple)):
        return [_to_json(item) for item in value]
    if isinstance(value, dict):
        return {k: _to_json(v) for k, v in value.items()}
    return value


def _print_json(payload: Any) -> None:
    print(json.dumps(_to_json(payload), indent=2))


def _cmd_list(args: argparse.Namespace) -> int:
    registry = _load_from_args(args)
    patterns = [p for p in registry.patterns
                if not args.trait or f"trait:{args.trait}" in p.tags]
    if args.json:
        _print_json(
            [
                {
                    "id": p.id,
                    "version": p.version,
                    "name": p.name,
                    "domain": p.domain,
                    "polarity": p.polarity,
                    "default_level": p.default_level,
                    "languages": sorted(p.matchers.keys()),
                    "dictionary": p.dictionary,
                    "traits": [t[6:] for t in p.tags if t.startswith("trait:")],
                }
                for p in patterns
            ]
        )
        return 0
    for p in patterns:
        langs = ",".join(sorted(p.matchers.keys()))
        print(f"{p.id:34s} {p.domain:4s} {p.polarity:8s} {p.default_level:8s} [{langs}] ({p.dictionary})")
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    from .verify import verify_registry

    registry = _load_from_args(args)
    report = verify_registry(registry, languages=args.languages)
    if args.json:
        _print_json({"ok": report.ok, "checked": report.checked, "failures": report.failures})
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
        legacy_prefixes=("tq",) if args.tq_alias else (),
    )

    if args.format == "json":
        _print_json(
            {
                "matches": result.matches,
                "suppressed": result.suppressed,
                "diagnostics": result.diagnostics,
                "skipped": result.skipped,
                "counts": dict(Counter(m.pattern_id for m in result.matches)),
            }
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
        _print_json(
            {
                "schema": 1,
                "handoffs": handoffs,
                "suppressed_count": len(result.suppressed),
                "diagnostics": result.diagnostics,
            }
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


def _cmd_standards(args: argparse.Namespace) -> int:
    from .standards import analyze, source_language

    if args.stream:
        for row in sys.stdin:
            request = json.loads(row)
            report = analyze(request['text'], request['language'], path=request.get('path', '<stdin>'))
            print(json.dumps(_to_json(report)), flush=True)
        return 0
    snapshot = GitSnapshot(args.repo, args.rev, include_unknown=True) if args.rev else WorktreeSnapshot(args.repo, paths=args.paths or None, include_unknown=True)
    paths = sorted(snapshot.paths)
    if args.paths:
        filters = [snapshot.normalize_path_filter(p) for p in args.paths]
        paths = [p for p in paths if any(p == f or p.startswith(f.rstrip('/') + '/') for f in filters)]
    reports = {}
    failed = False
    # Bound blob retention for repositories with many large source files.
    for offset in range(0, len(paths), 64):
        batch = paths[offset:offset + 64]
        snapshot.preload(batch)
        for path in batch:
            blob = snapshot.read_bytes(path)
            language = source_language(path, blob)
            if language is None:
                continue
            source = language_spec(language).decode(blob)
            report = analyze(source, language, path=path)
            reports[path] = report
            failed |= bool(report.errors)
        snapshot.release(batch)
    _print_json({'files': reports})
    return 1 if failed else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pattern-core", description="Shared AST scanner and pattern repository")
    sub = parser.add_subparsers(dest="command", required=True)

    p_standards = sub.add_parser('standards', help='Classify Dart/Python declarations and physical lines')
    p_standards.add_argument('--repo', type=Path, default=Path('.'))
    p_standards.add_argument('--rev')
    p_standards.add_argument('--stream', action='store_true', help='Read JSON text/language requests, one per line')
    p_standards.add_argument('paths', nargs='*')
    p_standards.set_defaults(func=_cmd_standards)

    p_list = sub.add_parser("list", help="List loaded patterns")
    _add_registry_args(p_list)
    p_list.add_argument("--json", action="store_true", help="Emit JSON output")
    p_list.add_argument("--trait", metavar="NAME",
                        help="Only patterns holding this trait (see docs/traits.md)")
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
    p_scan.add_argument("--tq-alias", action="store_true", help="Also read `tq: allow` comments (bare ids map to tq.<id>)")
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
    except Exception as exc:
        print(f"pattern-core: internal error: {exc}", file=sys.stderr)
        return 3
