"""Model usage accounting never doubles cache tokens or invents host usage."""

from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from ksopt.usage import record_usage, usage_summary


class UsageTests(unittest.TestCase):
    def test_unknown_usage_and_idempotent_known_request(self):
        with tempfile.TemporaryDirectory() as temporary:
            row = {"request_id": "request-1", "model": "host-model", "role": "optimizer", "status": "complete",
                   "input_tokens": 100, "output_tokens": 20, "cached_input_tokens": 80,
                   "elapsed_s": 3.5, "prompt": "Optimize this branch", "response": "Patch delivered"}
            record_usage(temporary, row)
            record_usage(temporary, row)
            record_usage(temporary, {"request_id": "request-2", "model": "host-model", "role": "researcher",
                                     "status": "failed", "elapsed_s": 1})
            summary = usage_summary(temporary)
            self.assertEqual(summary["all"]["recorded_requests"], 2)
            self.assertEqual(summary["all"]["total_tokens"], {"known": 120, "not_reported_requests": 1})
            self.assertEqual(summary["all"]["cached_input_tokens"]["known"], 80)
            with self.assertRaises(ValueError):
                record_usage(temporary, {**row, "output_tokens": 21})
            with self.assertRaises(ValueError):
                record_usage(temporary, {**row, "request_id": "bad-cache", "cached_input_tokens": 101})


if __name__ == "__main__":
    unittest.main()
