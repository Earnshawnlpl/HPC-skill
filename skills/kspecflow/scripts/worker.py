"""Execute a prepared adapter batch and checkpoint each physical callback."""

from __future__ import annotations

import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import traceback

from ksopt.common import atomic_json, canonical_digest, file_digest, read_json, run_lock, utc_now


def verify_sources(value):
    if isinstance(value, dict):
        if "path" in value and "sha256" in value:
            path = Path(value["path"])
            if not path.is_file() or file_digest(path) != value["sha256"]:
                raise ValueError(f"Source or dependency changed: {path}")
        for child in value.values():
            verify_sources(child)
    elif isinstance(value, list):
        for child in value:
            verify_sources(child)


def adapter_command(task, request, request_path, output_path):
    adapter = task["adapter"]
    configured = adapter["command"] if isinstance(adapter, dict) else adapter
    if not isinstance(configured, list) or not configured or any(not isinstance(x, str) for x in configured):
        raise ValueError("An adapter command must be a nonempty string argument list")
    skill_root = str(Path(__file__).resolve().parent.parent)
    context = {"python": sys.executable, "skill_root": skill_root,
               "run_root": request["run_root"], "request_id": request["request_id"]}
    command = [argument.format_map(context) for argument in configured]
    return [*command, "--request", str(request_path), "--output", str(output_path)]


def execute_one(task, request, directory):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    digest = canonical_digest(request)
    result_path = directory / "result.json"
    intent_path = directory / "intent.json"
    with run_lock(directory / "owner.lock"):
        if result_path.exists():
            existing = read_json(result_path)
            if existing.get("request_sha256") != digest:
                raise ValueError("Completed physical request has different immutable content")
            return existing
        if intent_path.exists():
            return {"status": "needs_reconciliation", "request_id": request["request_id"],
                    "request_sha256": digest, "reason": "An earlier callback has intent without terminal evidence"}
        verify_sources(task)
        verify_sources(request)
        check_command = task.get("platform", {}).get("device_check_command")
        if check_command:
            checked = subprocess.run(check_command, capture_output=True, text=True, check=True)
            preflight = json.loads(checked.stdout)
            if preflight.get("ready") is not True:
                raise RuntimeError("The selected physical device is occupied or its execution lease is unavailable")
        request_path = directory / "request.json"
        output_path = directory / "adapter-result.json"
        atomic_json(request_path, request)
        command = adapter_command(task, request, request_path, output_path)
        environment = {**os.environ, **{str(k): str(v) for k, v in task.get("platform", {}).get("environment", {}).items()}}
        environment["PYTHONDONTWRITEBYTECODE"] = "1"
        platform = task.get("platform", {})
        for name in platform.get("required_environment", []):
            if not environment.get(name):
                raise ValueError(f"This platform requires an execution lease environment value: {name}")
        cache = Path(request["run_root"]) / "cache"
        temporary = Path(request["run_root"]) / "tmp"
        cache.mkdir(parents=True, exist_ok=True)
        temporary.mkdir(parents=True, exist_ok=True)
        environment.update({"TMPDIR": str(temporary), "TEMP": str(temporary), "TMP": str(temporary),
                            "XDG_CACHE_HOME": str(cache), "TRITON_CACHE_DIR": str(cache / "triton")})
        prefix = platform.get("launch_prefix", [])
        if not isinstance(prefix, list):
            raise ValueError("The launch prefix must be an argument list")
        command = [*[str(x).format(request_id=request["request_id"]) for x in prefix], *command]
        start = time.monotonic()
        atomic_json(intent_path, {"request_id": request["request_id"], "request_sha256": digest,
                                  "started_at": utc_now(), "worker_pid": os.getpid(),
                                  "job_id": os.environ.get("SLURM_JOB_ID"), "command": command})
        with (directory / "stdout.log").open("wb") as stdout, (directory / "stderr.log").open("wb") as stderr:
            process = subprocess.run(command, cwd=request["run_root"], env=environment,
                                     stdout=stdout, stderr=stderr, check=False)
        elapsed = time.monotonic() - start
        if process.returncode != 0:
            result = {"status": "runtime_error", "correct": False, "returncode": process.returncode,
                      "reason": "Adapter exited with nonzero status; see bound stdout and stderr"}
        elif not output_path.is_file():
            result = {"status": "runtime_error", "correct": False,
                      "reason": "Adapter exited without its required result file"}
        else:
            result = read_json(output_path)
            if not isinstance(result, dict) or not isinstance(result.get("status"), str):
                raise ValueError("Adapter result lacks a status")
        verify_sources(task)
        verify_sources(request)
        result.update({"request_id": request["request_id"], "request_sha256": digest,
                       "physical_receipt": {"started_at": read_json(intent_path)["started_at"],
                                            "ended_at": utc_now(), "elapsed_s": elapsed,
                                            "job_id": os.environ.get("SLURM_JOB_ID"),
                                            "host": os.uname().nodename if hasattr(os, "uname") else os.environ.get("COMPUTERNAME"),
                                            "returncode": process.returncode}})
        atomic_json(result_path, result)
        return result


def run_batch(path):
    batch = read_json(path)
    directory = Path(path).resolve().parent
    if canonical_digest(batch["requests"]) != batch["requests_sha256"]:
        raise ValueError("Batch requests changed after preparation")
    with ExitStack() as locks:
        locks.enter_context(run_lock(directory / "batch.lock"))
        device_lock = batch["task"].get("platform", {}).get("device_lock_path")
        if device_lock:
            locks.enter_context(run_lock(device_lock))
        atomic_json(directory / "started.json", {"started_at": utc_now(), "pid": os.getpid(),
                                                 "job_id": os.environ.get("SLURM_JOB_ID")})
        rows = []
        for request in batch["requests"]:
            result = execute_one(batch["task"], request, directory / "trials" / request["request_id"])
            rows.append(result)
            atomic_json(directory / "progress.json", {"completed": len(rows), "registered": len(batch["requests"]),
                                                       "latest_request": request["request_id"], "observed_at": utc_now()})
            if result["status"] == "needs_reconciliation":
                return 75
        atomic_json(directory / "batch-result.json", {"status": "complete", "requests_sha256": batch["requests_sha256"],
                                                      "results": rows, "ended_at": utc_now()})
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch", required=True)
    args = parser.parse_args()
    try:
        return run_batch(args.batch)
    except Exception as error:
        atomic_json(Path(args.batch).parent / "worker-error.json",
                    {"error": type(error).__name__, "message": str(error), "traceback": traceback.format_exc(),
                     "observed_at": utc_now()})
        return 1


if __name__ == "__main__":
    sys.exit(main())
