"""Language specifications, grammar smoke probes, parsing, and declaration anchors."""

from __future__ import annotations

from functools import cache
from hashlib import sha256
import io
import os
from pathlib import Path
import re
import tokenize
from typing import Any, Protocol

from ast_grep_py import SgRoot, register_dynamic_language

from .types import (
    AnchorResult,
    Comment,
    Declaration,
    GrammarMismatchError,
    ParseErrorSpan,
    ParsedFile,
    Selector,
    SnapshotError,
)


_DART_IDENT = r"[A-Za-z_$][A-Za-z0-9_$]*"
_DART_SYMBOL_RE = re.compile(
    rf"(?:(?P<owner>{_DART_IDENT})\.)?(?:(?P<accessor>get|set) )?(?P<name>{_DART_IDENT})\Z",
    re.ASCII,
)
_JAVA_IDENT_RE = re.compile(r"[A-Za-z_$][\w$]*\Z", re.ASCII)
_PY_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z", re.ASCII)


def fingerprint_text(text: str) -> str:
    return sha256(text.encode("utf-8")).hexdigest()


def line_range(node: Any) -> tuple[int, int]:
    span = node.range()
    start = span.start.line + 1
    end = span.end.line + int(span.end.column != 0)
    return start, max(start, end)


class DeclarationIndex:
    """Indexed declarations for one parsed file."""

    def __init__(self, declarations: tuple[Declaration, ...]) -> None:
        self.declarations = declarations

    def enclosing(self, line: int, end_line: int) -> Declaration | None:
        containing = [d for d in self.declarations if d.start <= line and d.end >= end_line]
        if not containing:
            return None
        containing.sort(key=lambda d: (d.end - d.start, -d.start))
        return containing[0]


class LanguageSpec(Protocol):
    name: str
    suffixes: tuple[str, ...]
    ast_grep_language: str
    comment_kinds: tuple[str, ...]
    comment_prefixes: tuple[str, ...]
    line_comment_prefix: str
    smoke_source: str

    def smoke_check(self, root: Any) -> None: ...
    def decode(self, blob: bytes) -> str: ...
    def index_declarations(self, parsed: ParsedFile) -> DeclarationIndex: ...
    def validate_selector(self, selector: Selector) -> None: ...
    def resolve_selector(self, index: DeclarationIndex, selector: Selector) -> AnchorResult: ...
    def context_wrapper(self, snippet: str) -> tuple[str, str] | None: ...


def _has_parse_errors(root: Any) -> tuple[ParseErrorSpan, ...]:
    errors: list[ParseErrorSpan] = []
    for node in root.find_all(kind="ERROR"):
        start, end = line_range(node)
        errors.append(ParseErrorSpan(line=start, end_line=end, text=node.text()[:120]))
    for node in root.find_all(regex="^$"):
        if node.parent() is not None and node.is_leaf():
            start, end = line_range(node)
            errors.append(ParseErrorSpan(line=start, end_line=end, text=f"missing {node.kind()!r}"))
    errors.sort(key=lambda e: (e.line, e.end_line))
    return tuple(errors)


def _extract_comments(root: Any, comment_kinds: tuple[str, ...], source: str) -> tuple[Comment, ...]:
    if not comment_kinds:
        return ()
    rule = {"kind": comment_kinds[0]} if len(comment_kinds) == 1 else {"any": [{"kind": k} for k in comment_kinds]}
    lines = source.splitlines()
    found: list[Comment] = []
    for node in root.find_all(config={"rule": rule}):
        span = node.range()
        start, end = line_range(node)
        col = span.start.column + 1
        start_line = lines[start - 1] if 1 <= start <= len(lines) else ""
        end_idx = span.end.line if span.end.column != 0 else max(0, span.end.line - 1)
        end_line = lines[end_idx] if 0 <= end_idx < len(lines) else ""
        before = start_line[: span.start.column]
        after = "" if span.end.column == 0 else end_line[span.end.column :]
        standalone = not before.strip() and not after.strip()
        found.append(Comment(line=start, end_line=end, column=col, text=node.text(), standalone=standalone))
    found.sort(key=lambda c: (c.line, c.column))
    return tuple(found)


def _select_unique(matches: list[Declaration], selector: Selector) -> AnchorResult:
    if not matches:
        return AnchorResult("missing", None, f"symbol {selector.symbol!r} not found in {selector.path}")
    if len(matches) > 1:
        return AnchorResult("ambiguous", None, f"symbol {selector.symbol!r} matched {len(matches)} declarations")
    return AnchorResult("resolved", matches[0])


