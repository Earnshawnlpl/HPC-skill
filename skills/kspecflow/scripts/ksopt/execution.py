"""Local, SSH and Slurm execution of immutable, checkpointed adapter batches."""

from __future__ import annotations

import io
from datetime import datetime
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import time

from .common import atomic_json, canonical_digest, file_digest, read_json, run_lock, utc_now


SKILL_ROOT = Path(__file__).resolve().parents[2]
LIVE_STATES = {"PENDING", "CONFIGURING", "RUNNING", "COMPLETING", "SUSPENDED", "REQUEUED", "RESIZING"}


def parse_slurm_accounting(text, job_id):
    for line in text.splitlines():
        fields = line.split("|")
        if len(fields) < 5 or fields[0] != str(job_id):
            continue
        try:
            submitted, started = datetime.fromisoformat(fields[1]), datetime.fromisoformat(fields[2])
            return {"job_id": str(job_id), "submitted_at_scheduler_local": fields[1],
                    "started_at_scheduler_local": fields[2], "ended_at_scheduler_local": fields[3],
                    "queue_wait_s": max(0, (started-submitted).total_seconds()), "elapsed_s": int(fields[4])}
        except ValueError:
            return {"job_id": str(job_id), "status": "accounting_time_not_available"}
    return {"job_id": str(job_id), "status": "accounting_row_not_available"}


def _scheduler_costs(directory):
    state_path = directory / "submission.json"
    if not state_path.exists() or not shutil.which("sacct"):
        return None
    job_id = read_json(state_path).get("job_id")
    if not job_id:
        return None
    result = subprocess.run(["sacct", "-n", "-P", "-j", str(job_id),
                             "--format", "JobIDRaw,Submit,Start,End,ElapsedRaw"], capture_output=True, text=True)
    if result.returncode:
        return {"job_id": job_id, "status": "accounting_query_failed"}
    costs = parse_slurm_accounting(result.stdout, job_id)
    atomic_json(directory / "scheduler-costs.json", costs)
    return costs


def _run(command, *, cwd=None, input_data=None, timeout=None):
    completed = subprocess.run(command, cwd=cwd, input=input_data, capture_output=True, timeout=timeout)
    if completed.returncode:
        error = completed.stderr.decode("utf-8", errors="replace")[-4000:]
        raise RuntimeError(f"Command exited {completed.returncode}: {command[0]}: {error}")
    return completed.stdout


def _batch_directory(run_dir, requests):
    if not requests or any(not re.fullmatch(r"[A-Za-z0-9_.-]+", r.get("request_id", "")) for r in requests):
        raise ValueError("Each physical request needs a safe nonempty immutable request_id")
    if len({r["request_id"] for r in requests}) != len(requests):
        raise ValueError("A prepared batch contains duplicate request IDs")
    return Path(run_dir).resolve() / "execution" / canonical_digest(requests)


def _prepare(task, directory, requests):
    directory.mkdir(parents=True, exist_ok=True)
    prepared = {"schema": "ksopt-physical-batch-v1", "task": task,
                "requests": requests, "requests_sha256": canonical_digest(requests)}
    path = directory / "batch.json"
    if path.exists():
        if read_json(path) != prepared:
            raise ValueError("A physical batch identity already has different content")
    else:
        atomic_json(path, prepared)
    return path


def _read_results(directory, requests):
    results = []
    for request in requests:
        path = directory / "trials" / request["request_id"] / "result.json"
        if not path.exists():
            results.append(None)
            continue
        result = read_json(path)
        if result.get("request_sha256") != canonical_digest(request):
            raise ValueError("Physical trial receipt does not bind its exact request")
        results.append(result)
    return results


