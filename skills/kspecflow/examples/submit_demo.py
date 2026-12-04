"""Submit both prepared examples through the configured execution transport."""

import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from ksopt.common import atomic_json, canonical_digest, file_digest, read_json
from ksopt.execution import execute_request


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True)
    parser.add_argument("--backend", choices=("cpu", "cuda", "hip"), required=True)
    parser.add_argument("--platform-json", required=True)
    args = parser.parse_args()
    root = Path(args.root)
    if not root.is_absolute():
        parser.error("--root must be absolute on the controller host")
    root.mkdir(parents=True, exist_ok=True)
    example = Path(__file__).resolve().parent
    sources = ["demo_job.py", "run_demo.py", "prepare_demo.py", "adapter.py", "example_runtime.py", "portable.hpp",
               "grouped_gemm_baseline.cpp", "grouped_gemm_candidate.cpp",
               "segmented_reduction_baseline.cpp", "segmented_reduction_candidate.cpp"]
    task = {"adapter": ["{python}", "{skill_root}/examples/demo_job.py"],
            "adapter_dependencies": {name: {"path": str(example / name), "sha256": file_digest(example / name)} for name in sources},
            "platform": read_json(args.platform_json)}
    request = {"schema": "ksopt-prepared-demonstration-v1", "action": "demonstrate", "stage": "development",
               "run_root": str(root), "backend": args.backend, "platform": task["platform"],
               "operators": ["grouped_gemm", "segmented_reduction"]}
    request["request_id"] = canonical_digest(request)
    result = execute_request(task, root, request)
    atomic_json(root / "allocation-result.json", result)
    print({"status": result["status"], "correct": result.get("correct"), "result": str(root / "allocation-result.json")})
    return 0 if result["status"] == "ok" and result.get("correct") is True else 3


if __name__ == "__main__":
    raise SystemExit(main())
