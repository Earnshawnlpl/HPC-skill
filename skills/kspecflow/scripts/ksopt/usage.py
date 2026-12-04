"""Actual prompt, response, usage and request timing for any host model."""

from __future__ import annotations

from collections import defaultdict
import json
import math
from pathlib import Path
import shutil

from .common import atomic_json, canonical_digest, file_digest, read_json, run_lock


def record_usage(run_root, record):
    required = ("request_id", "role", "model", "status")
    if any(not isinstance(record.get(key), str) or not record[key] for key in required):
        raise ValueError("An agent usage record needs request_id, role, model and status")
    for key in ("input_tokens", "output_tokens", "cached_input_tokens"):
        value = record.get(key)
        if value is not None and (type(value) is not int or value < 0):
            raise ValueError(f"Invalid actual usage {key}")
    cache, inputs = record.get("cached_input_tokens"), record.get("input_tokens")
    if cache is not None and inputs is not None and cache > inputs:
        raise ValueError("Cached input tokens must be a subset of input tokens")
    elapsed = record.get("elapsed_s")
    if elapsed is not None and (type(elapsed) not in (int, float) or not math.isfinite(elapsed) or elapsed < 0):
        raise ValueError("Request elapsed time must be a finite nonnegative measured value")
    root = Path(run_root).resolve() / "agent-usage"
    identifier = canonical_digest(record["request_id"])
    directory = root / identifier
    with run_lock(root / "owner.lock"):
        existing = directory / "record.json"
        if existing.exists():
            stored = read_json(existing)
            if stored["original_record_sha256"] != canonical_digest(record):
                raise ValueError("This request ID already has a different immutable usage record")
            return stored
        result = {**record, "original_record_sha256": canonical_digest(record)}
        directory.mkdir(parents=True, exist_ok=True)
        for key in ("prompt", "response"):
            path_key = key + "_path"
            if record.get(path_key):
                source = Path(record[path_key]).resolve(strict=True)
                destination = directory / (key + ".txt")
                shutil.copyfile(source, destination)
                result[key] = {"path": str(destination), "sha256": file_digest(destination)}
            elif key in record and isinstance(record[key], str):
                destination = directory / (key + ".txt")
                destination.write_text(record[key], encoding="utf-8")
                result[key] = {"path": str(destination), "sha256": file_digest(destination)}
            else:
                result[key] = {"status": "not_reported"}
        atomic_json(existing, result)
        return result


def usage_summary(run_root):
    records = [read_json(p) for p in sorted((Path(run_root) / "agent-usage").glob("*/record.json"))]
    by_role = defaultdict(list)
    for row in records:
        for key in ("prompt", "response"):
            artifact = row.get(key, {})
            if "path" in artifact and file_digest(artifact["path"]) != artifact["sha256"]:
                raise ValueError("An archived model prompt or response changed")
        by_role[row["role"]].append(row)

    def aggregate(rows):
        result = {"recorded_requests": len(rows)}
        for key in ("input_tokens", "output_tokens", "cached_input_tokens", "elapsed_s"):
            known = [r[key] for r in rows if r.get(key) is not None]
            result[key] = {"known": sum(known), "not_reported_requests": len(rows)-len(known)}
        result["total_tokens"] = {
            "known": sum(r["input_tokens"]+r["output_tokens"] for r in rows
                         if r.get("input_tokens") is not None and r.get("output_tokens") is not None),
            "not_reported_requests": sum(r.get("input_tokens") is None or r.get("output_tokens") is None for r in rows)}
        return result

    return {"schema": "ksopt-actual-agent-usage-summary-v1", "all": aggregate(records),
            "by_role": {role: aggregate(rows) for role, rows in by_role.items()},
            "coverage": "adapter_submitted_records" if records else "host_model_usage_not_reported",
            "elapsed_scope": "sum of request durations; overlapping requests may run in parallel"}
