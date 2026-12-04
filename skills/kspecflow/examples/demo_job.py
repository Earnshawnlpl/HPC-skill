"""Run the prepared two-operator demonstration inside one allocated job."""

import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from ksopt.common import atomic_json, read_json
from run_demo import demonstrate


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    request = read_json(args.request)
    profile = dict(request["platform"])
    profile["execution"] = "local"
    profile["environment_policy"] = "physical"
    # The outer executor owns the shared-device lock for this allocation.
    for key in ("host", "launch_prefix", "device_lock_path"):
        profile.pop(key, None)
    root = Path(request["run_root"]) / "demonstration"
    code = demonstrate(root, request["backend"], profile, request["operators"])
    summary = read_json(root / "demo-summary.json") if code == 0 else None
    correct = code == 0 and all(row["workflow_complete"] and row["correct_targets"] == row["registered_targets"]
                                for row in summary["reports"].values())
    atomic_json(args.output, {"status": "ok" if code == 0 else "runtime_error", "correct": correct,
                              "summary": summary, "summary_path": str(root / "demo-summary.json"),
                              "scope": "prepared source candidates; actual per-version tuning, final T and A"})
    return code


if __name__ == "__main__":
    raise SystemExit(main())
