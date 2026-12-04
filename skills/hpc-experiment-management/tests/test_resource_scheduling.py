"""Relocation contracts; all device queries, network calls and children are mocked."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import gpu_reservation as reservation


GPU_UUID = "GPU-11111111-1111-1111-1111-111111111111"


class ResourceSchedulingContractTests(unittest.TestCase):
    def setUp(self):
        # Fail loudly if a smoke test accidentally reaches real hardware or HTTP.
        for owner, name in ((reservation.subprocess, "check_output"),
                            (reservation.gpu_pulse, "request")):
            blocker = patch.object(owner, name, side_effect=AssertionError("real GPU/network forbidden"))
            blocker.start()
            self.addCleanup(blocker.stop)

    @staticmethod
    def args(root: Path, command: str = "acquire", trailing=()):
        return reservation.parser().parse_args([
            command, "--root", str(root), "--gpu-uuid", GPU_UUID,
            "--owner-name", "CPU contract fixture", "--task-id", "relocation-smoke",
            "--purpose", "tuning", "--estimate-seconds", "60", *trailing,
        ])

    @staticmethod
    def ready(gpu_uuid):
        return {"gpu_uuid": gpu_uuid, "ready": True, "gpu_utilization_percent": 0,
                "memory_used_mib": 0, "compute_process_ids": [], "other_compute_processes": 0}

    def test_relocated_import_and_cli_preserve_child_arguments(self):
        self.assertEqual(Path(reservation.__file__).resolve(), SCRIPTS / "gpu_reservation.py")
        self.assertEqual(Path(reservation.gpu_pulse.__file__).resolve(), SCRIPTS / "gpu_pulse.py")
        self.assertEqual(reservation.DEFAULT_ROOT, "/data03/liupl/code-opt/gpu-reservations")
        child = ["python3", "-c", "print('literal --value')", "--value", "space preserved"]
        args = self.args(Path("/explicit/runtime/root"), "run", ["--", *child])
        self.assertEqual(args.command, ["--", *child])
        self.assertEqual(args.max_estimate_seconds, 3600)
        check = reservation.parser().parse_args([
            "check", "--root", "/explicit/runtime/root", "--gpu-uuid", GPU_UUID,
            "--reservation-id", "a" * 32, "--minimum-remaining-seconds", "12",
        ])
        self.assertEqual(check.minimum_remaining_seconds, 12)

    @unittest.skipUnless(os.name == "posix", "the reservation service deliberately requires Linux")
    def test_explicit_runtime_root_acquire_check_and_release_remain_compatible(self):
        with tempfile.TemporaryDirectory(prefix="hpc-resource-contract-") as temporary:
            root = Path(temporary) / "preserved-runtime-root"
            args = self.args(root)
            with patch.object(reservation, "probe_device", side_effect=self.ready):
                lease = reservation.acquire(args)
            directory = reservation.gpu_directory(root, GPU_UUID)
            active_path = directory / "active" / (lease["reservation_id"] + ".json")
            record = json.loads(active_path.read_text(encoding="utf8"))
            self.assertEqual(record["schema"], "skopa-gpu-reservation-v1")
            self.assertEqual(record["created_by"], "gpu_reservation.py")
            self.assertEqual(record["token_sha256"], hashlib.sha256(lease["token"].encode()).hexdigest())
            self.assertNotIn("token", record)
            verified = reservation.verify_active_reservation(
                root, GPU_UUID, lease["reservation_id"], minimum_remaining_seconds=1)
            self.assertFalse(verified["pulse_verified"])
            self.assertEqual(verified["gpu_uuid"], GPU_UUID)
            public = reservation.status(argparse.Namespace(
                root=str(root), gpu_uuid=GPU_UUID, stale_after_seconds=120))
            self.assertNotIn("token_sha256", public["active"][0])
            release_args = argparse.Namespace(root=str(root), gpu_uuid=GPU_UUID,
                                              reservation_id=lease["reservation_id"], token="wrong")
            with self.assertRaisesRegex(ValueError, "token"):
                reservation.release(release_args)
            self.assertTrue(active_path.is_file())
            release_args.token = lease["token"]
            released = reservation.release(release_args, 0)
            self.assertEqual(released["state"], "released")
            self.assertFalse(active_path.exists())
            history = json.loads((directory / "history" / active_path.name).read_text(encoding="utf8"))
            self.assertEqual(history["schema"], record["schema"])
            self.assertEqual(history["token_sha256"], record["token_sha256"])
            self.assertEqual(history["exit_code"], 0)
            with self.assertRaises(reservation.ReservationUnavailable):
                reservation.verify_active_reservation(root, GPU_UUID, lease["reservation_id"])

    @unittest.skipUnless(os.name == "posix", "the reservation service deliberately requires Linux")
    def test_run_exports_legacy_environment_and_releases_after_nonzero_child(self):
        with tempfile.TemporaryDirectory(prefix="hpc-resource-contract-") as temporary:
            root = Path(temporary) / "preserved-runtime-root"
            child_argv = ["fixture-worker", "--input", "a path with spaces"]
            args = self.args(root, "run", ["--", *child_argv])
            child = Mock()
            child.wait.return_value = 7
            child.poll.return_value = 7
            with patch.object(reservation, "probe_device", side_effect=self.ready), \
                    patch.object(reservation.subprocess, "Popen", return_value=child) as launch:
                self.assertEqual(reservation.run(args), 7)
            self.assertEqual(launch.call_args.args[0], child_argv)
            environment = launch.call_args.kwargs["env"]
            self.assertEqual(environment["SKOPA_GPU_UUID"], GPU_UUID)
            self.assertEqual(environment["CUDA_VISIBLE_DEVICES"], GPU_UUID)
            self.assertEqual(environment["SKOPA_GPU_RESERVATION_ROOT"], str(root.resolve()))
            reservation_id = environment["SKOPA_GPU_RESERVATION_ID"]
            directory = reservation.gpu_directory(root, GPU_UUID)
            self.assertFalse((directory / "active" / (reservation_id + ".json")).exists())
            record = json.loads((directory / "history" / (reservation_id + ".json")).read_text(encoding="utf8"))
            self.assertEqual(record["state"], "released")
            self.assertEqual(record["exit_code"], 7)
            self.assertEqual(environment["SKOPA_GPU_RESERVATION_END_MS"],
                             str(int(record["expected_end_at"] * 1000)))
            child.wait.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
