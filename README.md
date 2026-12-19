# pattern-core

Shared abstract syntax tree (AST) scanner and curated pattern repository for Java, Dart, and Python.

> Early draft (v0.1.0). Eight built-in patterns ship today (five control-flow checks and three Dart patterns). Scanning is syntax-only and does not perform type resolution or cross-file analysis.

Review tools and test linters often duplicate AST parsing, declaration indexing, inline suppression parsing, and Git blob reading across repositories. Each copy drifts when grammars change or edge cases surface. `pattern-core` puts the parser, pattern schema, self-verification runner, and suppression rules in one package so tools and humans run the same checks against working trees or pinned Git commits.

## Install

With Nix:

```sh
nix build                     # build the CLI and run tests and pattern verification
nix develop                   # enter a shell with Python 3.13, ast-grep-py, jsonschema, and git
```

Without Nix (requires Python 3.11+, `ast-grep-py >= 0.42.3`, `jsonschema >= 4.20,<5`, and `git`):

```sh
python -m pip install -e .    # install the package and the pattern-core entry point
```

## CLI

`pattern-core` provides three subcommands: `list`, `verify`, and `scan`.

| Command | Purpose |
| --- | --- |
| `pattern-core list` | List loaded patterns with domain, polarity, level, languages, and dictionary layer |
| `pattern-core verify` | Run every loaded pattern against its embedded positive, negative, and suppression examples |
| `pattern-core scan <target>` | Scan a working tree or a pinned Git commit (`--rev`) and print findings |

Common usage:

```sh
pattern-core list --json                                # inspect loaded patterns as JSON
pattern-core list --trait caller-context                # patterns that share a trait (docs/traits.md)
pattern-core verify                                     # verify built-in patterns against their examples
pattern-core scan /path/to/repo --rev HEAD --path lib   # scan committed files under lib/
pattern-core scan /path/to/repo --format handoff        # emit bounded JSON handoff envelopes
pattern-core scan /path/to/repo --project rules.json    # layer project patterns over built-ins
```

Registry flags (`--project`, `--personal`, `--no-builtin`, `--domain`, `--polarity`, `--lang`) work on all three subcommands. Precedence runs from lowest to highest: built-in patterns, then `--project`, then `--personal`.

On `scan`, `--path` accepts paths relative to `<target>` or absolute paths inside `<target>`. Paths outside `<target>` fail with exit code 2. `--format` accepts `text` (default), `json`, or `handoff` (with `--context-lines`, default 5).

## Inline allow syntax

Suppress a specific finding with a single-line comment that names the pattern ID and explains why in at least three alphabetic words:

```python
# pattern-core: allow cf.incidental-loop-iterator repeats fixed side effect per item
for item in items:
    tick()
```

```dart
for (final item in items) { // pattern-core: allow cf.incidental-loop-iterator repeats fixed side effect
  tick();
}
```

A standalone comment on its own line suppresses a match on the same line or the immediately following line. An end-of-line comment after code suppresses only its own line.

With `scan --tq-alias`, the `tq: allow` prefix is also accepted, for Test Quest rules. Without the flag, `tq: allow` comments are ordinary comments: no `tq.*` patterns ship yet, so enabling it on a Test Quest repo reports each such comment as an unknown rule. Under `tq: allow`, a bare rule name without a dot (for example `no-assert`) maps to `tq.<id>` (here `tq.no-assert`). Namespaced IDs such as `tq.no-assert` or `cf.incidental-loop-iterator` also work under `tq: allow`.

Suppression diagnostics follow three rules: `parse-error` cannot be suppressed, malformed or unknown allow comments emit an error-level `invalid-suppression` diagnostic, and allow comments that match nothing emit an advisory `unused-suppression` diagnostic.

## Project config (`.pattern-core.json`)

When scanning a working-tree directory without `--config`, `pattern-core scan` loads `<target>/.pattern-core.json` if present. Pass `--config <file>` to load a config explicitly (including with `--rev`).

```json
{
  "schema": 1,
  "exclude_globs": ["**/*.g.dart"],
  "rules": {
    "cf.incidental-loop-iterator": {
      "level": "off",
      "reason": "Generated adapters iterate without using loop items"
    },
    "cf.unconditional-loop-exit": {
      "level": "error"
    }
  },
  "allow_paths": {
    "cf.loop-cursor-mutated-in-body": ["lib/lexer/*.dart"]
  }
}
```

| Key | Purpose |
| --- | --- |
| `schema` | Required integer, must be `1` |
| `exclude_globs` | File globs skipped before parsing |
| `rules` | Per-pattern `level` (`off`, `error`, `advisory`, `info`); downgrading to `off` or `advisory` requires a non-empty `reason` |
| `allow_paths` | Per-pattern file globs whose matches are recorded as suppressed |
| `timeout_callees` | Exact Dart call names checked for an awaited timeout; defaults to an empty list |

See [Failure patterns](docs/failure-patterns.md) for logging-only catch checks and timeout configuration.

## Exit codes

| Code | Meaning |
| --- | --- |
| `0` | Command succeeded (`list`, `verify` passed, or `scan` produced no error-level findings or diagnostics) |
| `1` | `verify` found one or more pattern failures, or `scan` produced error-level findings or diagnostics |
| `2` | CLI usage error, pattern schema or matcher validation error, bad `.pattern-core.json`, invalid snapshot or outside `--path`, or grammar mismatch |
| `3` | Unexpected internal error |

## Dart grammar environment variables

The default `dart` language uses the Dart grammar bundled with `ast-grep-py >= 0.42.3`. A transitional `dart_tq` language alias exists for Test Quest rules that target a separate dynamic `tree-sitter-dart` shared library. Set either environment variable to the shared library path before parsing `dart_tq`:

| Variable | Precedence |
| --- | --- |
| `PATTERN_CORE_DART_TQ_GRAMMAR` | Checked first |
| `TQ_DART_GRAMMAR` | Fallback if `PATTERN_CORE_DART_TQ_GRAMMAR` is unset |

## Limits

- Patterns are syntax-only AST matchers. They do not resolve types, imports, or control flow across functions.
- Worktree scans skip fixed directory names (`.git`, `.venv`, `venv`, `node_modules`, `__pycache__`, `.dart_tool`, `build`) and do not read `.gitignore`.
- `--rev` reads committed blobs directly from Git and does not auto-load `.pattern-core.json` from the revision unless `--config` is passed.
- `ast-grep-py >= 0.42.3` is required because earlier releases ship an incompatible Dart tree-sitter grammar.

## For agents and contributors

Run the unit tests and self-verification suite:

```sh
nix develop -c python -m unittest discover -s tests -v   # run all unit tests
nix develop -c python -m pattern_core verify             # verify built-in patterns
nix build                                                # run package build and checkPhase
```

| Path | Contents |
| --- | --- |
| `pattern_core/` | Scanner, snapshot readers, registry, suppression parser, verifier, and CLI |
| `pattern_core/schema/pattern.schema.json` | JSON Schema (Draft 2020-12) for pattern records |
| `pattern_core/patterns/` | Built-in pattern JSON files (`control_flow/` and `dart/`) |
| `tests/` | Unit tests for languages, registry, snapshots, suppressions, verification, and CLI |

## Credits

Built on [ast-grep-py](https://github.com/ast-grep/ast-grep-py) and [tree-sitter](https://tree-sitter.github.io/tree-sitter/).

## License

MIT. See [LICENSE](LICENSE).
