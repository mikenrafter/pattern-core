# Failure patterns

These patterns emit advisory findings. A finding identifies a review question; it does not prove that an operation is unsafe.

`failure.swallowed-error` selects Dart and Python handlers whose body is empty or contains only logging calls or Python `pass`. It excludes assignments, returns, throws, other recovery statements, body comments, and Python docstrings. Logging is recognized by common names: bare `print`, `debugPrint`, `log`, `_log`, and logging methods on `log`, `_log`, `logger`, `_logger`, `logging`, or `developer`. Aliases and type information are not resolved. A body comment exempts a handler without judging whether the comment explains it adequately.

Use existing empty-handler and broad-catch linters alongside this check. Typed logging-only handlers are the main gap it covers.

`failure.await-without-timeout` selects Dart awaits that call an explicitly configured callee without `.timeout(...)` on the awaited receiver chain. Add exact syntactic names to the target project's `.pattern-core.json`:

```json
{
  "schema": 1,
  "timeout_callees": ["transport.write", "channel.invokeMethod"]
}
```

The list defaults to empty. Duplicate, wildcard, non-string, and empty names are rejected. Generic type arguments and parentheses are ignored when identifying a callee. A timeout in an argument or callback does not bound the outer call. Wrapper calls and aliases require separate review. Internal deadlines, caller deadlines, and named `timeout:` arguments are not inferred. A reported call may already be bounded that way.

Adding `Future.timeout` does not cancel an underlying operation. Review late completion and failure cleanup before changing a call.

Both checks use ordinary `pattern-core: allow` suppression comments with a reason, as described in the README.

`failure.unknown-as-verdict` selects Python handlers for broad or environment errors (bare `except`, `Exception`, `BaseException`, `OSError`, `IOError`, `EnvironmentError`, `RuntimeError`, `TimeoutError`, `subprocess.*`) whose body returns `True` or `False` or calls `sys.exit(0)`/`exit(0)`/`sys.exit(1)`/`exit(1)`. Such a handler turns "could not check" into a pass or a fail. A check that cannot measure should report a third result, inconclusive, with the reason, and by convention exit 3. Narrow handlers such as `ValueError` in a parser are not matched, and verdicts built from variables are not seen.

## Pattern records

Matchers may use the optional `filter` field with `swallowed-error` or `await-without-timeout`. These filters refine AST candidates after ast-grep matching and before suppression. The built-in records show their intended node shapes: Python `except_clause`, Dart catch clauses or catch types, and Dart `await_expression`.

Example records may include `timeout_callees`. Verification uses that configuration only for the example, including its generated suppression check; it does not enable callees for real scans.