def _local(task, directory, requests):
    batch = _prepare(task, directory, requests)
    completed = _read_results(directory, requests)
    if all(x is not None for x in completed):
        return completed
    worker = SKILL_ROOT / "scripts" / "worker.py"
    environment = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    with (directory / "worker.stdout.log").open("ab") as stdout, (directory / "worker.stderr.log").open("ab") as stderr:
        subprocess.run([sys.executable, "-B", str(worker), "--batch", str(batch)],
                       env=environment, stdout=stdout, stderr=stderr, check=False)
    results = _read_results(directory, requests)
    for index, result in enumerate(results):
        if result is None:
            results[index] = {"status": "needs_reconciliation", "request_id": requests[index]["request_id"],
                              "reason": "Worker did not produce a matching terminal receipt",
                              "diagnostics": str(directory / "worker-error.json")}
    return results


def render_slurm_script(task, batch_path):
    platform = task["platform"]
    spec = platform.get("slurm", {})
    nonce = Path(batch_path).parent.name[:24]
    directives = {"job-name": "ksopt-" + nonce, "comment": "ksopt-" + nonce,
                  "output": str(Path(batch_path).parent / "slurm-%j.out"),
                  "error": str(Path(batch_path).parent / "slurm-%j.err"),
                  "nodes": 1, "ntasks": 1, "cpus-per-task": spec.get("cpus", 4),
                  "time": spec.get("time", "00:15:00")}
    for name in ("partition", "account", "qos", "gres", "mem", "constraint"):
        if spec.get(name) is not None:
            directives[name] = spec[name]
    lines = ["#!/bin/bash"]
    for name, value in directives.items():
        value = str(value)
        if any(c in value for c in ("\n", "\r", "\0")):
            raise ValueError("Invalid line break in a Slurm directive")
        lines.append(f"#SBATCH --{name}={shlex.quote(value)}")
    lines.extend(["set -euo pipefail", "export PYTHONDONTWRITEBYTECODE=1"])
    for module in spec.get("modules", []):
        lines.append("module load " + shlex.quote(module))
    for key, value in platform.get("environment", {}).items():
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            raise ValueError("Invalid environment name")
        lines.append(f"export {key}={shlex.quote(str(value))}")
    worker = str(SKILL_ROOT / "scripts" / "worker.py")
    python = platform.get("python", sys.executable)
    lines.append("cd " + shlex.quote(str(Path(batch_path).parent)))
    lines.append("exec " + shlex.join([python, "-B", worker, "--batch", str(batch_path)]))
    return "\n".join(lines) + "\n"


def _slurm_query(nonce, job_id=None):
    selector = ["-j", str(job_id)] if job_id is not None else ["--name", nonce]
    queue = subprocess.run(["squeue", "-h", *selector, "-o", "%i|%T"], capture_output=True, text=True)
    if queue.returncode:
        raise RuntimeError("Unable to query Slurm queue: " + queue.stderr[-1000:])
    rows = [line.split("|")[:2] for line in queue.stdout.strip().splitlines() if "|" in line]
    if job_id is not None:
        rows = [row for row in rows if row[0] == str(job_id)]
    if rows:
        if len(rows) != 1:
            raise ValueError("Multiple Slurm jobs match one submission identity")
        return rows[0]
    command = ["sacct", "-n", "-P", "--user", os.environ.get("USER", ""),
               "--format", "JobIDRaw,JobName%80,State,ExitCode"]
    if job_id is not None:
        command.extend(["-j", str(job_id)])
    else:
        command.extend(["--name", nonce])
    accounting = subprocess.run(command, capture_output=True, text=True)
    if accounting.returncode:
        raise RuntimeError("Unable to query Slurm accounting: " + accounting.stderr[-1000:])
    found = []
    for line in accounting.stdout.splitlines():
        fields = line.split("|")
        if len(fields) >= 4 and fields[1] == nonce and "." not in fields[0]:
            found.append([fields[0], fields[2].split()[0].rstrip("+")])
    if len(found) > 1:
        raise ValueError("Multiple historical jobs match one submission identity")
    return found[0] if found else None


