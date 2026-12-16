"""Tests for inline allow comments and project suppression configuration."""

import json
from pathlib import Path
import tempfile
import unittest

from pattern_core.languages import parse_source
from pattern_core.registry import load_registry
from pattern_core.scanner import match_file, scan
from pattern_core.snapshots import WorktreeSnapshot
from pattern_core.suppressions import AllowConfig, ConfigError


class SuppressionTests(unittest.TestCase):
    def setUp(self):
        self.registry = load_registry()

    def test_inline_allow_above_and_same_line_with_canonical_and_tq_alias(self):
        dart_above = (
            "void run(List<int> xs) {\n"
            "  // pattern-core: allow cf.incidental-loop-iterator repeats action per element\n"
            "  for (final x in xs) {\n"
            "    tick();\n"
            "  }\n"
            "}\n"
        )
        res = match_file(parse_source(dart_above, "dart", path="a.dart"), self.registry)
        self.assertEqual(res.matches, ())
        self.assertEqual(len(res.suppressed), 1)
        self.assertEqual(res.suppressed[0].pattern_id, "cf.incidental-loop-iterator")
        self.assertEqual(res.suppressed[0].suppression_reason, "repeats action per element")
        self.assertEqual(res.diagnostics, ())

        py_alias = (
            "def run(xs):\n"
            "    for x in xs:  # tq: allow cf.incidental-loop-iterator legacy suppression stays valid\n"
            "        tick()\n"
        )
        res_py = match_file(parse_source(py_alias, "python", path="a.py"), self.registry)
        self.assertEqual(res_py.matches, ())
        self.assertEqual(len(res_py.suppressed), 1)
        self.assertEqual(res_py.suppressed[0].suppression_reason, "legacy suppression stays valid")
        self.assertEqual(res_py.diagnostics, ())

    def test_short_reason_and_unknown_rule_emit_invalid_suppression(self):
        short_reason = (
            "void run(List<int> xs) {\n"
            "  // pattern-core: allow cf.incidental-loop-iterator ok\n"
            "  for (final x in xs) {\n"
            "    tick();\n"
            "  }\n"
            "}\n"
        )
        res = match_file(parse_source(short_reason, "dart", path="short.dart"), self.registry)
        self.assertEqual(len(res.matches), 1)
        self.assertEqual(res.suppressed, ())
        self.assertTrue(any(d.code == "invalid-suppression" and d.level == "error" for d in res.diagnostics))

        unknown_rule = (
            "def run(xs):\n"
            "    # pattern-core: allow cf.does-not-exist explain with enough words\n"
            "    pass\n"
        )
        res_unk = match_file(parse_source(unknown_rule, "python", path="unk.py"), self.registry)
        self.assertTrue(any(d.code == "invalid-suppression" and d.level == "error" for d in res_unk.diagnostics))

    def test_unused_suppression_emits_advisory_diagnostic(self):
        src = (
            "def run(xs):\n"
            "    # pattern-core: allow cf.incidental-loop-iterator no matching loop below\n"
            "    return len(xs)\n"
        )
        res = match_file(parse_source(src, "python", path="unused.py"), self.registry)
        self.assertEqual(res.matches, ())
        self.assertEqual(res.suppressed, ())
        self.assertTrue(any(d.code == "unused-suppression" and d.level == "advisory" for d in res.diagnostics))

    def test_parse_error_cannot_be_suppressed(self):
        broken = (
            "# pattern-core: allow parse-error broken file cannot silence parser\n"
            "def broken(:\n"
            "    pass\n"
        )
        res = match_file(parse_source(broken, "python", path="broken.py"), self.registry)
        codes = {d.code for d in res.diagnostics}
        self.assertIn("parse-error", codes)
        self.assertIn("invalid-suppression", codes)

    def test_project_config_excludes_allow_paths_and_requires_downgrade_reason(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / ".pattern-core.json"
            cfg_path.write_text(
                json.dumps(
                    {
                        "schema": 1,
                        "exclude_globs": ["**/*.g.dart"],
                        "rules": {
                            "cf.incidental-loop-iterator": {
                                "level": "off",
                                "reason": "Legacy generated adapters iterate without using items",
                            },
                            "cf.unconditional-loop-exit": {"level": "error"},
                        },
                        "allow_paths": {
                            "cf.loop-cursor-mutated-in-body": ["lib/lexer/*.dart"],
                        },
                    }
                ),
                encoding="utf-8",
            )
            cfg = AllowConfig.load(cfg_path)
            self.assertTrue(cfg.is_excluded("lib/foo.g.dart"))
            self.assertFalse(cfg.is_excluded("lib/foo.dart"))
            self.assertEqual(cfg.level_override("cf.incidental-loop-iterator"), "off")
            self.assertEqual(cfg.level_override("cf.unconditional-loop-exit"), "error")
            self.assertTrue(cfg.is_path_allowed("cf.loop-cursor-mutated-in-body", "lib/lexer/sql.dart"))

            bad_cfg = Path(tmp) / "bad.json"
            bad_cfg.write_text(
                json.dumps({"schema": 1, "rules": {"cf.unconditional-loop-exit": {"level": "off"}}}),
                encoding="utf-8",
            )
            with self.assertRaises(ConfigError):
                AllowConfig.load(bad_cfg)

    def test_scan_applies_project_config_exclusions_level_overrides_and_allow_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "lib").mkdir()
            (root / "lib" / "gen.g.dart").write_text(
                "void f(List<int> xs) {\n  for (final x in xs) {\n    tick();\n  }\n}\n",
                encoding="utf-8",
            )
            (root / "lib" / "lexer.dart").write_text(
                "void f(List<int> xs) {\n"
                "  for (var i = 0; i < xs.length; i++) {\n"
                "    i++;\n"
                "  }\n"
                "}\n",
                encoding="utf-8",
            )
            (root / "lib" / "app.dart").write_text(
                "int? first(List<int> xs) {\n"
                "  for (final x in xs) {\n"
                "    return x;\n"
                "  }\n"
                "  return null;\n"
                "}\n"
                "void repeat(List<int> xs) {\n"
                "  for (final x in xs) {\n"
                "    tick();\n"
                "  }\n"
                "}\n",
                encoding="utf-8",
            )
            cfg_path = root / ".pattern-core.json"
            cfg_path.write_text(
                json.dumps(
                    {
                        "schema": 1,
                        "exclude_globs": ["**/*.g.dart"],
                        "rules": {
                            "cf.incidental-loop-iterator": {
                                "level": "off",
                                "reason": "Disabled for this synthetic fixture",
                            },
                            "cf.unconditional-loop-exit": {"level": "error"},
                        },
                        "allow_paths": {
                            "cf.loop-cursor-mutated-in-body": ["lib/lexer.dart"],
                        },
                    }
                ),
                encoding="utf-8",
            )
            cfg = AllowConfig.load(cfg_path)
            res = scan(WorktreeSnapshot(root), self.registry, allow_config=cfg)

            self.assertEqual([s.path for s in res.skipped], ["lib/gen.g.dart"])
            self.assertEqual(len(res.matches), 1)
            self.assertEqual(res.matches[0].pattern_id, "cf.unconditional-loop-exit")
            self.assertEqual(res.matches[0].level, "error")
            suppressed_ids = {m.pattern_id for m in res.suppressed}
            self.assertEqual(
                suppressed_ids,
                {"cf.incidental-loop-iterator", "cf.loop-cursor-mutated-in-body"},
            )


if __name__ == "__main__":
    unittest.main()