class _JavaSpec:
    name = "java"
    suffixes = (".java",)
    ast_grep_language = "java"
    comment_kinds = ("line_comment", "block_comment")
    comment_prefixes = ("//", "/*")
    line_comment_prefix = "//"
    smoke_source = "class A { void f() { foo.bar(1); } }\n"

    def smoke_check(self, root: Any) -> None:
        if root.kind() != "program" or _has_parse_errors(root):
            raise GrammarMismatchError(f"Java grammar mismatch: root kind {root.kind()!r}")
        if not root.find_all(kind="method_declaration") or not root.find_all(kind="method_invocation"):
            raise GrammarMismatchError("Java grammar mismatch: missing method_declaration or method_invocation")

    def decode(self, blob: bytes) -> str:
        return blob.decode("utf-8")

    def index_declarations(self, parsed: ParsedFile) -> DeclarationIndex:
        entries: list[Declaration] = []
        type_kinds = {
            "class_declaration": "class",
            "interface_declaration": "interface",
            "enum_declaration": "enum",
            "record_declaration": "record",
        }

        def make_decl(node: Any, kind: str, owner: str | None, name: str, params: tuple[str, ...] | None) -> Declaration:
            start, end = line_range(node)
            text = node.text()
            return Declaration(
                path=parsed.path,
                language=self.name,
                kind=kind,
                owner=owner,
                name=name,
                parameters=params,
                start=start,
                end=end,
                text=text,
                fingerprint=fingerprint_text(text),
            )

        def param_types(node: Any) -> tuple[str, ...] | None:
            params_node = node.field("parameters")
            if params_node is None:
                return None
            out: list[str] = []
            for child in params_node.children():
                if child.kind() in ("formal_parameter", "spread_parameter"):
                    t = child.field("type")
                    out.append(t.text() if t is not None else child.text())
            return tuple(out)

        def walk_body(node: Any, owner: str | None) -> None:
            for child in node.children():
                k = child.kind()
                if k in type_kinds:
                    name_node = child.field("name")
                    if name_node is None:
                        continue
                    type_name = name_node.text()
                    qualified_owner = f"{owner}.{type_name}" if owner else type_name
                    entries.append(make_decl(child, type_kinds[k], owner, type_name, None))
                    body = child.field("body")
                    if body is not None:
                        walk_body(body, qualified_owner)
                elif k == "method_declaration":
                    name_node = child.field("name")
                    if name_node is not None:
                        entries.append(make_decl(child, "method", owner, name_node.text(), param_types(child)))
                elif k in ("constructor_declaration", "compact_constructor_declaration"):
                    name_node = child.field("name")
                    if name_node is not None:
                        entries.append(make_decl(child, "constructor", owner, name_node.text(), param_types(child)))
                elif k == "field_declaration":
                    for decl in child.children():
                        if decl.kind() == "variable_declarator" and (n := decl.field("name")) is not None:
                            entries.append(make_decl(child, "field", owner, n.text(), None))

        walk_body(parsed.root, None)
        return DeclarationIndex(tuple(entries))

    def validate_selector(self, selector: Selector) -> None:
        if not _JAVA_IDENT_RE.fullmatch(selector.symbol):
            raise ValueError(f"{selector.path}: expected a Java identifier, got {selector.symbol!r}")

    def resolve_selector(self, index: DeclarationIndex, selector: Selector) -> AnchorResult:
        self.validate_selector(selector)
        matches = [
            d
            for d in index.declarations
            if d.name == selector.symbol
            and (selector.kind is None or d.kind == selector.kind)
            and (selector.owner is None or d.owner == selector.owner)
            and (selector.parameters is None or d.parameters == selector.parameters)
        ]
        return _select_unique(matches, selector)

    def context_wrapper(self, snippet: str) -> tuple[str, str] | None:
        return None


