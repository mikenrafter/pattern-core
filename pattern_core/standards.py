"""AST-backed declaration spans and physical-line kinds for standards checks.

Spans are inclusive and one-based. Syntax errors return no classifications or
declarations: consumers must report the errors instead of trusting recovery nodes.
"""
from dataclasses import dataclass
from typing import Any

from .languages import fingerprint_text, index_declarations, language_spec, line_range, parse_source
from .types import Declaration as SourceDeclaration, ParseErrorSpan

LANGUAGES = frozenset({'dart', 'python'})


@dataclass(frozen=True)
class Declaration:
    kind: str
    name: str
    start: int
    end: int
    body_start: int | None
    body_end: int | None
    visibility: str
    docstring_lines: tuple[int, ...] = ()


@dataclass(frozen=True)
class Line:
    kind: str
    in_body: bool = False


@dataclass(frozen=True)
class Standards:
    declarations: tuple[Declaration, ...]
    lines: tuple[Line, ...]
    errors: tuple[ParseErrorSpan, ...] = ()


def _walk(node: Any):
    yield node
    for child in node.children():
        yield from _walk(child)


def _visibility(name: str, language: str) -> str:
    dunder = language == 'python' and name.startswith('__') and name.endswith('__')
    return 'private' if name.startswith('_') and not dunder else 'public'


def _python_doc(body: Any) -> Any | None:
    statements = [c for c in body.children() if c.kind() != 'comment']
    if not statements or statements[0].kind() != 'expression_statement':
        return None
    values = statements[0].children()
    if len(values) != 1 or values[0].kind() not in ('string', 'concatenated_string'):
        return None
    # Python's literal evaluator distinguishes text from bytes and f-strings.
    import ast
    try:
        value = ast.literal_eval(values[0].text())
    except (ValueError, SyntaxError):
        return None
    return values[0] if isinstance(value, str) else None


