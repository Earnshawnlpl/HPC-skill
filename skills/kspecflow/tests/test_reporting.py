"""Recorded timing sums count a reused primary reference only once."""

from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from ksopt.common import atomic_json
from ksopt.reporting import execution_costs


class CostTests(unittest.TestCase):
    def test_components_and_unknowns_are_preserved(self):
        with tempfile.TemporaryDirectory() as temporary:
            atomic_json(Path(temporary)/"adapter-cache/compile-1/build.json", {"elapsed_s": .5, "returncode": 0})
            base = {"status": "done", "request": {"stage": "O_replay"}, "result": {
                "physical_receipt": {"elapsed_s": 2.}, "samples_us": [10., 20.],
                "reference_samples_us": [30., 40.], "baseline_samples_us": [30., 40.],
                "pair_order": [["candidate", "reference"], ["reference", "candidate"]]}}
            costs = execution_costs(temporary, {"operations": {"one": base}})
            self.assertAlmostEqual(costs["recorded_paired_timing_s"], .0001)
            self.assertEqual(costs["recorded_compile_wall_s"], .5)
            self.assertEqual(costs["by_stage"]["O_replay"]["callback_wall_sum_s"], 2.)
            self.assertIsNone(costs["queue_wait_s"])
            self.assertIsNone(costs["warmup_s"])


if __name__ == "__main__":
    unittest.main()
