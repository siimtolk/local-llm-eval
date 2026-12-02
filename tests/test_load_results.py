"""Offline test for the corrupt-results-file guard in bench/bench.py (stdlib only, no network).

A half-written <label>.json used to raise JSONDecodeError and crash a bench run. load_results now
moves the corrupt file aside to <label>.json.corrupt, prints one warning line, and returns {} so the
run starts fresh instead of dying with a traceback. Written in unittest style so it runs under both
`python3 -m unittest tests.test_load_results -q` and `python3 -m pytest tests/test_load_results.py -q`.
Run from the repo root:
    python3 -m unittest tests.test_load_results -q
"""
import atexit
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "bench"))
sys.path.insert(1, str(ROOT / "pipeline"))

import bench  # noqa: E402


class LoadResultsTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="lle-test-loadresults-"))
        self.addCleanup(shutil.rmtree, str(self.dir), ignore_errors=True)

    def test_corrupt_file_is_moved_aside_and_returns_empty(self):
        torn = '{"label": "mymodel", "speed": '  # a crash mid-write: not valid JSON
        results = self.dir / "mymodel.json"
        results.write_text(torn)

        res = bench.load_results(results)

        self.assertEqual(res, {})                      # the run starts fresh
        self.assertFalse(results.exists())             # the corrupt file was moved, not left behind
        corrupt = self.dir / "mymodel.json.corrupt"
        self.assertTrue(corrupt.exists())
        self.assertEqual(corrupt.read_text(), torn)    # nothing was lost

    def test_no_file_returns_empty(self):
        self.assertEqual(bench.load_results(self.dir / "absent.json"), {})

    def test_valid_file_is_returned_unchanged(self):
        data = {"label": "good", "speed": {"prose": [1, 2]}}
        results = self.dir / "good.json"
        results.write_text(json.dumps(data))

        self.assertEqual(bench.load_results(results), data)
        self.assertTrue(results.exists())              # a valid file is not touched


if __name__ == "__main__":
    unittest.main()