def _slurm(task, directory, requests):
    batch = _prepare(task, directory, requests)
    completed = _read_results(directory, requests)
    if all(x is not None for x in completed):
        return completed
    nonce = "ksopt-" + directory.name[:24]
    submission = directory / "submission.json"
    with run_lock(directory / "submit.lock"):
        if submission.exists():
            state = read_json(submission)
            current = _slurm_query(nonce, state.get("job_id"))
            if current is None:
                return [{"status": "needs_reconciliation", "request_id": r["request_id"],
                         "reason": "Slurm submission intent has no unambiguous queue or accounting match"}
                        if done is None else done for r, done in zip(requests, completed)]
        else:
            script = directory / "job.sbatch"
            script.write_text(render_slurm_script(task, batch), encoding="utf-8", newline="\n")
            state = {"schema": "ksopt-slurm-submission-v1", "nonce": nonce, "started_at": utc_now(),
                     "batch_sha256": file_digest(batch), "script_sha256": file_digest(script),
                     "status": "submission_unknown"}
            atomic_json(submission, state)
            try:
                response = _run(["sbatch", "--parsable", str(script)], timeout=30).decode().strip()
                job_id = response.split(";", 1)[0]
                if not job_id.isdigit():
                    raise ValueError("Slurm returned an invalid job ID")
                state.update(job_id=job_id, status="submitted")
                atomic_json(submission, state)
                current = [job_id, "PENDING"]
            except Exception as error:
                state["submission_error"] = str(error)
                atomic_json(submission, state)
                current = _slurm_query(nonce)
                if current is None:
                    return [{"status": "needs_reconciliation", "request_id": r["request_id"],
                             "reason": "Submission acknowledgement was lost; no automatic duplicate submit"}
                            for r in requests]
                state.update(job_id=current[0], status="reconciled")
                atomic_json(submission, state)
    poll = float(task["platform"].get("poll_seconds", 30))
    started = time.monotonic()
    unknown_started = None
    while current is None or current[1] in LIVE_STATES:
        cached = _read_results(directory, requests)
        if all(item is not None for item in cached):
            return cached
        observed_state = current[1] if current else "ACCOUNTING_NOT_VISIBLE"
        if current is None:
            unknown_started = unknown_started or time.monotonic()
            if time.monotonic() - unknown_started > float(task["platform"].get("accounting_grace_seconds", 60)):
                break
        else:
            unknown_started = None
        atomic_json(directory / "queue-status.json", {"job_id": state["job_id"], "state": observed_state,
                                                      "observed_at": utc_now(), "poll_elapsed_s": time.monotonic()-started})
        if task["platform"].get("wait", True) is False:
            return [{"status": "pending", "request_id": r["request_id"], "job_id": state["job_id"]} for r in requests]
        time.sleep(min(max(poll, 0.1), 60))
        current = _slurm_query(nonce, state["job_id"])
    results = _read_results(directory, requests)
    grace = float(task["platform"].get("receipt_grace_seconds", 30))
    finish_deadline = time.monotonic() + grace
    while current and current[1] == "COMPLETED" and any(item is None for item in results) and time.monotonic() < finish_deadline:
        time.sleep(min(1, max(0, finish_deadline-time.monotonic())))
        results = _read_results(directory, requests)
    for index, result in enumerate(results):
        if result is None:
            request = requests[index]
            intent = directory / "trials" / request["request_id"] / "intent.json"
            results[index] = {"status": "needs_reconciliation", "request_id": request["request_id"],
                              "job_id": state.get("job_id"), "job_state": current[1] if current else "UNKNOWN",
                              "callback_intent_present": intent.exists(),
                              "reason": "Terminal job lacks a matching trial receipt; completed trials remain reusable"}
    return results


def _ssh_command(host, arguments, options=()):
    if not isinstance(options, (list, tuple)) or any(not isinstance(x, str) for x in options):
        raise ValueError("SSH options must be an explicit argument list")
    return ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", *options, host, shlex.join(arguments)]


