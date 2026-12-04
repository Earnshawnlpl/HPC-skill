"""Create task and proposal inputs for a real portable demonstration."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from ksopt.common import canonical_digest
from ksopt.parameters import candidate_pool
from example_runtime import EXAMPLES, file_digest


def artifact(path):
    path = Path(path).resolve(strict=True)
    return {"path": str(path), "sha256": file_digest(path)}


def example_task(operator, backend, *, platform=None, python=None):
    if operator not in {"grouped_gemm", "segmented_reduction"}:
        raise ValueError("unknown demonstration operator")
    if backend not in {"cpu", "cuda", "hip"}:
        raise ValueError("unknown demonstration backend")
    common = {"portable_runtime": artifact(EXAMPLES / "portable.hpp")}
    baseline = {"source": artifact(EXAMPLES / f"{operator}_baseline.cpp"),
                "entry_point": "run", "dependencies": common,
                "configuration": {"block_size": 128},
                "parameter_space": {"block_size": {"type": "int", "values": [64, 128, 256]}},
                "description": "Provided portable scalar implementation; no vendor-best claim"}
    if operator == "grouped_gemm":
        structures = [([8, 16, 32, 64], 64, 64), ([0, 1, 7, 33], 65, 31), ([0, 0, 1, 257], 63, 17)]
        space = {"tile": {"type": "int", "values": [8, 16, 32]}}
        mechanisms = ["ragged-task-mapping", "tile-reuse", "ragged-boundary-guards"]
        semantics = "For each expert e, output[offset[e]:offset[e+1]] = a_slice @ b[e].T"
    else:
        structures = [([64, 64, 64, 64], 1, 1), ([0, 1, 7, 65], 1, 1), ([0, 0, 1, 4097], 1, 1)]
        space = {"block_size": {"type": "int", "values": [64, 128, 256]},
                 "items_per_thread": {"type": "int", "values": [1, 4]}}
        mechanisms = ["ragged-task-mapping", "segmented-task-decomposition", "parallel-reduction"]
        semantics = "For each segment e, output[e] = sum(a[offset[e]:offset[e+1]]); empty segments produce zero"
    targets = []
    for name, (lengths, n, k) in zip(("regular", "empty-and-tail", "long-tail"), structures):
        offsets = [0]
        for length in lengths: offsets.append(offsets[-1]+length)
        target = {"id": name, "shape": {"n": n, "k": k}, "structure": {"offsets": offsets},
                  "features": {"total": offsets[-1], "groups": len(lengths),
                               "empty_ratio": lengths.count(0)/len(lengths), "max_length": max(lengths)}}
        targets.append(target)
    execution = {"execution": "local", "backend": backend}
    execution.update(platform or {})
    execution["backend"] = backend
    task = {"task_id": f"portable-{operator}-{backend}", "operator_id": operator,
            "contract": {"semantics": semantics, "dtype": "float32", "layout": "contiguous",
                         "tolerances": {"output": {"rtol": 1e-4, "atol": 1e-4}},
                         "empty_policy": "allow", "output_allocation": "included",
                         "timing_scope": "preloaded-inputs-output-allocation-dispatch-launch-sync",
                         "reference": "Python float64 math.fsum from exact float32 input values",
                         "baseline_scope": "provided portable scalar implementation"},
            "targets": targets, "adapter": [python or "{python}", "{skill_root}/examples/adapter.py"],
            "adapter_dependencies": {name: artifact(EXAMPLES / name) for name in
                                     ("adapter.py", "example_runtime.py", "portable.hpp")},
            "platform": execution, "baseline": baseline,
            "measurement": {"warmup": 10, "pairs": 30, "confidence": 0.95, "resamples": 2000, "seed": 173},
            "optimization": {"speedup_goal": 1.0, "no_gain_patience": 3, "progress_interval_s": 900},
            "maximum_parallel_agents": 4,
            "experience": {"mechanisms": mechanisms, "promotion": "local-review-and-remeasurement"}}
    proposals = []
    for target in targets:
        proposal = {"target_id": target["id"], "source": artifact(EXAMPLES / f"{operator}_candidate.cpp"),
                    "entry_point": "run", "dependencies": common, "parameter_space": space,
                    "guard": {"operator_id": operator, "shape": target["shape"],
                              "offsets": target["structure"]["offsets"]},
                    "mechanism_ids": mechanisms,
                    "route_id": "tiled-gemm" if operator == "grouped_gemm" else "parallel-reduction",
                    "hypothesis": "Reorganize work for this exact ragged structure and measure complete-call improvement",
                    "finish_target": True,
                    "finish_reason": "registered demonstration route completed"}
        target["routes"] = [proposal["route_id"]]
        target["route_plan"] = {proposal["route_id"]: [{
            "source_sha256": file_digest(proposal["source"]["path"]),
            "pool_sha256": canonical_digest(candidate_pool(proposal, seed=task["measurement"]["seed"])),
            "guard_sha256": canonical_digest(proposal["guard"]),
            "dependency_content_sha256": canonical_digest({
                name: file_digest(reference["path"]) for name, reference in proposal["dependencies"].items()})}]}
        proposals.append(proposal)
    return task, proposals


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--operator", choices=["grouped_gemm", "segmented_reduction"], required=True)
    parser.add_argument("--backend", choices=["cpu", "cuda", "hip"], required=True)
    parser.add_argument("--output", required=True, help="Absolute task input directory on the selected target platform")
    parser.add_argument("--platform-json", help="Optional execution backend profile")
    parser.add_argument("--python", help="Python used by the adapter on the execution host")
    args = parser.parse_args()
    output = Path(args.output)
    if not output.is_absolute():
        parser.error("--output must be an absolute target-platform directory")
    profile = json.loads(Path(args.platform_json).read_text(encoding="utf-8")) if args.platform_json else None
    task, proposals = example_task(args.operator, args.backend, platform=profile, python=args.python)
    output.mkdir(parents=True, exist_ok=False)
    (output / "task.json").write_text(json.dumps(task, ensure_ascii=False, indent=2), encoding="utf-8")
    for proposal in proposals:
        (output / f"candidate-{proposal['target_id']}.json").write_text(json.dumps(proposal, indent=2), encoding="utf-8")
    print(json.dumps({"task": str(output / "task.json"), "candidate_count": len(proposals),
                      "backend": args.backend, "baseline_scope": task["contract"]["baseline_scope"]}))


if __name__ == "__main__":
    main()