def analyze(source: str, language: str, *, path: str = '<memory>') -> Standards:
    """Classify Dart/Python; unsupported languages raise ValueError.

    Mixed code/comment lines count as code. Docstrings have a distinct kind;
    existing credit policies may explicitly map them to comments.
    """
    if language not in LANGUAGES:
        raise ValueError(f'standards does not support {language!r}')
    parsed = parse_source(source, language, path=path)
    if parsed.parse_errors:
        return Standards((), (), parsed.parse_errors)
    declarations = []
    docs = []
    nodes = list(_walk(parsed.root))
    rows = source.splitlines()
    dart_comments = [n for n in nodes if n.kind() == 'documentation_comment']
    if language == 'python':
        if (doc := _python_doc(parsed.root)) is not None:
            docs.append(doc)

        def visit(node, in_class=False):
            kind = node.kind()
            if kind in ('class_definition', 'function_definition'):
                parent = node.parent()
                header = parent if parent is not None and parent.kind() == 'decorated_definition' else node
                start, end = line_range(header)
                body = node.field('body')
                body_start, body_end = line_range(body)
                name = node.field('name').text()
                doc = _python_doc(body)
                if doc is not None:
                    docs.append(doc)
                declarations.append(Declaration(
                    'class' if kind == 'class_definition' else ('method' if in_class else 'function'),
                    name, start, end, body_start, body_end, _visibility(name, language),
                    tuple(range(*_inclusive(doc))) if doc is not None else (),
                ))
                for child in body.children():
                    visit(child, kind == 'class_definition')
            else:
                for child in node.children():
                    visit(child, in_class)
        visit(parsed.root)
    else:
        indexed = list(index_declarations(parsed).declarations)
        for node in nodes:
            kind = node.kind()
            if kind == 'local_function_declaration':
                signature = next(c for c in node.children() if c.kind() == 'function_signature')
                name = signature.field('name').text()
                declaration_kind = 'function'
            elif kind == 'operator_signature':
                parts = node.children()
                operator = next(i for i, part in enumerate(parts) if part.kind() == 'operator')
                name, declaration_kind = parts[operator + 1].text(), 'method'
                while node.parent() is not None and node.kind() not in ('member_declaration', 'class_member'):
                    node = node.parent()
            elif kind == 'extension_declaration' and not any(c.kind() == 'identifier' for c in node.children()):
                name, declaration_kind = '<anonymous>', 'extension'
            else:
                continue
            start, end = line_range(node)
            text = node.text()
            indexed.append(SourceDeclaration(path, language, declaration_kind, None, name, None,
                start, end, text, fingerprint_text(text)))
        by_span = {}
        for node in nodes:
            if node.kind().endswith(('_declaration', '_definition', 'class_member')):
                by_span.setdefault(line_range(node), []).append(node)
        for declaration in indexed:
            if declaration.kind in ('variable', 'typedef', 'field'):
                continue
            candidates = by_span[(declaration.start, declaration.end)]
            node = next((n for n in candidates if n.text() == declaration.text), candidates[0])
            body = next((n for n in node.children() if n.kind().endswith('_body')), None)
            if body is None:
                # Signature wrappers precede the actual body, including constructor bodies.
                body = next((n for n in _walk(node) if n.kind() == 'function_body'), None)
            body_start, body_end = line_range(body) if body is not None else (None, None)
            attached = []
            next_line = declaration.start
            for comment in reversed(dart_comments):
                first, last = line_range(comment)
                if last >= next_line:
                    continue
                if last != next_line - 1:
                    break
                prefix = rows[first - 1][:comment.range().start.column]
                if prefix.strip():
                    break
                attached[0:0] = range(first, last + 1)
                next_line = first
            visibility_name = declaration.name
            if declaration.kind == 'constructor' and declaration.name == 'new':
                visibility_name = declaration.owner or declaration.name
            declarations.append(Declaration(declaration.kind, declaration.name, declaration.start,
                declaration.end, body_start, body_end, _visibility(visibility_name, language), tuple(attached)))
        # Only attached Dart documentation receives docstring classification.
    covered = [[] for _ in rows]
    for node in nodes:
        is_comment = node.kind() in (*language_spec(language).comment_kinds, 'documentation_comment')
        is_doc = node in docs
        if not is_comment and not is_doc:
            continue
        span = node.range()
        start, end = line_range(node)
        kind = 'docstring' if is_doc else 'comment'
        for line in range(start, end + 1):
            left = span.start.column if line == start else 0
            right = span.end.column if line == span.end.line + 1 else len(rows[line - 1])
            covered[line - 1].append((left, right, kind))
    dart_docs = {line for d in declarations for line in d.docstring_lines} if language == 'dart' else set()
    literal_lines = set()
    for node in nodes:
        if node.kind() in ('string', 'string_literal', 'string_literal_multiline') and node not in docs:
            literal_lines.update(range(*_inclusive(node)))
    lines = []
    for number, row in enumerate(rows, 1):
        intervals = covered[number - 1]
        remainder = list(row)
        for left, right, _ in intervals:
            remainder[left:right] = ' ' * (right - left)
        if intervals and not ''.join(remainder).strip():
            kind = 'docstring' if number in dart_docs or any(k == 'docstring' for _, _, k in intervals) else 'comment'
        elif row.strip() or number in literal_lines:
            kind = 'code'
        else:
            kind = 'blank'
        in_body = kind == 'blank' and any(d.body_start is not None and d.body_start <= number <= d.body_end for d in declarations)
        lines.append(Line(kind, in_body))
    return Standards(tuple(sorted(declarations, key=lambda d: (d.start, -d.end))), tuple(lines))


def _inclusive(node):
    start, end = line_range(node)
    return start, end + 1


def source_language(path: str, blob: bytes) -> str | None:
    """Recognize supported suffixes and Python scripts with a shebang."""
    from pathlib import Path
    suffix = Path(path).suffix.lower()
    if suffix == '.dart':
        return 'dart'
    if suffix in ('.py', '.pyi'):
        return 'python'
    first = blob.split(b'\n', 1)[0]
    return 'python' if first.startswith(b'#!') and b'python' in first else None