def _ssh(task, directory, requests):
    """Stage an isolated source bundle, run on the target and collect artifacts."""
    platform = task["platform"]
    host = platform["host"]
    ssh_options = platform.get("ssh_options", [])
    remote_command = lambda arguments: _ssh_command(host, arguments, ssh_options)
    remote_root = platform.get("work_root")
    if not isinstance(remote_root, str) or not remote_root.startswith("/"):
        raise ValueError("SSH execution requires an absolute target work_root")
    remote = remote_root.rstrip("/") + "/transport/" + directory.name
    local_root = str(directory.parents[1])
    mappings = {str(SKILL_ROOT): remote + "/skill", local_root: remote + "/run"}
    files = {}

    def translate(value):
        if isinstance(value, dict):
            output = {key: translate(child) for key, child in value.items()}
            if "path" in value and "sha256" in value:
                source = Path(value["path"])
                if not source.is_file() or file_digest(source) != value["sha256"]:
                    raise ValueError("SSH source reference has missing or changed bytes")
                mapped = translate(str(source))
                if mapped == str(source):
                    mapped = remote + "/inputs/" + value["sha256"] + "/" + source.name
                    output["path"] = mapped
                files[mapped.removeprefix(remote + "/")] = source
            return output
        if isinstance(value, list):
            return [translate(x) for x in value]
        if isinstance(value, str):
            for original, destination in mappings.items():
                if value == original or value.startswith(original + os.sep) or value.startswith(original + "/"):
                    return destination + value[len(original):].replace("\\", "/")
        return value

    remote_task = translate(task)
    remote_task["platform"] = {**remote_task["platform"], "execution": platform.get("remote_execution", "local")}
    remote_task["platform"].pop("host", None)
    command = remote_task["adapter"]
    if isinstance(command, dict):
        command = command["command"]
    original = task["adapter"]
    original = original["command"] if isinstance(original, dict) else original
    if re.fullmatch(r"python(?:[0-9.]+)?(?:\.exe)?", Path(original[0].replace("\\", "/")).name, re.IGNORECASE):
        command[0] = platform.get("python", "python3")
    remote_requests = translate(requests)
    for request in remote_requests:
        request["run_root"] = remote + "/run"
        request["platform"] = remote_task["platform"]
    bundle = {"schema": "ksopt-physical-batch-v1", "task": remote_task,
              "requests": remote_requests, "requests_sha256": canonical_digest(remote_requests)}
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for base in (SKILL_ROOT / "scripts", SKILL_ROOT / "examples"):
            for source in sorted(base.rglob("*")):
                if source.is_file() and "__pycache__" not in source.parts:
                    archive.add(source, arcname="skill/" + source.relative_to(SKILL_ROOT).as_posix(), recursive=False)
        for name, source in files.items():
            archive.add(source, arcname=name, recursive=False)
        payload = json.dumps(bundle, ensure_ascii=False, allow_nan=False).encode()
        info = tarfile.TarInfo("batch.json")
        info.size = len(payload)
        archive.addfile(info, io.BytesIO(payload))
    _run(remote_command(["mkdir", "-p", remote + "/run"]))
    # Initial bundle installation is idempotent. Physical receipts are separate.
    _run(remote_command(["tar", "-xzf", "-", "-C", remote]), input_data=buffer.getvalue())
    python = platform.get("python", "python3")
    worker = remote + "/skill/scripts/remote_batch.py"
    _run(remote_command([python, "-B", worker, "--batch", remote + "/batch.json"]))
    returned = _run(remote_command(["tar", "-czf", "-", "-C", remote, "results", "run"]))
    collected = directory / "collected"
    collected.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(returned), mode="r:gz") as archive:
        for member in archive.getmembers():
            destination = (collected / member.name).resolve()
            if not destination.is_relative_to(collected.resolve()) or member.issym() or member.islnk():
                raise ValueError("Unsafe path or link in collected remote artifacts")
        if sys.version_info >= (3, 12):
            archive.extractall(collected, filter="data")
        else:
            archive.extractall(collected)
    envelope = read_json(collected / "results" / "transport-result.json")
    reverse = {remote + "/run": str(collected / "run"), remote + "/skill": str(SKILL_ROOT)}

    def collect_paths(value):
        if isinstance(value, dict):
            return {k: collect_paths(v) for k, v in value.items()}
        if isinstance(value, list):
            return [collect_paths(v) for v in value]
        if isinstance(value, str):
            for original, replacement in reverse.items():
                if value == original or value.startswith(original + "/"):
                    return replacement + value[len(original):].replace("/", os.sep)
        return value

    results = []
    for original, physical, result in zip(requests, remote_requests, envelope["results"]):
        physical_digest = result.get("request_sha256")
        if result["status"] not in ("pending", "needs_reconciliation") and physical_digest != canonical_digest(physical):
            raise ValueError("Collected remote result has a foreign request binding")
        result = collect_paths(result)
        result["transport"] = {"host": host, "remote_directory": remote, "remote_request_sha256": physical_digest}
        result["request_sha256"] = canonical_digest(original)
        results.append(result)
    atomic_json(directory / "transport-result.json", {"results": results, "collected_at": utc_now()})
    return results


