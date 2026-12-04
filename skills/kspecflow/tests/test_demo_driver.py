"""A completed demo advances to its next operator exactly once."""

import contextlib
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "examples"))
import run_demo


class DemoDriverTests(unittest.TestCase):
    def test_completion_advances_instead_of_reentering_completed_operator(self):
        class Completed:
            def __init__(self):
                self.calls = 0

            def run(self, **kwargs):
                self.calls += 1
                if self.calls > 1:
                    raise AssertionError("A completed operator was entered again")
                return {"status": "complete"}

            def report(self):
                return {"workflow_complete": True, "correct_targets": 3, "registered_targets": 3,
                        "performance_goal_targets": 1, "submission_sha256": "fixture",
                        "overall_wall_s": 1., "environment": {"backend": "fixture"}}

        controllers = [Completed(), Completed()]
        with tempfile.TemporaryDirectory() as temporary, \
                patch.object(run_demo.Controller, "initialize", side_effect=controllers), \
                contextlib.redirect_stdout(io.StringIO()):
            result = run_demo.demonstrate(temporary, "cpu", {}, ["grouped_gemm", "segmented_reduction"])
            self.assertEqual(result, 0)
            self.assertEqual([c.calls for c in controllers], [1, 1])
            self.assertEqual(len(run_demo.read_json(Path(temporary)/"demo-summary.json")["reports"]), 2)


if __name__ == "__main__":
    unittest.main()
