"""Execution invariants, including lost Slurm acknowledgements and subset resume."""

import json
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from ksopt.common import atomic_json, canonical_digest
from ksopt.execution import execute_requests, parse_slurm_accounting, render_slurm_script


class ExecutionTests(unittest.TestCase):
    def test_scheduler_queue_clock_is_distinct_from_compute_clock(self):
        data = "123|2026-12-04T01:00:00|2026-12-04T01:00:12|2026-12-04T01:00:42|30|\n"
        values = parse_slurm_accounting(data, "123")
        self.assertEqual(values["queue_wait_s"], 12)
        self.assertEqual(values["elapsed_s"], 30)
        self.assertNotIn("queue_wait_s", parse_slurm_accounting("123|Unknown|Unknown|Unknown|0|", "123"))

    def test_real_subprocess_checkpoint_reused_on_subset_resume(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            adapter = root / "adapter.py"
            adapter.write_text(
                "import argparse,json\nfrom pathlib import Path\n"
                "p=argparse.ArgumentParser(); p.add_argument('--request'); p.add_argument('--output'); a=p.parse_args()\n"
                "r=json.loads(Path(a.request).read_text()); n=Path(r['run_root'])/'calls.txt'\n"
                "with n.open('a') as f: f.write(r['request_id']+'\\n')\n"
                "Path(a.output).write_text(json.dumps({'status':'ok','correct':True,'samples_us':[1.,2.]}))\n",
                encoding="utf-8")
            task = {"adapter": {"command": [sys.executable, str(adapter)]}, "platform": {"execution": "local"}}
            requests = [{"request_id": str(i), "run_root": str(root), "action": "probe"} for i in range(3)]
            first = execute_requests(task, root, requests)
            resumed = execute_requests(task, root, requests[1:])
            self.assertEqual([r["request_id"] for r in resumed], ["1", "2"])
            self.assertEqual((root / "calls.txt").read_text().splitlines(), ["0", "1", "2"])
            self.assertEqual(resumed[0]["physical_receipt"], first[1]["physical_receipt"])
            changed = {**requests[1], "action": "measure"}
            with self.assertRaises(ValueError):
                execute_requests(task, root, [changed])

    def test_lost_sbatch_ack_reconciles_without_second_submission(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            task = {"adapter": {"command": ["python3", "adapter.py"]},
                    "platform": {"execution": "slurm", "wait": False, "slurm": {"partition": "test", "gres": "dcu:1"}}}
            request = {"request_id": "immutable-A", "stage": "A", "run_root": str(root), "action": "measure"}
            with patch("ksopt.execution._run", side_effect=subprocess.TimeoutExpired("sbatch", 30)) as submit, \
                    patch("ksopt.execution._slurm_query", return_value=["123", "RUNNING"]):
                result = execute_requests(task, root, [request])[0]
                self.assertEqual(result["status"], "pending")
                self.assertEqual(submit.call_count, 1)
            with patch("ksopt.execution._run") as submit, \
                    patch("ksopt.execution._slurm_query", return_value=["123", "RUNNING"]):
                result = execute_requests(task, root, [request])[0]
                self.assertEqual(result["job_id"], "123")
                submit.assert_not_called()

    def test_ambiguous_A_callback_never_repeated(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            task = {"adapter": {"command": ["python3", "unused.py"]}, "platform": {"execution": "local"}}
            request = {"request_id": "A-one", "stage": "A", "run_root": str(root), "action": "measure"}
            directory = root / "execution" / canonical_digest([request])
            atomic_json(directory / "trials/A-one/intent.json", {"request_sha256": canonical_digest(request)})
            result = execute_requests(task, root, [request])[0]
            self.assertEqual(result["status"], "needs_reconciliation")
            self.assertFalse((directory / "trials/A-one/adapter-result.json").exists())

    def test_temporarily_invisible_slurm_job_collects_original_result(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            task = {"adapter": ["python3", "unused.py"],
                    "platform": {"execution": "slurm", "wait": True, "poll_seconds": .1}}
            request = {"request_id": "A-existing", "stage": "A", "run_root": str(root), "action": "measure"}
            directory = root / "execution" / canonical_digest([request])
            queries = []
            def query(nonce, job_id=None):
                queries.append(job_id)
                if len(queries) == 1:
                    return None
                atomic_json(directory / "trials/A-existing/result.json",
                            {"status": "ok", "correct": True, "request_sha256": canonical_digest(request)})
                return ["123", "RUNNING"]
            with patch("ksopt.execution._run", return_value=b"123\n") as submit, \
                    patch("ksopt.execution._slurm_query", side_effect=query), \
                    patch("ksopt.execution.time.sleep"):
                result = execute_requests(task, root, [request])[0]
            self.assertEqual(result["status"], "ok")
            self.assertEqual(submit.call_count, 1)
            self.assertEqual(queries, ["123", "123"])

    def test_slurm_script_uses_compute_allocation_and_safe_values(self):
        task = {"platform": {"python": "/opt/python/bin/python3", "environment": {"OMP_NUM_THREADS": "4"},
                "slurm": {"partition": "hx1hdnormal01", "account": "example", "gres": "dcu:1",
                          "modules": ["compiler/dtk/25.04.4"], "time": "00:10:00"}}}
        script = render_slurm_script(task, "/shared/run with spaces/batch.json")
        self.assertIn("#SBATCH --gres=dcu:1", script)
        self.assertIn("module load compiler/dtk/25.04.4", script)
        self.assertIn("--batch '/shared/run with spaces/batch.json'", script)
        task["platform"]["slurm"]["account"] = "bad\n#SBATCH --nodes=10"
        with self.assertRaises(ValueError):
            render_slurm_script(task, "/shared/batch.json")

    @unittest.skipUnless(all(shutil.which(tool) for tool in ("bash", "tar", "g++")), "Needs a Unix native build environment")
    def test_ssh_bundle_relocation_and_interpreter_mapping(self):
        """Run the actual tar/worker/collect pipeline over a local command transport."""
        examples = Path(__file__).resolve().parents[1] / "examples"
        sys.path.insert(0, str(examples))
        from prepare_demo import example_task
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            local = root / "controller"
            local.mkdir()
            task, _ = example_task("grouped_gemm", "cpu", python="C:/unavailable/python.exe")
            task["platform"].update(execution="ssh", host="fixture-host", work_root=str(root / "target"), python=sys.executable)
            request = {"schema": "ksopt-adapter-request-v1", "request_id": "probe-one", "action": "probe",
                       "stage": "setup", "run_root": str(local), "platform": task["platform"],
                       "task_id": task["task_id"], "operator_id": task["operator_id"], "contract": task["contract"]}
            def local_transport(host, arguments, options=()):
                self.assertEqual(host, "fixture-host")
                return ["bash", "-c", shlex.join(arguments)]
            with patch("ksopt.execution._ssh_command", side_effect=local_transport):
                first = execute_requests(task, local, [request])[0]
                second = execute_requests(task, local, [request])[0]
            self.assertEqual(first["status"], "ok")
            self.assertEqual(first["request_sha256"], canonical_digest(request))
            self.assertEqual(first["physical_receipt"], second["physical_receipt"])
            self.assertNotEqual(first["transport"]["remote_request_sha256"], canonical_digest(request))


if __name__ == "__main__":
    unittest.main()
