"""Tests for pattern self-verification and CLI subcommands."""

import copy
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from contextlib import redirect_stderr, redirect_stdout

from pattern_core.cli import main
from pattern_core.registry import PatternRegistry, _BUILTIN_DIR, load_registry
from pattern_core.types import Advisory, PatternRecord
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
        self.assertEqual(len(listed), 10)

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

            buf = io.StringIO()
            with redirect_stdout(buf):
                code = main(["scan", str(root), "--format", "json"])
            self.assertEqual(code, 0)
            json_payload = json.loads(buf.getvalue())
            self.assertEqual(json_payload["counts"], {"cf.incidental-loop-iterator": 1})
            self.assertEqual(json_payload["matches"][0]["anchor"]["name"], "f")
            self.assertNotIn("roles", json_payload["matches"][0])

    def test_cli_scan_absolute_path_inside_matches_relative_and_outside_is_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            outside = Path(tmp) / "outside"
            (root / "lib").mkdir(parents=True)
            outside.mkdir()
            (root / "lib" / "a.py").write_text(
                "def run(items):\n    for item in items:\n        tick()\n",
                encoding="utf-8",
            )
            rel_out, abs_out, err_out = io.StringIO(), io.StringIO(), io.StringIO()
            with redirect_stdout(rel_out):
                rel_code = main(["scan", str(root), "--path", "lib"])
            with redirect_stdout(abs_out):
                abs_code = main(["scan", str(root), "--path", str(root / "lib")])
            self.assertEqual(rel_code, 0)
            self.assertEqual(abs_code, 0)
            self.assertEqual(abs_out.getvalue(), rel_out.getvalue())
            self.assertIn("matches=1", abs_out.getvalue())

            with redirect_stderr(err_out):
                out_code = main(["scan", str(root), "--path", str(outside)])
            self.assertEqual(out_code, 2)
            self.assertIn("outside", err_out.getvalue())

    def test_verify_records_matcher_failure_and_checks_remaining_patterns(self):
        broken = PatternRecord(
            id="proj.typo-kind",
            version=1,
            name="Typo kind",
            domain="code",
            polarity="bad",
            default_level="advisory",
            tags=(),
            claim="c",
            rationale=None,
            source_meta=None,
            epistemic_limit="e",
            advisory=Advisory(summary="s", rework=("r",)),
            roles=(),
            matchers={"python": {"rule": {"kind": "for_statment"}}},
            examples={"python": {"bad": [{"code": "for x in y:\n    pass\n"}], "good": [{"code": "pass\n"}]}},
            dictionary="project",
            source="typo.json",
        )
        valid = load_registry().get("cf.incidental-loop-iterator")
        report = verify_registry(PatternRegistry((broken, valid)))
        self.assertFalse(report.ok)
        self.assertEqual(report.checked, 1 + len(valid.matchers))
        self.assertEqual(len(report.failures), 1)
        self.assertEqual(report.failures[0].pattern_id, "proj.typo-kind")
        self.assertEqual(report.failures[0].language, "python")
        self.assertIn("for_statment", report.failures[0].detail)

    def test_cli_bad_kind_and_unexpected_crash_exit_codes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            typo = root / "typo.json"
            typo.write_text(
                json.dumps(
                    {
                        "schema": 1,
                        "id": "proj.typo-kind",
                        "version": 1,
                        "name": "Typo kind",
                        "domain": "code",
                        "polarity": "bad",
                        "default_level": "advisory",
                        "claim": "c",
                        "epistemic_limit": "e",
                        "advisory": {"summary": "s", "rework": ["r"]},
                        "matchers": {"python": {"rule": {"kind": "for_statment"}}},
                        "examples": {
                            "python": {
                                "bad": [{"code": "for x in y:\n    pass\n"}],
                                "good": [{"code": "pass\n"}],
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            (root / "a.py").write_text("for x in y:\n    pass\n", encoding="utf-8")

            v_err, s_err = io.StringIO(), io.StringIO()
            with redirect_stderr(v_err):
                v_code = main(["verify", "--project", str(typo)])
            with redirect_stderr(s_err):
                s_code = main(["scan", str(root), "--project", str(typo)])
            self.assertEqual(v_code, 2)
            self.assertEqual(s_code, 2)
            self.assertIn("for_statment", v_err.getvalue())
            self.assertIn("(fix:", v_err.getvalue())
            self.assertIn("for_statment", s_err.getvalue())
            self.assertIn("(fix:", s_err.getvalue())

            c_err = io.StringIO()
            with patch("pattern_core.cli._cmd_list", side_effect=RuntimeError("boom")):
                with redirect_stderr(c_err):
                    c_code = main(["list"])
            self.assertEqual(c_code, 3)
            self.assertIn("boom", c_err.getvalue())

    def test_builtin_examples_catch_bare_kind_weakening(self):
        survivors: list[str] = []
        for path in sorted(_BUILTIN_DIR.rglob("*.json")):
            raw = json.loads(path.read_text(encoding="utf-8"))
            for lang, matcher in raw["matchers"].items():
                broken = copy.deepcopy(raw)
                if "rule" in matcher:
                    rule = matcher["rule"]
                    kind = rule.get("kind") or {"any": rule.get("any")}
                    weak = {"rule": {"kind": kind} if isinstance(kind, str) else kind}
                else:
                    weak = {"pattern": {"context": "void _() { $R.$M($$$A); }", "selector": "call_expression"}}
                broken["matchers"] = {lang: weak}
                broken["examples"] = {lang: raw["examples"][lang]}
                with tempfile.TemporaryDirectory() as tmp:
                    Path(tmp, "p.json").write_text(json.dumps(broken), encoding="utf-8")
                    rep = verify_registry(load_registry(builtin=False, personal=Path(tmp)))
                if rep.ok:
                    survivors.append(f"{raw['id']}[{lang}]")
        self.assertEqual(survivors, [])

    def test_builtin_examples_protect_continue_exclusion(self):
        def drop_continue_not(obj):
            if isinstance(obj, dict):
                return {k: drop_continue_not(v) for k, v in obj.items()}
            if isinstance(obj, list):
                out = []
                for item in obj:
                    if isinstance(item, dict) and "not" in item and "continue_statement" in json.dumps(item["not"]):
                        continue
                    out.append(drop_continue_not(item))
                return out
            return obj

        survivors: list[str] = []
        for name in ("unconditional_loop_exit", "while_as_counting_for"):
            raw = json.loads((_BUILTIN_DIR / "control_flow" / f"{name}.json").read_text(encoding="utf-8"))
            for lang, matcher in raw["matchers"].items():
                mutant_rule = drop_continue_not(matcher["rule"])
                self.assertNotEqual(mutant_rule, matcher["rule"], f"expected continue exclusion in {raw['id']}[{lang}]")
                broken = copy.deepcopy(raw)
                broken["matchers"] = {lang: {**matcher, "rule": mutant_rule}}
                broken["examples"] = {lang: raw["examples"][lang]}
                with tempfile.TemporaryDirectory() as tmp:
                    Path(tmp, "p.json").write_text(json.dumps(broken), encoding="utf-8")
                    rep = verify_registry(load_registry(builtin=False, personal=Path(tmp)))
                if rep.ok:
                    survivors.append(f"{raw['id']}[{lang}]")
        self.assertEqual(survivors, [])


if __name__ == "__main__":
    unittest.main()
