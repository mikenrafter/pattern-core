"""Tests for schema validation, pattern loading, and dictionary precedence."""

import json
from pathlib import Path
import tempfile
import unittest

from pattern_core.registry import PatternValidationError, load_registry


def sample_pattern(pattern_id="custom.sample", name="Sample rule", level="advisory"):
    return {
        "schema": 1,
        "id": pattern_id,
        "version": 1,
        "name": name,
        "domain": "code",
        "polarity": "bad",
        "default_level": level,
        "tags": ["sample"],
        "claim": "Calls forbidden helper.",
        "rationale": "Avoids hidden global state.",
        "epistemic_limit": "Matches direct calls by identifier only.",
        "advisory": {
            "summary": "Replace calls to forbiddenHelper.",
            "rework": ["Pass explicit dependencies instead of calling forbiddenHelper."],
        },
        "matchers": {
            "python": {
                "pattern": "forbidden_helper($$$ARGS)",
            }
        },
        "examples": {
            "python": {
                "bad": [{"code": "def f():\n    forbidden_helper(1)\n", "expect_lines": [2]}],
                "good": [{"code": "def f(dep):\n    dep.run(1)\n"}],
            }
        },
    }


class RegistryTests(unittest.TestCase):
    def test_builtin_registry_contains_control_flow_and_dart_starters(self):
        registry = load_registry()
        ids = {p.id for p in registry.patterns}
        expected_cf = {
            "cf.incidental-loop-iterator",
            "cf.unconditional-loop-exit",
            "cf.while-as-counting-for",
            "cf.loop-cursor-mutated-in-body",
            "cf.mutating-iterated-collection",
        }
        expected_dart = {
            "dart.inherited-dependency",
            "dart.listener-registration",
            "dart.set-state",
        }
        expected_failure = {"failure.swallowed-error", "failure.await-without-timeout", "failure.unknown-as-verdict"}
        self.assertEqual(ids, expected_cf | expected_dart | expected_failure)
        self.assertNotIn("dart.async-state-unmounted", ids)

        for cid in expected_cf:
            pat = registry.get(cid)
            self.assertEqual(pat.default_level, "advisory")
            self.assertEqual(pat.polarity, "bad")
            self.assertEqual(pat.dictionary, "builtin")

        for did in expected_dart:
            pat = registry.get(did)
            self.assertEqual(pat.polarity, "advisory")
            self.assertEqual(pat.default_level, "info")

    def test_precedence_personal_overrides_project_overrides_builtin(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proj = root / "project.json"
            pers = root / "personal.json"

            proj_pat = sample_pattern("cf.incidental-loop-iterator", name="Project override", level="error")
            pers_pat = sample_pattern("cf.incidental-loop-iterator", name="Personal override", level="info")

            proj.write_text(json.dumps(proj_pat), encoding="utf-8")
            pers.write_text(json.dumps({"schema": 1, "name": "personal-pack", "patterns": [pers_pat]}), encoding="utf-8")

            reg_proj = load_registry(project=proj)
            p_proj = reg_proj.get("cf.incidental-loop-iterator")
            self.assertEqual(p_proj.name, "Project override")
            self.assertEqual(p_proj.dictionary, "project")
            self.assertEqual(p_proj.source, str(proj))

            reg_pers = load_registry(project=proj, personal=pers)
            p_pers = reg_pers.get("cf.incidental-loop-iterator")
            self.assertEqual(p_pers.name, "Personal override")
            self.assertEqual(p_pers.dictionary, "personal")
            self.assertEqual(p_pers.source, str(pers))

            reg_all = load_registry(project=proj, personal=pers, override_mode="keep_all")
            matching = [p for p in reg_all.patterns if p.id == "cf.incidental-loop-iterator"]
            self.assertEqual([p.dictionary for p in matching], ["builtin", "project", "personal"])

    def test_directory_bundle_and_filters(self):
        with tempfile.TemporaryDirectory() as tmp:
            pack_dir = Path(tmp) / "pack"
            pack_dir.mkdir()
            (pack_dir / "a.json").write_text(json.dumps(sample_pattern("custom.a")), encoding="utf-8")
            good_pat = {
                "schema": 1,
                "id": "custom.good-idiom",
                "version": 1,
                "name": "Good idiom",
                "domain": "test",
                "polarity": "good",
                "default_level": "info",
                "claim": "Uses explicit assertion.",
                "epistemic_limit": "Checks direct call name.",
                "advisory": {"summary": "Good explicit assertion witness.", "rework": []},
                "matchers": {"python": {"pattern": "assert_equal($A, $B)"}},
                "examples": {
                    "python": {
                        "good": [{"code": "def test_it():\n    assert_equal(1, 1)\n"}],
                        "non_match": [{"code": "def test_it():\n    pass\n"}],
                    }
                },
            }
            (pack_dir / "b.json").write_text(json.dumps(good_pat), encoding="utf-8")

            reg = load_registry(builtin=False, project=pack_dir, domains={"test"}, polarities={"good"})
            self.assertEqual([p.id for p in reg.patterns], ["custom.good-idiom"])

    def test_validation_reports_all_errors_with_fix_hints(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad_file = Path(tmp) / "broken.json"
            bad_obj = {
                "schema": 1,
                "id": "NotValidId",
                "version": 0,
                "name": "",
                "domain": "code",
                "polarity": "bad",
                "default_level": "advisory",
                "claim": "Broken record.",
                "epistemic_limit": "None.",
                "advisory": {"summary": "Broken.", "rework": []},
                "matchers": {"python": {"pattern": "foo()"}},
                "examples": {},
                "extra_unknown_key": True,
            }
            bad_file.write_text(json.dumps(bad_obj), encoding="utf-8")

            with self.assertRaises(PatternValidationError) as ctx:
                load_registry(builtin=False, project=bad_file)
            msg = str(ctx.exception)
            self.assertIn(str(bad_file), msg)
            self.assertIn("(fix:", msg)
            self.assertGreaterEqual(len(ctx.exception.problems), 3)

    def test_duplicate_ids_within_same_layer_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = Path(tmp) / "dup.json"
            p = sample_pattern("custom.dup")
            bundle.write_text(json.dumps({"schema": 1, "name": "dup", "patterns": [p, p]}), encoding="utf-8")
            with self.assertRaises(PatternValidationError):
                load_registry(builtin=False, project=bundle)

    def test_invalid_node_kind_fails_at_load_with_fix_hint(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad_file = Path(tmp) / "typo.json"
            bad_pat = sample_pattern("proj.typo-kind")
            bad_pat["matchers"] = {"python": {"rule": {"kind": "for_statment"}}}
            bad_file.write_text(json.dumps(bad_pat), encoding="utf-8")
            with self.assertRaises(PatternValidationError) as ctx:
                load_registry(builtin=False, project=bad_file)
            msg = str(ctx.exception)
            self.assertIn("for_statment", msg)
            self.assertIn("(fix:", msg)


if __name__ == "__main__":
    unittest.main()
