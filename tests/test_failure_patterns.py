"""Failure propagation and configured timeout checks through the scanner seam."""

import json
from pathlib import Path
import tempfile
import unittest

from pattern_core.languages import parse_source
from pattern_core.registry import load_registry
from pattern_core.scanner import match_file
from pattern_core.suppressions import AllowConfig
from pattern_core.types import ConfigError


class FailurePatternTests(unittest.TestCase):
    def matches(self, source, language, config=None):
        parsed = parse_source(source, language, path='probe.' + ('py' if language == 'python' else 'dart'))
        self.assertEqual(parsed.parse_errors, ())
        return match_file(parsed, load_registry(), allow_config=config)

    def test_swallowing_handlers_in_both_languages(self):
        # WHY: typed logging-only handlers escape broad-catch and empty-catch linters.
        # catches: omitting the swallowed-error matcher leaves these handlers invisible.
        cases = [
            ('python', 'try:\n    work()\nexcept ValueError:\n    logger.exception("failed")\n'),
            ('python', 'try:\n    work()\nexcept Exception:\n    pass\n'),
            ('dart', 'void f() { try { work(); } on Exception catch (e) { debugPrint("failed"); } }'),
            ('dart', 'void f() { try { work(); } catch (_) {} }'),
            ('dart', 'void f() { try { work(); } on Exception {} }'),
        ]
        for language, source in cases:
            with self.subTest(language=language, source=source):
                matches = self.matches(source, language).matches
                self.assertEqual([m.pattern_id for m in matches], ['failure.swallowed-error'])

    def test_recovery_and_rationale_exclude_only_their_handler(self):
        # WHY: recovery, nested scopes, and rationale must not be confused with swallowing.
        # catches: ignoring statement kinds flags assignment and recovery handlers.
        python_bodies = ['raise', 'return Error(e)', 'failed = e', 'state.error = e',
                         'recover(e)', '# optional shutdown\n    pass', '"""Optional shutdown."""\n    pass',
                         'def later():\n        raise e\n    logger.error("failed")']
        dart_bodies = ['rethrow;', 'return Error(e);', 'failed = e;', 'state.error = e;',
                       'recover(e);', '// optional shutdown\n', 'void later() { throw e; } log("failed");']
        for language, bodies in [('python', python_bodies), ('dart', dart_bodies)]:
            for body in bodies:
                with self.subTest(language=language, body=body):
                    source = ('def f():\n try:\n    work()\n except Exception as e:\n    ' + body + '\n') if language == 'python' else ('void f() { try { work(); } catch(e) { ' + body + ' } }')
                    result = self.matches(source, language)
                    self.assertEqual([m for m in result.matches if m.pattern_id == 'failure.swallowed-error'], [])
            positive = 'try:\n    work()\nexcept ValueError:\n    print("failed")\n' if language == 'python' else 'void f() { try { work(); } catch(e) { log("failed"); } }'
            self.assertEqual(len(self.matches(positive, language).matches), 1)

    def test_sibling_comments_and_string_contents_do_not_exempt(self):
        # WHY: rationale belongs to the handler; strings mentioning recovery are logging.
        # catches: searching the whole try statement for comments hides unrelated handlers.
        sources = [
            ('python', 'try:\n    # recover by retry elsewhere\n    work()\nexcept ValueError:\n    logger.error("return raise # not rationale")\n'),
            ('dart', 'void f() { try { /* retry elsewhere */ work(); } catch(e) { log("return rethrow // not rationale"); } }'),
        ]
        for language, source in sources:
            with self.subTest(language=language):
                self.assertEqual(len(self.matches(source, language).matches), 1)

    def test_handler_suppression(self):
        # WHY: callers must be able to suppress an intentional boundary with a reason.
        # catches: bypassing normal scanner suppression reports an allowed handler.
        source = 'try:\n    work()\n# pattern-core: allow failure.swallowed-error optional diagnostic failure\nexcept ValueError:\n    logger.error("failed")\n'
        result = self.matches(source, 'python')
        self.assertEqual((len(result.matches), len(result.suppressed)), (0, 1))

    def test_timeout_chain_and_exact_callee_selection(self):
        # WHY: only a timeout on the awaited receiver chain bounds the configured call.
        # catches: treating argument timeouts as outer deadlines misses the first call.
        config = AllowConfig(timeout_callees=('io.write', 'channel.invokeMethod'))
        source = '''void f() async {
  await io.write(input.timeout(d));
  await io.write(input).then(done);
  await (channel.invokeMethod<void>('x'));
  await io.write(input).timeout(d).then(done);
  await (io.write(input)).timeout(d);
  await other.write(input);
  await wrap(io.write(input));
  await io.write(input, message: '.timeout(');
  await io /* bridge */ . write(input);
}'''
        result = self.matches(source, 'dart', config)
        self.assertEqual([(m.pattern_id, m.line) for m in result.matches], [
            ('failure.await-without-timeout', 2), ('failure.await-without-timeout', 3),
            ('failure.await-without-timeout', 4), ('failure.await-without-timeout', 9),
            ('failure.await-without-timeout', 10)])
        self.assertEqual(self.matches(source, 'dart').matches, ())

    def test_timeout_config_validation_and_suppression(self):
        # WHY: malformed lists must fail before scanning rather than silently disable checks.
        # catches: accepting a string list value configures one character at a time.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / '.pattern-core.json'
            path.write_text(json.dumps({'schema': 1, 'timeout_callees': ['io.write']}))
            config = AllowConfig.load(path)
            source = '''void f() async {
  // pattern-core: allow failure.await-without-timeout deadline enforced by caller
  await io.write(input);
}'''
            result = self.matches(source, 'dart', config)
            self.assertEqual((len(result.matches), len(result.suppressed)), (0, 1))
            for bad in ['io.write', [1], [''], ['io.*'], ['io.write', 'io.write']]:
                path.write_text(json.dumps({'schema': 1, 'timeout_callees': bad}))
                with self.subTest(bad=bad), self.assertRaises(ConfigError):
                    AllowConfig.load(path)

    def test_logging_mutations_and_multiple_handlers(self):
        # WHY: a log argument can persist failure state; rationale applies per handler.
        # catches: checking only the top-level logging call reports state mutations.
        for body in ['log(failed = e);', 'log(failed++);', 'log(++failed);']:
            source = 'void f() { try { work(); } catch(e) { ' + body + ' } }'
            with self.subTest(body=body):
                self.assertEqual(self.matches(source, 'dart').matches, ())
        source = """void f() {
  try { work(); }
  on ArgumentError { /* optional input */ }
  on Exception catch(e) { log('failed'); }
}"""
        self.assertEqual([m.line for m in self.matches(source, 'dart').matches], [4])

    def test_configured_timeout_scans_through_cli(self):
        # WHY: the project config must reach matching in the normal CLI scan path.
        # catches: loading timeout_callees without forwarding it to matching gives no finding.
        from contextlib import redirect_stdout
        import io
        from pattern_core.cli import main
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / '.pattern-core.json').write_text(json.dumps({'schema': 1, 'timeout_callees': ['io.write']}))
            (root / 'probe.dart').write_text('void f() async { await io.write(bytes); }')
            output = io.StringIO()
            with redirect_stdout(output):
                code = main(['scan', str(root), '--format', 'json'])
            self.assertEqual(code, 0)
            self.assertEqual([m['pattern_id'] for m in json.loads(output.getvalue())['matches']], ['failure.await-without-timeout'])