def _execute_batch(task, directory, requests):
    backend = task.get("platform", {}).get("execution", "local")
    started = time.monotonic()
    if backend == "local":
        results = _local(task, directory, requests)
    elif backend == "slurm":
        results = _slurm(task, directory, requests)
    elif backend == "ssh":
        results = _ssh(task, directory, requests)
    else:
        raise ValueError(f"Unsupported execution transport: {backend}")
    scheduler_costs = _scheduler_costs(directory) if backend == "slurm" else None
    for request, result in zip(requests, results):
        if result.get("status") in ("pending", "needs_reconciliation"):
            result.setdefault("request_sha256", canonical_digest(request))
        result.setdefault("backend_receipt", {"backend": backend, "batch_directory": str(directory),
                                               "request_sha256": canonical_digest(request)})
        if scheduler_costs is not None:
            result["backend_receipt"]["scheduler_costs"] = scheduler_costs
    atomic_json(directory / "last-collection.json", {"observed_at": utc_now(), "collection_elapsed_s": time.monotonic()-started,
                                                    "statuses": [x["status"] for x in results]})
    return results


def execute_requests(task, run_dir, requests):
    root = Path(run_dir).resolve() / "execution"
    root.mkdir(parents=True, exist_ok=True)
    index_path = root / "request-index.json"
    _batch_directory(run_dir, requests)
    with run_lock(root / "index.lock"):
        index = read_json(index_path) if index_path.exists() else {}
        new = [request for request in requests if request["request_id"] not in index]
        for request in requests:
            if request["request_id"] in index and index[request["request_id"]]["digest"] != canonical_digest(request):
                raise ValueError("A physical request ID already binds different request content")
        if new:
            directory = _batch_directory(run_dir, new)
            _prepare(task, directory, new)
            for request in new:
                index[request["request_id"]] = {"batch": directory.name, "digest": canonical_digest(request)}
            atomic_json(index_path, index)
        groups = {}
        for request in requests:
            batch_id = index[request["request_id"]]["batch"]
            groups.setdefault(batch_id, set()).add(request["request_id"])
    found = {}
    for batch_id, wanted in groups.items():
        directory = root / batch_id
        frozen = read_json(directory / "batch.json")
        for request, result in zip(frozen["requests"], _execute_batch(frozen["task"], directory, frozen["requests"])):
            if request["request_id"] in wanted:
                found[request["request_id"]] = result
    return [found[request["request_id"]] for request in requests]


def execute_request(task, run_dir, request):
    return execute_requests(task, run_dir, [request])[0]
