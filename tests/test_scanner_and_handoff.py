"""Tests for scanning, path and line filtering, and model-handoff formatting."""

from pathlib import Path
import tempfile
import unittest

from pattern_core.handoff import format_model_handoff
from pattern_core.languages import parse_source
from pattern_core.registry import load_registry
from pattern_core.scanner import match_file, scan
from pattern_core.snapshots import WorktreeSnapshot


class ScannerAndHandoffTests(unittest.TestCase):
    def setUp(self):
        self.registry = load_registry()

    def test_match_file_captures_roles_and_enclosing_anchor(self):
        src = (
            "class Probe {\n"
            "  void tickAll(List<int> items) {\n"
            "    for (final item in items) {\n"
            "      ping();\n"
            "    }\n"
            "  }\n"
            "}\n"
        )
        parsed = parse_source(src, "dart", path="lib/probe.dart")
        res = match_file(parsed, self.registry)
        self.assertEqual(len(res.matches), 1)
        m = res.matches[0]
        self.assertEqual(m.pattern_id, "cf.incidental-loop-iterator")
        self.assertEqual(m.line, 3)
        self.assertEqual(m.end_line, 5)
        self.assertEqual(m.captures.get("VAR"), "item")
        self.assertIn("VAR", m.roles)
        self.assertIsNotNone(m.anchor)
        self.assertEqual(m.anchor.name, "tickAll")
        self.assertEqual(m.anchor.owner, "Probe")

    def test_scan_filters_by_path_prefix_and_changed_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "lib").mkdir()
            (root / "test").mkdir()
            (root / "lib" / "a.py").write_text(
                "def first(xs):\n"
                "    for x in xs:\n"
                "        break\n"
                "\n"
                "def second(xs):\n"
                "    for y in xs:\n"
                "        return y\n",
                encoding="utf-8",
            )
            (root / "test" / "b.py").write_text(
                "def t(xs):\n    for x in xs:\n        break\n",
                encoding="utf-8",
            )

            snap = WorktreeSnapshot(root)
            lib_only = scan(snap, self.registry, paths=["lib/"])
            self.assertTrue(all(m.path.startswith("lib/") for m in lib_only.matches))
            self.assertGreaterEqual(len(lib_only.matches), 2)

            line_filtered = scan(
                snap,
                self.registry,
                paths=["lib/"],
                changed_lines={"lib/a.py": {6}},
            )
            self.assertTrue(line_filtered.matches)
            self.assertTrue(all(m.line <= 6 <= m.end_line for m in line_filtered.matches))

    def test_format_model_handoff_payload_shape(self):
        src = (
            "class ProbeRun {\n"
            "  int? firstLatencyMs(List<Cmd> commands, int first) {\n"
            "    for (final c in commands) {\n"
            "      if (c.written) return first;\n"
            "      break;\n"
            "    }\n"
            "    return null;\n"
            "  }\n"
            "}\n"
        )
        parsed = parse_source(src, "dart", path="lib/probe_run.dart")
        res = match_file(parsed, self.registry)
        m = next(item for item in res.matches if item.pattern_id == "cf.unconditional-loop-exit")
        pattern = self.registry.get(m.pattern_id)
        payload = format_model_handoff(
            m,
            pattern,
            src.splitlines(),
            context_lines=2,
            extra={"ledger_hits": 1},
        )
        self.assertEqual(payload["schema"], 1)
        self.assertEqual(payload["match"]["pattern_id"], "cf.unconditional-loop-exit")
        self.assertEqual(payload["match"]["anchor"]["name"], "firstLatencyMs")
        self.assertEqual(payload["match"]["anchor"]["owner"], "ProbeRun")
        self.assertFalse(payload["match"]["suppressed"])
        self.assertEqual(payload["snippet"]["start_line"], 1)
        self.assertEqual(payload["snippet"]["end_line"], 8)
        self.assertTrue(payload["snippet"]["numbered_lines"][2].startswith("3: "))
        self.assertIn("claim", payload["guidance"])
        self.assertIn("rework", payload["guidance"])
        self.assertIn("epistemic_limit", payload["guidance"])
        self.assertTrue(payload["examples"]["bad"])
        self.assertTrue(payload["examples"]["good"])
        self.assertEqual(payload["consumer_context"], {"ledger_hits": 1})


if __name__ == "__main__":
    unittest.main()
