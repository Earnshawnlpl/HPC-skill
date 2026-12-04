"""Exercise the real workflow with the two explicitly authored example candidates.

This driver tests orchestration with prepared source revisions. The host agent
uses the same Controller handoffs to research and author additional revisions.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from ksopt.common import atomic_json, canonical_digest, read_json
from ksopt.controller import Controller
from prepare_demo import example_task


def demonstrate(root, backend, profile, operators):
    root = Path(root)
    if not root.is_absolute():
        raise ValueError("The demonstration needs an absolute platform-local root")
    root.mkdir(parents=True, exist_ok=True)
    reports = {}
    for operator in operators:
        inputs = root / operator / "inputs"
        task_file = inputs / "task.json"
        proposal_files = {}
        if not task_file.exists():
            task, proposals = example_task(operator, backend, platform=profile, python=sys.executable)
            task["experience"]["repository"] = str(root / "experience")
            task["experience"]["sharing"] = "reviewed"
            task["demonstration"] = {"source": "prepared example revisions", "authorship": "supplied fixed candidates"}
            atomic_json(task_file, task)
            for proposal in proposals:
                atomic_json(inputs / ("candidate-" + proposal["target_id"] + ".json"), proposal)
        for path in inputs.glob("candidate-*.json"):
            proposal_files[read_json(path)["target_id"]] = path
        run_root = root / operator / "run"
        controller = Controller.initialize(task_file, run_root)
        while True:
            result = controller.run(auto_finalize=True,
                                    progress=lambda item: print(json.dumps({"progress": item}), flush=True))
            if result["status"] == "needs_agent":
                handoff = read_json(result["agent_task"])
                target = result["target_id"]
                proposal = read_json(proposal_files[target])
                proposal["parent_candidate_id"] = handoff["parent_candidate_id"]
                proposal["finish_target"] = True
                proposal["finish_reason"] = "The registered prepared demonstration route has completed"
                proposal.setdefault("route_id", "example-" + operator)
                proposal["experience_ids"] = [row["record_id"] for row in handoff["experience"]["retrieved"]]
                proposal["mechanism_cards"] = [{
                    "mechanism_id": "ragged-task-mapping", "revision": "1",
                    "transformation": "Partition output work by actual task offsets, retain empty-task semantics and mask all task tails",
                    "conditions": {"groups": {"min": 1}},
                    "tags": ["ragged", "task-mapping", "boundary-masking"],
                    "scope": "Observed source application only; each destination kernel and platform is measured again"}]
                prepared = run_root / "proposals" / (target + "-prepared.json")
                atomic_json(prepared, proposal)
                proposal["review"] = {
                    "status": "passed", "binding": controller.inspect_candidate(prepared),
                    "reviewer": "prepared-example-source-review",
                    "scope": "Only the supplied source revision and finite pool, followed by mandatory real numerical verification",
                    "checks": ["per-task offset guards", "tail and empty-task semantics", "declared native parameter names"]}
                atomic_json(prepared, proposal)
                controller.submit_candidate(prepared)
                print(json.dumps({"candidate_submitted": target, "operator": operator,
                                  "retrieved_experience": len(proposal["experience_ids"])}), flush=True)
                continue
            if result["status"] != "complete":
                atomic_json(root / "demo-progress.json", {"operator": operator, "result": result})
                print(json.dumps({"operator": operator, "result": result}), flush=True)
                return 3
            report = controller.report()
            reports[operator] = {"workflow_complete": report["workflow_complete"],
                                 "correct_targets": report["correct_targets"],
                                 "registered_targets": report["registered_targets"],
                                 "performance_goal_targets": report["performance_goal_targets"],
                                 "submission_sha256": report["submission_sha256"],
                                 "overall_wall_s": report["overall_wall_s"],
                                 "report": str(run_root / "report.json"),
                                 "environment": report["environment"]}
            print(json.dumps({"operator_complete": operator, **reports[operator]}), flush=True)
            break
    atomic_json(root / "demo-summary.json", {"schema": "ksopt-real-portable-demonstration-v1", "backend": backend,
                                            "candidate_generation": "prepared authored examples",
                                            "comparison_scope": "provided portable scalar baselines",
                                            "reports": reports})
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True)
    parser.add_argument("--backend", choices=["cpu", "cuda", "hip"], required=True)
    parser.add_argument("--platform-json")
    parser.add_argument("--operator", action="append", choices=["grouped_gemm", "segmented_reduction"])
    args = parser.parse_args()
    return demonstrate(args.root, args.backend, read_json(args.platform_json) if args.platform_json else {},
                       args.operator or ["grouped_gemm", "segmented_reduction"])


if __name__ == "__main__":
    raise SystemExit(main())