class _DartSpec:
    name = "dart"
    suffixes = (".dart",)
    ast_grep_language = "dart"
    comment_kinds = ("comment", "block_comment")
    comment_prefixes = ("//", "/*")
    line_comment_prefix = "//"
    smoke_source = "class A { void f() { foo.bar(1); } }\n"

    _TYPE_KINDS = {
        "class_declaration": "class",
        "mixin_declaration": "mixin",
        "enum_declaration": "enum",
        "extension_declaration": "extension",
        "extension_type_declaration": "extension_type",
    }
    _MEMBER_SIGNATURES = {
        "function_signature": "method",
        "getter_signature": "getter",
        "setter_signature": "setter",
        "constructor_signature": "constructor",
        "constant_constructor_signature": "constructor",
        "factory_constructor_signature": "constructor",
        "redirecting_factory_constructor_signature": "constructor",
    }
    _TOP_SIGNATURES = {
        "function_signature": "function",
        "getter_signature": "getter",
        "setter_signature": "setter",
    }

    def smoke_check(self, root: Any) -> None:
        if root.kind() != "source_file" or _has_parse_errors(root):
            raise GrammarMismatchError(
                f"Dart grammar mismatch: expected root 'source_file' (ast-grep-py >= 0.42.3), got {root.kind()!r}"
            )
        try:
            has_call = bool(root.find_all(kind="call_expression"))
            has_method = bool(root.find_all(kind="method_declaration"))
        except RuntimeError as exc:
            raise GrammarMismatchError(
                f"Dart grammar mismatch (ast-grep-py >= 0.42.3 required): {exc}"
            ) from exc
        if not has_call or not has_method:
            raise GrammarMismatchError("Dart grammar mismatch: missing call_expression or method_declaration")

    def decode(self, blob: bytes) -> str:
        return blob.decode("utf-8")

    def _type_name(self, node: Any) -> str | None:
        for child in node.children():
            if child.kind() == "identifier":
                return child.text()
            if child.kind() in ("mixin_application_class", "extension_type_name"):
                for part in child.children():
                    if part.kind() == "identifier":
                        return part.text()
        return None

    def _signature(self, node: Any, kinds: dict[str, str]) -> Any | None:
        for child in node.children():
            if child.kind() in kinds:
                return child
            if child.kind() in ("declaration", "method_declaration", "method_signature"):
                found = self._signature(child, kinds)
                if found is not None:
                    return found
        return None

    def _member_name(self, sig: Any) -> str | None:
        if self._MEMBER_SIGNATURES[sig.kind()] != "constructor":
            name_node = sig.field("name")
            return name_node.text() if name_node is not None else None
        names = [part.text() for part in sig.children() if part.kind() == "identifier"]
        if not names:
            return None
        return names[1] if len(names) > 1 else "new"

    def index_declarations(self, parsed: ParsedFile) -> DeclarationIndex:
        entries: list[Declaration] = []

        def add(owner: str | None, kind: str, name: str, node: Any) -> None:
            start, end = line_range(node)
            text = node.text()
            entries.append(
                Declaration(
                    path=parsed.path,
                    language=self.name,
                    kind=kind,
                    owner=owner,
                    name=name,
                    parameters=None,
                    start=start,
                    end=end,
                    text=text,
                    fingerprint=fingerprint_text(text),
                )
            )

        for node in parsed.root.children():
            kind = node.kind()
            if kind in self._TYPE_KINDS:
                owner = self._type_name(node)
                if owner is not None:
                    add(None, self._TYPE_KINDS[kind], owner, node)
                for body in node.children():
                    if not body.kind().endswith("_body"):
                        continue
                    for member in body.children():
                        if member.kind() not in ("class_member", "member_declaration"):
                            continue
                        sig = self._signature(member, self._MEMBER_SIGNATURES)
                        if sig is not None:
                            mname = self._member_name(sig)
                            if mname is not None:
                                add(owner, self._MEMBER_SIGNATURES[sig.kind()], mname, member)
            elif kind == "type_alias":
                name_node = next((p for p in node.children() if p.kind() == "type_identifier"), None)
                if name_node is not None:
                    add(None, "typedef", name_node.text(), node)
            elif kind == "top_level_variable_declaration":
                for group in node.children():
                    if not group.kind().endswith("_list"):
                        continue
                    for declared in group.children():
                        if (name_node := declared.field("name")) is not None:
                            add(None, "variable", name_node.text(), node)
            elif (sig := self._signature(node, self._TOP_SIGNATURES)) is not None:
                if (name_node := sig.field("name")) is not None:
                    add(None, self._TOP_SIGNATURES[sig.kind()], name_node.text(), node)
        return DeclarationIndex(tuple(entries))

    def validate_selector(self, selector: Selector) -> None:
        if _DART_SYMBOL_RE.fullmatch(selector.symbol) is None or selector.symbol in ("get", "set"):
            raise ValueError(
                f"{selector.path}: expected a Dart symbol (Name, Owner.member, or get/set form), got {selector.symbol!r}"
            )

    def resolve_selector(self, index: DeclarationIndex, selector: Selector) -> AnchorResult:
        self.validate_selector(selector)
        parts = _DART_SYMBOL_RE.fullmatch(selector.symbol)
        assert parts is not None
        owner = selector.owner or parts.group("owner")
        accessor = parts.group("accessor")
        name = parts.group("name")
        if owner is not None:
            matches = [
                d
                for d in index.declarations
                if d.owner == owner
                and d.name == name
                and (accessor is None or d.kind == accessor + "ter")
                and (selector.kind is None or d.kind == selector.kind)
            ]
        else:
            matches = [
                d
                for d in index.declarations
                if d.name == name
                and (
                    (accessor is None and (d.kind, d.name) != ("constructor", "new"))
                    or (accessor is not None and d.kind == accessor + "ter")
                )
                and (selector.kind is None or d.kind == selector.kind)
            ]
        return _select_unique(matches, selector)

    def context_wrapper(self, snippet: str) -> tuple[str, str] | None:
        return (f"void _() {{ {snippet}; }}", "expression_statement")


