"""Regression tests for stdio fixture failure diagnostics, not paging behavior."""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import test_paging_stdio_e2e as paging


class StdioWorkerDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="paging-stdio-helper-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def child(self, code):
        popen = paging.subprocess.Popen

        def start(command, **kwargs):
            # Retain the fixed interpreter/isolated flags, environment and pipes.
            index = command.index(str(paging.FIXTURE))
            return popen([*command[:index], "-c", code], **kwargs)

        with patch.object(paging.subprocess, "Popen", side_effect=start):
            pipe = paging.StdioWorker(self.root)
        self.addCleanup(pipe.close)
        return pipe

    def test_exit_before_hello_includes_stderr_and_cleanup_does_not_raise_again(self):
        pipe = self.child("import sys; sys.stderr.write('startup evidence 中文\\n'); sys.exit(7)")
        with self.assertRaises(AssertionError) as caught:
            pipe.call("hello")
        self.assertIn("hello", str(caught.exception))
        self.assertIn("startup evidence 中文", str(caught.exception))
        self.assertIn("exit=7", str(caught.exception))
        self.assertTrue(pipe.closed)
        self.assertTrue(all(not reader.is_alive() for reader in pipe.readers))
        self.assertIsNone(pipe.close())

    def test_broken_pipe_before_hello_also_includes_stderr(self):
        pipe = self.child("import sys; sys.stderr.write('already exited evidence\\n'); sys.exit(8)")
        pipe.process.wait(timeout=5)
        # Make this race branch deterministic on all supported pipe implementations.
        with patch.object(pipe.process.stdin, "write", side_effect=BrokenPipeError("closed by child")):
            with self.assertRaises(AssertionError) as caught:
                pipe.call("hello")
        self.assertIn("hello", str(caught.exception))
        self.assertIn("already exited evidence", str(caught.exception))
        self.assertIn("exit=8", str(caught.exception))

    def test_nonzero_exit_in_close_includes_stderr(self):
        pipe = self.child("import sys; sys.stderr.write('nonzero exit evidence\\n'); sys.exit(9)")
        pipe.process.wait(timeout=5)
        with self.assertRaises(AssertionError) as caught:
            pipe.close()
        self.assertIn("worker exit code was 9", str(caught.exception))
        self.assertIn("nonzero exit evidence", str(caught.exception))
        self.assertIsNone(pipe.close())

    def test_stderr_is_drained_but_retention_and_exception_are_bounded(self):
        pipe = self.child(
            "import sys; sys.stderr.buffer.write(b'HEAD\\n' + b'x' * 200000 + b'\\nTAIL'); sys.exit(10)"
        )
        with self.assertRaises(AssertionError) as caught:
            pipe.call("hello")
        text = str(caught.exception)
        self.assertIn("HEAD", text)
        self.assertIn("TAIL", text)
        self.assertIn("stderr bytes omitted", text)
        self.assertEqual(pipe.diagnostic_bytes, 200010)
        self.assertLessEqual(sum(map(len, pipe.diagnostics)), paging.MAX_DIAGNOSTIC_BYTES)
        self.assertLess(len(text), paging.MAX_DIAGNOSTIC_BYTES + 1024)

    def test_cleanup_error_is_a_note_on_the_original_communication_error(self):
        pipe = self.child("pass")
        pipe.process.wait(timeout=5)
        original = RuntimeError("original communication failure")
        with patch.object(pipe, "_call", side_effect=original), \
                patch.object(pipe.process, "wait", side_effect=OSError("injected cleanup failure")):
            with self.assertRaises(RuntimeError) as caught:
                pipe.call("hello")
        self.assertIs(caught.exception, original)
        self.assertIn("injected cleanup failure", "\n".join(original.__notes__))
        self.assertTrue(pipe.closed)

    def test_cleanup_error_cannot_replace_nonzero_exit_in_close(self):
        pipe = self.child("import sys; sys.stderr.write('primary stderr\\n'); sys.exit(11)")
        pipe.process.wait(timeout=5)
        with patch.object(pipe.process, "wait", side_effect=OSError("injected cleanup failure")):
            with self.assertRaises(AssertionError) as caught:
                pipe.close()
        self.assertIn("worker exit code was 11", str(caught.exception))
        self.assertIn("primary stderr", str(caught.exception))
        self.assertIn("injected cleanup failure", str(caught.exception))

    def test_successful_shutdown_still_rejects_any_stderr(self):
        code = """import json, sys
sys.stderr.write('unexpected successful-child diagnostics\\n')
for line in sys.stdin:
    request = json.loads(line)
    result = {'shutdown': True} if request['command'] == 'shutdown' else {}
    print(json.dumps({'protocolVersion': 1, 'requestId': request['requestId'],
                     'type': 'response', 'ok': True, 'result': result}), flush=True)
    if request['command'] == 'shutdown':
        break
"""
        pipe = self.child(code)
        self.assertEqual(pipe.call("hello"), {})
        with self.assertRaises(AssertionError) as caught:
            pipe.close()
        self.assertIn("worker wrote unexpected diagnostics", str(caught.exception))
        self.assertIn("unexpected successful-child diagnostics", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
