# Standards spans and line kinds

`pattern_core.standards.analyze(text, language, path=...)` accepts `dart` or
`python`. It returns immutable declarations, physical lines, and syntax errors.
Line numbers are one-based and inclusive. A missing body has null bounds.
Declarations distinguish classes, extensions, mixins, enums, functions, methods,
constructors, getters, and setters. Anonymous closures and lambdas are not
named declarations.

A leading underscore makes a declaration private. Python dunder names are
public. Dart unnamed constructors inherit the class's visibility.
`docstring_lines` contains the first-statement text literal of a Python scope,
or Dart documentation immediately preceding a declaration. A line containing
both code and documentation has the code kind. Otherwise line kinds are
`code`, `comment`, `docstring`, or `blank`. Only blank lines carry `in_body`.
Blank physical lines inside a string literal remain code.

Syntax errors return their spans and no declarations or lines. Callers must
surface these errors instead of interpreting parser recovery as valid code.
Unsupported languages raise `ValueError`.

`pattern-core standards --repo DIR [--rev REV] PATH...` writes one JSON document
with a `files` map. Omit the revision for working files. Omit paths to scan the
repository. Python shebang scripts and `.pyi` files are included. The command
returns 1 when a file has syntax errors, with those errors in its JSON report.

`pattern-core standards --stream` reads one JSON request per input line, with
`text`, `language`, and optional `path`, and writes one report per line. This
keeps a single worker alive for consumers that cannot import the package.
