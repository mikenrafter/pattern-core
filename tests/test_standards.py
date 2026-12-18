"""Literal span oracles for the standards consumer contract."""
import unittest
from pattern_core.standards import analyze


class StandardsTests(unittest.TestCase):
    def test_python_nested_decorated_and_literal_lines(self):
        # why: strings and nested defs must not be mistaken for comments or outer methods.
        # catches: indentation heuristic swallowing nested declarations and decorators
        text = 'class A:\n    """class docs"""\n    @staticmethod\n    def _f(\n        x,\n    ):\n        r"""docs # {\n        end"""\n        def inner():\n            return "#"\n\n        return lambda: x\n'
        report = analyze(text, 'python')
        self.assertEqual([(d.name, d.kind, d.start, d.end, d.body_start, d.body_end, d.visibility, d.docstring_lines) for d in report.declarations], [
            ('A', 'class', 1, 12, 2, 12, 'public', (2,)),
            ('_f', 'method', 3, 12, 7, 12, 'private', (7, 8)),
            ('inner', 'function', 9, 10, 10, 10, 'public', ()),
        ])
        self.assertEqual([(l.kind, l.in_body) for l in report.lines], [('code', False), ('docstring', False), ('code', False), ('code', False), ('code', False), ('code', False), ('docstring', False), ('docstring', False), ('code', False), ('code', False), ('blank', True), ('code', False)])

    def test_python_dunder_and_non_doc_strings(self):
        # why: only first-statement text strings are docstrings; dunder is public.
        # catches: treating every triple string or bytes literal as documentation
        report = analyze('def __init__():\n    b"not docs"\n    x = """# text\n    more"""\n\n# comment\n', 'python')
        self.assertEqual(report.declarations[0].visibility, 'public')
        self.assertEqual(report.declarations[0].docstring_lines, ())
        self.assertEqual([l.kind for l in report.lines], ['code', 'code', 'code', 'code', 'blank', 'comment'])
        self.assertFalse(report.lines[4].in_body)

    def test_dart_types_docs_and_closures(self):
        # why: body spans exclude closures as declarations and retain accessor kinds.
        # catches: counting callback braces as methods or missing arrow getters
        text = '/// docs\nclass _A {\n  /** getter */\n  int get x => 1;\n  _A();\n  void f(\n    int x,\n  ) {\n    final c = () { return "}"; };\n\n  }\n}\nextension E on int { int get twice => this * 2; }\nmixin M { void f() {} }\nenum V { one; void f() {} }\n'
        report = analyze(text, 'dart')
        self.assertEqual([(d.name, d.kind, d.start, d.end, d.visibility, d.docstring_lines) for d in report.declarations], [('_A', 'class', 2, 12, 'private', (1,)), ('x', 'getter', 4, 4, 'public', (3,)), ('new', 'constructor', 5, 5, 'private', ()), ('f', 'method', 6, 11, 'public', ()), ('E', 'extension', 13, 13, 'public', ()), ('twice', 'getter', 13, 13, 'public', ()), ('M', 'mixin', 14, 14, 'public', ()), ('f', 'method', 14, 14, 'public', ()), ('V', 'enum', 15, 15, 'public', ()), ('f', 'method', 15, 15, 'public', ())])
        self.assertEqual((report.declarations[3].body_start, report.declarations[3].body_end), (8, 11))
        self.assertEqual((report.lines[0].kind, report.lines[2].kind, report.lines[9].in_body), ('docstring', 'docstring', True))

    def test_parse_errors_abstain(self):
        # why: malformed files expose error spans instead of guessed declarations/counts.
        # catches: accepting tree-sitter recovery as valid syntax
        report = analyze('def broken(:\n    pass\n', 'python')
        self.assertTrue(report.errors)
        self.assertEqual(report.errors[0].line, 1)
        self.assertEqual(report.declarations, ())
        self.assertEqual(report.lines, ())
    def test_python_single_line_docs_and_nested_class(self):
        # why: indentation heuristics miss single-quoted docs and local classes.
        # catches: requiring triple quotes for documentation or losing local classes
        report = analyze('def f():\n    "docs"\n    class _Inner:\n        def __len__(self):\n            return 0\n    return _Inner\n', 'python')
        self.assertEqual([(d.name, d.kind, d.start, d.end, d.docstring_lines) for d in report.declarations], [('f','function',1,6,(2,)), ('_Inner','class',3,5,()), ('__len__','method',4,5,())])
        self.assertEqual(report.lines[1].kind, 'docstring')

    def test_dart_multiline_raw_string_and_setter(self):
        # why: braces and comment markers in literals must not create scopes or credits.
        # catches: lexing a raw multiline string as a block comment
        text = "class A {\n  set x(int v) {\n    final text = r'''/* {\n\n    } */''';\n\n  }\n}\n"
        report = analyze(text, 'dart')
        self.assertEqual([(d.kind,d.name,d.start,d.end,d.body_start,d.body_end) for d in report.declarations], [('class','A',1,8,1,8), ('setter','x',2,7,2,7)])
        self.assertEqual([(l.kind,l.in_body) for l in report.lines[2:6]], [('code',False),('code',False),('code',False),('blank',True)])

    def test_cli_many_files_and_revision(self):
        # why: the batching CLI must read immutable blobs and emit one document.
        # catches: reading working files when --rev was specified
        import contextlib
        import io
        import json
        from pathlib import Path
        import subprocess
        import tempfile
        from pattern_core.cli import main
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            subprocess.run(['git','init','-q',directory], check=True)
            subprocess.run(['git','-C',directory,'config','user.name','Test'], check=True)
            subprocess.run(['git','-C',directory,'config','user.email','test@example.invalid'], check=True)
            (repo/'a.py').write_text('def f():\n    return 1\n')
            (repo/'b.dart').write_text('void f() {}\n')
            (repo/'tool').write_text('#!/usr/bin/env python3\ndef run():\n    return 0\n')
            (repo/'types.pyi').write_text('def stub() -> int: ...\n')
            subprocess.run(['git','-C',directory,'add','.'], check=True)
            subprocess.run(['git','-C',directory,'commit','-qm','fixture'], check=True)
            (repo/'a.py').write_text('def broken(:\n')
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = main(['standards','--repo',directory,'--rev','HEAD','a.py','b.dart','tool','types.pyi'])
            self.assertEqual(code, 0)
            files = json.loads(output.getvalue())['files']
            self.assertEqual(sorted(files), ['a.py','b.dart','tool','types.pyi'])
            self.assertEqual(files['a.py']['declarations'][0]['end'], 2)
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = main(['standards','--repo',directory,'a.py'])
            self.assertEqual(code, 1)
            self.assertTrue(json.loads(output.getvalue())['files']['a.py']['errors'])

    def test_dart_anonymous_extension_and_named_local(self):
        # why: scopes without a type name still own bodies, and named locals are declarations.
        # catches: relying only on the top-level declaration index
        text = 'extension on int {\n\n  int get x => this;\n}\nvoid f() {\n  int local() { return 1; }\n  final closure = () => 2;\n}\n'
        report = analyze(text, 'dart')
        self.assertEqual([(d.kind,d.name,d.start,d.end) for d in report.declarations], [('extension','<anonymous>',1,4),('getter','x',3,3),('function','f',5,8),('function','local',6,6)])
        self.assertEqual((report.lines[1].kind,report.lines[1].in_body), ('blank',True))

    def test_stream_multiple_requests(self):
        # why: PATH-only clients share one process for many files.
        # catches: a worker that reads only its first request
        import contextlib
        import io
        import json
        from unittest.mock import patch
        from pattern_core.cli import main
        requests = '\n'.join(json.dumps({'text':text,'language':language}) for text,language in [('void f() {}','dart'),('def g():\n    return 2','python')]) + '\n'
        output = io.StringIO()
        with patch('sys.stdin', io.StringIO(requests)), contextlib.redirect_stdout(output):
            code = main(['standards','--stream'])
        self.assertEqual(code, 0)
        self.assertEqual([json.loads(line)['declarations'][0]['name'] for line in output.getvalue().splitlines()], ['f','g'])

    def test_dart_operators_and_initializer_closure(self):
        # why: operator methods are declarations; initializer closures do not become constructor bodies.
        # catches: omitting operators or selecting the first deeply nested function body
        text = 'class A {\n  final int Function() f;\n  A() : f = (() { return 1; });\n  A operator +(A other) => this;\n  int operator [](int i) => i;\n}\n'
        report = analyze(text, 'dart')
        self.assertEqual([(d.kind,d.name,d.start,d.end,d.body_start,d.body_end) for d in report.declarations], [('class','A',1,6,1,6),('constructor','new',3,3,None,None),('method','+',4,4,4,4),('method','[]',5,5,5,5)])
