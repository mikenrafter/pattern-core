"""Traits: a property a family of patterns shares, held through a `trait:<name>` tag."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from pattern_core.registry import PatternValidationError, known_traits, load_registry
from tests.test_registry import sample_pattern


class Traits(unittest.TestCase):
    def test_caller_context_is_known_and_listener_registration_holds_it(self):
        # WHY: owner, 2026-12-18: minimum necessary caller context is "a trait that a pattern may hold".
        self.assertIn("caller-context", known_traits())
        holders = [p.id for p in load_registry().patterns if "trait:caller-context" in p.tags]
        self.assertEqual(holders, ["dart.listener-registration"])

    def test_an_unknown_trait_tag_fails_to_load(self):
        # catches: a misspelt trait that silently leaves a pattern out of its family
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "project.json"
            pattern = sample_pattern("custom.traited")
            pattern["tags"] = ["trait:caller-contxt"]
            path.write_text(json.dumps(pattern), encoding="utf-8")
            with self.assertRaises(PatternValidationError) as raised:
                load_registry(project=path)
            self.assertIn("unknown trait 'trait:caller-contxt'", str(raised.exception))

    def test_list_filters_by_trait(self):
        out = subprocess.run([sys.executable, "-m", "pattern_core", "list", "--trait", "caller-context", "--json"],
                             capture_output=True, text=True, check=True).stdout
        rows = json.loads(out)
        self.assertEqual([(r["id"], r["traits"]) for r in rows], [("dart.listener-registration", ["caller-context"])])


if __name__ == "__main__":
    unittest.main()