class _PythonSpec:
    name = "python"
    suffixes = (".py",)
    ast_grep_language = "python"
    comment_kinds = ("comment",)
    comment_prefixes = ("#",)
    line_comment_prefix = "#"
    smoke_source = "def f():\n    return foo.bar(1)\n"

    def smoke_check(self, root: Any) -> None:
        if root.kind() != "module" or _has_parse_errors(root):
            raise GrammarMismatchError(f"Python grammar mismatch: root kind {root.kind()!r}")
        if not root.find_all(kind="function_definition") or not root.find_all(kind="call"):
            raise GrammarMismatchError("Python grammar mismatch: missing function_definition or call")

    def decode(self, blob: bytes) -> str:
        encoding, _ = tokenize.detect_encoding(io.BytesIO(blob).readline)
        return blob.decode(encoding)

    def index_declarations(self, parsed: ParsedFile) -> DeclarationIndex:
        entries: list[Declaration] = []

        def add(owner: str | None, kind: str, name: str, node: Any) -> None:
            start, end = line_range(node)
            text = node.text()
            entries.append(
                Declaration(
                    path=parsed.path,
                    language=self.name,
                    kind=kind,
                    owner=owner,
                    name=name,
                    parameters=None,
                    start=start,
                    end=end,
                    text=text,
                    fingerprint=fingerprint_text(text),
                )
            )

        def walk_block(parent: Any, owner: str | None) -> None:
            for child in parent.children():
                target = child
                if child.kind() == "decorated_definition":
                    inner = child.field("definition")
                    if inner is None:
                        continue
                    target = inner
                k = target.kind()
                if k == "class_definition":
                    name_node = target.field("name")
                    if name_node is None:
                        continue
                    cname = name_node.text()
                    qualified = f"{owner}.{cname}" if owner else cname
                    add(owner, "class", cname, child)
                    body = target.field("body")
                    if body is not None:
                        walk_block(body, qualified)
                elif k == "function_definition":
                    name_node = target.field("name")
                    if name_node is not None:
                        kind = "method" if owner is not None else "function"
                        add(owner, kind, name_node.text(), child)
                elif k == "expression_statement":
                    for sub in child.children():
                        if sub.kind() == "assignment":
                            left = sub.field("left")
                            if left is not None and left.kind() == "identifier":
                                add(owner, "assignment", left.text(), child)

        walk_block(parsed.root, None)
        return DeclarationIndex(tuple(entries))

    def validate_selector(self, selector: Selector) -> None:
        if not _PY_IDENT_RE.fullmatch(selector.symbol):
            raise ValueError(f"{selector.path}: expected a Python identifier, got {selector.symbol!r}")

    def resolve_selector(self, index: DeclarationIndex, selector: Selector) -> AnchorResult:
        self.validate_selector(selector)
        matches = [
            d
            for d in index.declarations
            if d.name == selector.symbol
            and (selector.kind is None or d.kind == selector.kind)
            and (selector.owner is None or d.owner == selector.owner)
        ]
        return _select_unique(matches, selector)

    def context_wrapper(self, snippet: str) -> tuple[str, str] | None:
        return None


class _DartTqSpec(_DartSpec):
    """Transitional alias reserved for Test Quest's dynamic tree-sitter-dart grammar."""

    name = "dart_tq"
    suffixes = ()
    ast_grep_language = "dart_tq"
    comment_kinds = ("comment", "documentation_comment")

    def smoke_check(self, root: Any) -> None:
        if root.kind() != "program" or _has_parse_errors(root):
            raise GrammarMismatchError(
                f"Transitional dart_tq grammar mismatch: expected root 'program', got {root.kind()!r}"
            )
        try:
            has_selector = bool(root.find_all(kind="selector"))
        except RuntimeError as exc:
            raise GrammarMismatchError(f"Transitional dart_tq grammar mismatch: {exc}") from exc
        if not has_selector:
            raise GrammarMismatchError("Transitional dart_tq grammar mismatch: missing 'selector' node")


