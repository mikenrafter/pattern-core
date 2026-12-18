"""AST filters for failure propagation and configured Dart I/O deadlines."""

from __future__ import annotations

from typing import Any

from .types import ParsedFile


_LOG_CALLS = frozenset({'print', 'debugPrint', 'log', '_log'})
_LOG_METHODS = frozenset({
    'debug', 'info', 'warning', 'warn', 'error', 'exception', 'critical',
    'log', 'trace', 'fine', 'finer', 'finest', 'severe',
})
_LOG_RECEIVERS = frozenset({'log', '_log', 'logger', '_logger', 'logging', 'developer'})


def _expression_children(node: Any) -> list[Any]:
    return [child for child in node.children() if child.is_named() and child.kind() != 'comment']


def _unwrap(node: Any) -> Any:
    while node.kind() in {'parenthesized_expression', 'instantiation_expression', 'unary_expression'}:
        children = _expression_children(node)
        if node.kind() == 'instantiation_expression' and children:
            node = children[0]
            continue
        if len(children) != 1:
            break
        node = children[0]
    return node


def _callee(call: Any) -> Any | None:
    children = _expression_children(call)
    return _unwrap(children[0]) if children else None


def _qualified_name(node: Any) -> str | None:
    if node.kind() == 'identifier':
        return node.text()
    if node.kind() == 'member_expression':
        parts = _expression_children(node)
        if len(parts) == 2:
            receiver = _qualified_name(parts[0])
            if receiver is not None:
                return receiver + '.' + parts[1].text()
    return None


def _is_log_call(node: Any) -> bool:
    if node.kind() not in {'call', 'call_expression'}:
        return False
    callee = _callee(node)
    if callee is None:
        return False
    if callee.kind() == 'identifier':
        return callee.text() in _LOG_CALLS
    if callee.kind() not in {'attribute', 'member_expression'}:
        return False
    parts = _expression_children(callee)
    return (len(parts) == 2 and parts[0].text() in _LOG_RECEIVERS
            and parts[1].text() in _LOG_METHODS)


def swallowed_error(node: Any, parsed: ParsedFile) -> bool:
    """Accept only empty/pass/log-only handlers without a body rationale."""
    if parsed.language == 'python':
        body = next((child for child in node.children() if child.kind() == 'block'), None)
    else:
        siblings = node.parent().children()
        index = next(i for i, sibling in enumerate(siblings) if sibling == node)
        body = siblings[index + 1] if index + 1 < len(siblings) else None
    if body is None or body.kind() != 'block':
        return False
    span = body.range()
    # Comments may live outside Python's block node when they precede its first statement.
    start = node.range().start if parsed.language == 'python' else span.start
    end = span.end
    for comment in parsed.comments:
        position = (comment.line - 1, comment.column)
        if (start.line, start.column) <= position < (end.line, end.column):
            return False
    for statement in _expression_children(body):
        if statement.kind() == 'pass_statement':
            continue
        if statement.kind() != 'expression_statement':
            return False
        expressions = _expression_children(statement)
        if len(expressions) != 1 or not _is_log_call(expressions[0]):
            return False
        # Logging arguments can still mutate state, so do not classify those as log-only.
        pending = [expressions[0]]
        while pending:
            inner = pending.pop()
            if inner.kind() in {'assignment_expression', 'assignment', 'named_expression',
                                'increment_operator'}:
                return False
            pending.extend(_expression_children(inner))
    return True


def await_without_timeout(node: Any, callees: tuple[str, ...]) -> bool:
    """Walk only the receiver chain; argument/callback deadlines do not bound it."""
    if not callees:
        return False
    children = _expression_children(node)
    if not children:
        return False
    expression = _unwrap(children[-1])
    configured = False
    while expression.kind() == 'call_expression':
        callee = _callee(expression)
        if callee is None:
            break
        configured |= _qualified_name(callee) in callees
        if callee.kind() != 'member_expression':
            break
        parts = _expression_children(callee)
        if len(parts) != 2:
            break
        if parts[1].text() == 'timeout':
            return False
        expression = _unwrap(parts[0])
    return configured


def accepts(filter_name: str | None, node: Any, parsed: ParsedFile, callees: tuple[str, ...]) -> bool:
    if filter_name == 'swallowed-error':
        return swallowed_error(node, parsed)
    if filter_name == 'await-without-timeout':
        return await_without_timeout(node, callees)
    return True
