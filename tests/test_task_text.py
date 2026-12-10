"""Task text a provider CLI cannot be sent is refused before anything starts."""

import argparse
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from firstchair import conductor
from firstchair.cli import main
from firstchair.delegation import DelegateError, read_task
from firstchair.task_text import check_task, read_utf8

BAD = "fix the \udcff byte"  # How Python keeps a non-UTF-8 byte from argv.


class TaskTextTests(unittest.TestCase):
    def test_check_task(self):
        self.assertEqual(check_task("sort the cards"), "sort the cards")
        self.assertEqual(check_task("trier les cartes, 整理"), "trier les cartes, 整理")
        for task, message in (("", "contain text"), ("  \n", "contain text"), (None, "contain text"),
                              (BAD, "valid UTF-8")):
            with self.subTest(task=task), self.assertRaisesRegex(ValueError, message):
                check_task(task)
        with self.assertRaisesRegex(ValueError, "stdin is not valid UTF-8"):
            read_utf8(b"bad \xff", "stdin")

    def test_run_refuses_before_saving_a_record(self):
        with tempfile.TemporaryDirectory() as folder:
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr), contextlib.redirect_stdout(io.StringIO()):
                code = main(["--state-dir", folder, "--session", "fixture", "run", "--demo", BAD])
            self.assertEqual(code, 1)
            self.assertIn("valid UTF-8", json.loads(stderr.getvalue())["error"])
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_delegate_refuses_a_prompt_file_or_task_that_is_not_utf8(self):
        with tempfile.TemporaryDirectory() as folder:
            prompt = Path(folder) / "prompt.txt"
            prompt.write_bytes(b"bad \xff byte\n")
            for args, message in (
                (argparse.Namespace(prompt_file=str(prompt), task=None), "--prompt-file .* is not valid UTF-8"),
                (argparse.Namespace(prompt_file=None, task=BAD), "valid UTF-8"),
            ):
                with self.subTest(message=message), self.assertRaisesRegex(DelegateError, message):
                    read_task(args)

    def test_a_score_part_with_such_a_task_is_refused_by_name(self):
        with tempfile.TemporaryDirectory() as folder:
            score = Path(folder) / "score.json"
            score.write_text(json.dumps(
                {"parts": [{"name": "first", "seat": "codex", "mode": "read", "task": BAD}]},
            ))
            with self.assertRaisesRegex(DelegateError, "part first: task must be valid UTF-8"):
                conductor.read_score(score)