_SPECS: dict[str, LanguageSpec] = {
    "java": _JavaSpec(),
    "dart": _DartSpec(),
    "python": _PythonSpec(),
    "dart_tq": _DartTqSpec(),
}

_SUFFIX_MAP: dict[str, str] = {
    suffix: spec.name
    for spec in _SPECS.values()
    for suffix in spec.suffixes
}

_SMOKE_ROOTS: dict[str, Any] = {}


def supported_languages() -> tuple[str, ...]:
    return tuple(_SPECS.keys())


def language_spec(language: str) -> LanguageSpec:
    key = language.lower()
    if key not in _SPECS:
        raise ValueError(f"unsupported language {language!r}; expected one of {', '.join(_SPECS)}")
    return _SPECS[key]


def language_for_path(path: str | Path) -> str | None:
    suffix = Path(path).suffix.lower()
    return _SUFFIX_MAP.get(suffix)


@cache
def ensure_grammars_registered() -> dict[str, str]:
    """Registers configured dynamic grammars once per process under non-colliding aliases."""
    registered: dict[str, str] = {}
    dart_tq_path = os.environ.get("PATTERN_CORE_DART_TQ_GRAMMAR") or os.environ.get("TQ_DART_GRAMMAR")
    if dart_tq_path:
        dynamic_config = {
            "dart_tq": {
                "library_path": dart_tq_path,
                "extensions": ["dart"],
                "expando_char": "$",
            }
        }
        register_dynamic_language(dynamic_config)
        registered["dart_tq"] = dart_tq_path
    return registered


def _ensure_smoke_checked(spec: LanguageSpec) -> Any:
    if spec.name in _SMOKE_ROOTS:
        return _SMOKE_ROOTS[spec.name]
    registered = ensure_grammars_registered()
    if spec.name == "dart_tq" and "dart_tq" not in registered:
        raise GrammarMismatchError(
            "Language 'dart_tq' requires PATTERN_CORE_DART_TQ_GRAMMAR or TQ_DART_GRAMMAR "
            "pointing to the tree-sitter-dart shared library."
        )
    try:
        smoke_root = SgRoot(spec.smoke_source, spec.ast_grep_language).root()
    except (ValueError, RuntimeError) as exc:
        raise GrammarMismatchError(f"Failed to initialize grammar for {spec.name!r}: {exc}") from exc
    spec.smoke_check(smoke_root)
    _SMOKE_ROOTS[spec.name] = smoke_root
    return smoke_root


def smoke_root_for(language: str) -> Any:
    return _ensure_smoke_checked(language_spec(language))


def parse_source(source: str, language: str, *, path: str = "<memory>") -> ParsedFile:
    spec = language_spec(language)
    _ensure_smoke_checked(spec)
    root = SgRoot(source, spec.ast_grep_language).root()
    comments = _extract_comments(root, spec.comment_kinds, source)
    parse_errors = _has_parse_errors(root)
    return ParsedFile(
        path=path,
        language=spec.name,
        source=source,
        root=root,
        comments=comments,
        parse_errors=parse_errors,
    )


def index_declarations(parsed: ParsedFile) -> DeclarationIndex:
    return language_spec(parsed.language).index_declarations(parsed)


def resolve_anchor(snapshot: Any, selector: Selector) -> AnchorResult:
    lang = language_for_path(selector.path)
    if lang is None:
        return AnchorResult("unreadable", None, f"unsupported file suffix: {selector.path}")
    if selector.path not in snapshot.paths:
        return AnchorResult("missing", None, f"path {selector.path!r} not in snapshot")
    try:
        blob = snapshot.read_bytes(selector.path)
        source = language_spec(lang).decode(blob)
    except (OSError, UnicodeDecodeError, SnapshotError) as exc:
        return AnchorResult("unreadable", None, str(exc))
    parsed = parse_source(source, lang, path=selector.path)
    if parsed.parse_errors:
        return AnchorResult("unparseable", None, f"{len(parsed.parse_errors)} syntax error(s) in {selector.path}")
    index = index_declarations(parsed)
    return language_spec(lang).resolve_selector(index, selector)
