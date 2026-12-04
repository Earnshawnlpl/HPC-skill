"""Shared serialization, process locks and paired statistical calculations."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import random
from statistics import median
import time


def canonical_digest(value):
    data = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return sha256(data.encode("utf-8")).hexdigest()


def file_digest(path):
    digest = sha256()
    with Path(path).open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{time.time_ns()}.tmp")
    try:
        with temporary.open("x", encoding="utf-8", newline="\n") as output:
            json.dump(value, output, ensure_ascii=False, indent=2, allow_nan=False)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
        if os.name != "nt":
            descriptor = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
    finally:
        temporary.unlink(missing_ok=True)


def utc_now():
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def run_lock(path):
    """Hold an OS-released lock so a process crash cannot leave a stale owner."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        if os.name == "nt":
            import msvcrt
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield
        finally:
            if os.name == "nt":
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle, fcntl.LOCK_UN)


def _quantile(ordered, probability):
    position = (len(ordered) - 1) * probability
    low = math.floor(position)
    high = math.ceil(position)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def paired_summary(candidate_samples, reference_samples, confidence=0.95, resamples=2000, seed=0):
    """Bootstrap paired ratios of reference / candidate, retaining pairing."""
    if len(candidate_samples) != len(reference_samples) or not candidate_samples:
        raise ValueError("Paired timing samples must have equal nonzero lengths")
    if not 0 < confidence < 1 or type(resamples) is not int or resamples < 1:
        raise ValueError("Invalid confidence or bootstrap resample count")
    values = [*candidate_samples, *reference_samples]
    if any(type(x) not in (float, int) or not math.isfinite(x) or x <= 0 for x in values):
        raise ValueError("Timing samples must be finite positive numbers")
    ratios = [reference / candidate for candidate, reference in zip(candidate_samples, reference_samples)]
    generator = random.Random(seed)
    draws = sorted(median(generator.choices(ratios, k=len(ratios))) for _ in range(resamples))
    tail = (1 - confidence) / 2
    return {"median": median(ratios), "lower": _quantile(draws, tail),
            "upper": _quantile(draws, 1 - tail), "confidence": confidence,
            "pairs": len(ratios), "bootstrap_resamples": resamples,
            "definition": "median of paired reference_us / candidate_us"}
