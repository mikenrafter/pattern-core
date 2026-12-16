"""Tests for language specifications, grammar smoke probes, comments, and anchors."""

from pathlib import Path
import tempfile
import unittest

from pattern_core.languages import (
    GrammarMismatchError,
    Selector,
    fingerprint_text,
    index_declarations,
    language_spec,
    parse_source,
    resolve_anchor,
    supported_languages,
)
from pattern_core.snapshots import WorktreeSnapshot


class LanguageSupportTests(unittest.TestCase):
    def test_supported_languages_include_core_and_transitional_dart_alias(self):
        langs = supported_languages()
        for name in ("java", "dart", "python", "dart_tq"):
            self.assertIn(name, langs)

    def test_parse_source_succeeds_for_java_dart_python(self):
        java = parse_source("class A { void f() { foo.bar(1); } }\n", "java", path="A.java")
        self.assertEqual(java.language, "java")
        self.assertEqual(java.root.kind(), "program")
        self.assertEqual(java.parse_errors, ())

        dart = parse_source("class A { void f() { foo.bar(1); } }\n", "dart", path="a.dart")
        self.assertEqual(dart.language, "dart")
        self.assertEqual(dart.root.kind(), "source_file")
        self.assertEqual(dart.parse_errors, ())
        self.assertTrue(dart.root.find_all(kind="call_expression"))
        self.assertTrue(dart.root.find_all(kind="method_declaration"))

        py = parse_source("def f():\n    return foo.bar(1)\n", "python", path="a.py")
        self.assertEqual(py.language, "python")
        self.assertEqual(py.root.kind(), "module")
        self.assertEqual(py.parse_errors, ())

    def test_smoke_probe_fails_loudly_on_wrong_tree_shape(self):
        py_parsed = parse_source("def f():\n    pass\n", "python")
        with self.assertRaises(GrammarMismatchError):
            language_spec("dart").smoke_check(py_parsed.root)
        with self.assertRaises(GrammarMismatchError):
            language_spec("java").smoke_check(py_parsed.root)

        java_parsed = parse_source("class A { void f() {} }\n", "java")
        with self.assertRaises(GrammarMismatchError):
            language_spec("python").smoke_check(java_parsed.root)

    def test_dart_tq_without_grammar_env_fails_loudly(self):
        with self.assertRaises(GrammarMismatchError) as ctx:
            parse_source("class A { void f() {} }\n", "dart_tq")
        self.assertIn("TQ_DART_GRAMMAR", str(ctx.exception))

    def test_ast_comment_extraction_ignores_strings(self):
        dart = parse_source(
            'void f() {\n  final s = "// not a comment";\n  // real comment\n}\n',
            "dart",
        )
        self.assertEqual(len(dart.comments), 1)
        self.assertEqual(dart.comments[0].line, 3)
        self.assertIn("real comment", dart.comments[0].text)

        py = parse_source(
            'def f():\n    s = "# not a comment"\n    # real comment\n',
            "python",
        )
        self.assertEqual(len(py.comments), 1)
        self.assertEqual(py.comments[0].line, 3)
        self.assertIn("real comment", py.comments[0].text)

    def test_python_pep263_decode(self):
        raw = b"# coding: latin-1\nname = 'caf\xe9'\n"
        self.assertEqual(language_spec("python").decode(raw), "# coding: latin-1\nname = 'café'\n")

    def test_declaration_indexing_and_anchoring(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "Sample.java").write_text(
                "class Sample {\n"
                "  int count = 0;\n"
                "  Sample() {}\n"
                "  void run(int x) {}\n"
                "}\n",
                encoding="utf-8",
            )
            (root / "sample.dart").write_text(
                "typedef Callback = void Function();\n"
                "const kLimit = 5;\n"
                "class Panel {\n"
                "  final int modeValue = 0;\n"
                "  const Panel();\n"
                "  Panel.named();\n"
                "  int get mode => modeValue;\n"
                "  set mode(int v) {}\n"
                "  void refresh() {}\n"
                "}\n"
                "void topHelper() {}\n",
                encoding="utf-8",
            )
            (root / "sample.py").write_text(
                "LIMIT = 10\n"
                "class Worker:\n"
                "    def step(self):\n"
                "        return LIMIT\n"
                "def run():\n"
                "    return Worker().step()\n",
                encoding="utf-8",
            )

            snap = WorktreeSnapshot(root)

            # Java anchor
            res = resolve_anchor(snap, Selector(path="Sample.java", symbol="run"))
            self.assertEqual(res.status, "resolved")
            self.assertEqual(res.declaration.kind, "method")
            self.assertEqual(res.declaration.owner, "Sample")
            self.assertEqual(res.declaration.fingerprint, fingerprint_text(res.declaration.text))

            # Dart anchors including unnamed/named constructor and getter/setter disambiguation
            self.assertEqual(
                resolve_anchor(snap, Selector(path="sample.dart", symbol="Panel")).status,
                "resolved",
            )
            ctor = resolve_anchor(snap, Selector(path="sample.dart", symbol="Panel.new"))
            self.assertEqual(ctor.status, "resolved")
            self.assertEqual(ctor.declaration.kind, "constructor")

            named_ctor = resolve_anchor(snap, Selector(path="sample.dart", symbol="Panel.named"))
            self.assertEqual(named_ctor.status, "resolved")
            self.assertEqual(named_ctor.declaration.kind, "constructor")

            self.assertEqual(
                resolve_anchor(snap, Selector(path="sample.dart", symbol="Panel.mode")).status,
                "ambiguous",
            )
            getter = resolve_anchor(snap, Selector(path="sample.dart", symbol="Panel.get mode"))
            self.assertEqual(getter.status, "resolved")
            self.assertEqual(getter.declaration.kind, "getter")

            setter = resolve_anchor(snap, Selector(path="sample.dart", symbol="Panel.set mode"))
            self.assertEqual(setter.status, "resolved")
            self.assertEqual(setter.declaration.kind, "setter")

            self.assertEqual(
                resolve_anchor(snap, Selector(path="sample.dart", symbol="Callback")).declaration.kind,
                "typedef",
            )
            self.assertEqual(
                resolve_anchor(snap, Selector(path="sample.dart", symbol="kLimit")).declaration.kind,
                "variable",
            )
            self.assertEqual(
                resolve_anchor(snap, Selector(path="sample.dart", symbol="topHelper")).declaration.kind,
                "function",
            )

            # Python anchors
            py_method = resolve_anchor(
                snap, Selector(path="sample.py", symbol="step", owner="Worker", kind="method")
            )
            self.assertEqual(py_method.status, "resolved")
            self.assertEqual(py_method.declaration.owner, "Worker")

            py_fn = resolve_anchor(snap, Selector(path="sample.py", symbol="run"))
            self.assertEqual(py_fn.status, "resolved")
            self.assertEqual(py_fn.declaration.kind, "function")

            missing = resolve_anchor(snap, Selector(path="sample.py", symbol="nope"))
            self.assertEqual(missing.status, "missing")

    def test_index_declarations_finds_enclosing_declaration(self):
        parsed = parse_source(
            "class Box {\n  void work() {\n    final x = 1;\n  }\n}\n",
            "dart",
            path="box.dart",
        )
        index = index_declarations(parsed)
        inner = index.enclosing(3, 3)
        self.assertIsNotNone(inner)
        self.assertEqual(inner.name, "work")
        self.assertEqual(inner.owner, "Box")


if __name__ == "__main__":
    unittest.main()
