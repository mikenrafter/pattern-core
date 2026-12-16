"""Tests for pattern self-verification and CLI subcommands."""

import io
import json
from pathlib import Path
import tempfile
import unittest
from contextlib import redirect_stdout

from pattern_core.cli import main
from pattern_core.registry import load_registry
from pattern_core.verify import verify_registry


class VerifyAndCliTests(unittest.TestCase):
    def test_verify_passes_on_every_builtin_pattern(self):
        registry = load_registry()
        report = verify_registry(registry)
        self.assertTrue(report.ok, msg="\n".join(f.detail for f in report.failures))
        self.assertGreaterEqual(report.checked, 8)

    def test_verify_catches_broken_examples(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad_example.json"
            path.write_text(
                json.dumps(
                    {
                        "schema": 1,
                        "id": "custom.failing-check",
                        "version": 1,
                        "name": "Failing check",
                        "domain": "code",
                        "polarity": "bad",
                        "default_level": "advisory",
                        "claim": "Finds foo.",
                        "epistemic_limit": "Direct call only.",
                        "advisory": {"summary": "Avoid foo.", "rework": ["Use bar."]},
                        "matchers": {"python": {"pattern": "foo()"}},
                        "examples": {
                            "python": {
                                "bad": [{"code": "def f():\n    bar()\n"}],
                                "good": [{"code": "def f():\n    foo()\n"}],
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            reg = load_registry(builtin=False, project=path)
            report = verify_registry(reg)
            self.assertFalse(report.ok)
            self.assertGreaterEqual(len(report.failures), 2)

    def test_cli_list_verify_and_scan(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(["list", "--json"])
        self.assertEqual(code, 0)
        listed = json.loads(buf.getvalue())
        self.assertEqual(len(listed), 8)

        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(["verify", "--json"])
        self.assertEqual(code, 0)
        verified = json.loads(buf.getvalue())
        self.assertTrue(verified["ok"])

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "demo.py").write_text(
                "def f(xs):\n    for item in xs:\n        tick()\n",
                encoding="utf-8",
            )
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = main(["scan", str(root), "--format", "handoff"])
            self.assertEqual(code, 0)
            payload = json.loads(buf.getvalue())
            self.assertEqual(len(payload["handoffs"]), 1)
            self.assertEqual(payload["handoffs"][0]["match"]["pattern_id"], "cf.incidental-loop-iterator")


if __name__ == "__main__":
    unittest.main()
