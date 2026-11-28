"""Offline test for the error handling of dump_tools in tools/build_replay.py.

dump_tools() shells out to the Hermes venv Python to pull the tool schemas. If
that Python is missing it used to raise FileNotFoundError and, after 120 s,
subprocess.TimeoutExpired -- both escaping as a raw traceback instead of the
intended clear message. It now fails cleanly through SystemExit, suggesting the
--tools-json fallback. Run from the repo root:
    python3 -m pytest -q tests/test_build_replay_dump_tools.py
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import build_replay  # noqa: E402


class DumpToolsErrorTest(unittest.TestCase):
    def test_missing_venv_exits_cleanly(self):
        # A directory that holds no .venv -> FileNotFoundError -> SystemExit,
        # not a traceback. A nonexistent directory is enough: the chdir/cwd
        # also raises FileNotFoundError before the missing Python is found.
        with self.assertRaises(SystemExit) as ctx:
            build_replay.dump_tools("/nonexistent-hermes-dir-237")
        self.assertIn("pass --tools-json instead", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
