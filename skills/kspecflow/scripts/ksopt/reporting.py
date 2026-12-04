"""Summarize actual costs without adding overlapping clocks or cache tokens."""

from collections import defaultdict
from pathlib import Path

from .common import file_digest, read_json


def execution_costs(run_root, state):
    stages = defaultdict(lambda: {"completed_requests": 0, "callback_wall_sum_s": 0., "unreported_callback_requests": 0})
    actual_timed_s = 0.
    timed_records = 0
    scheduler_jobs = {}
    for operation in state["operations"].values():
        if operation["status"] != "done":
            continue
        result = operation["result"]
        scheduler = result.get("backend_receipt", {}).get("scheduler_costs")
        if scheduler is not None:
            scheduler_jobs[scheduler["job_id"]] = scheduler
        item = stages[operation["request"]["stage"]]
        item["completed_requests"] += 1
        callback = result.get("physical_receipt", {}).get("elapsed_s")
        if callback is None:
            item["unreported_callback_requests"] += 1
        else:
            item["callback_wall_sum_s"] += callback
        candidate = result.get("samples_us")
        reference = result.get("reference_samples_us")
        if candidate is not None and reference is not None:
            timed_records += 1
            actual_timed_s += (sum(candidate) + sum(reference)) / 1e6
            if result.get("pair_order") and any("baseline" in order for order in result["pair_order"]):
                actual_timed_s += sum(result.get("baseline_samples_us", [])) / 1e6
    builds = []
    for path in sorted((Path(run_root) / "adapter-cache").glob("*/build.json")):
        record = read_json(path)
        builds.append({"path": str(path), "sha256": file_digest(path),
                       "elapsed_s": record["elapsed_s"], "returncode": record["returncode"]})
    return {"by_stage": dict(stages), "recorded_compile_wall_s": sum(x["elapsed_s"] for x in builds),
            "compile_receipts": builds, "compile_coverage": "adapter_build_receipts" if builds else "not_reported",
            "recorded_paired_timing_s": actual_timed_s, "paired_timing_records": timed_records,
            "queue_wait_s": sum(job["queue_wait_s"] for job in scheduler_jobs.values())
                if scheduler_jobs and all("queue_wait_s" in job for job in scheduler_jobs.values()) else None,
            "scheduler_jobs": list(scheduler_jobs.values()), "staging_s": None, "warmup_s": None,
            "scope": "Compile and paired timings are components of callback time. Total wall time is reported independently."}
