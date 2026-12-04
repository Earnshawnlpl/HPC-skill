"""Derive the main Skill's next subskill from the existing controller state."""

from .common import canonical_digest


SKILLS = {
    "platform": "kernel-platform-adaptation",
    "workloads": "kernel-workload-baselines",
    "experience": "kernel-experience-library",
    "branch": "kernel-branch-optimization",
    "tuning": "kernel-parameter-tuning",
    "execution": "kernel-experiment-execution",
    "integration": "kernel-integration-validation",
    "results": "kernel-results-analysis",
}


def skill_reference(key):
    name = SKILLS[key]
    return {"name": name, "path": f"subskills/{name}/SKILL.md"}


def route(state):
    """Routing is a view. Phase transitions remain owned by Controller."""
    phase = state["phase"]
    target_id = None
    if phase == "setup":
        if state["environment"] is None:
            key, action = "platform", "probe_registered_platform"
        else:
            key, action = "workloads", "validate_and_tune_baselines"
            for name, row in state["targets"].items():
                candidate = state["candidates"].get(row["baseline"])
                if candidate is not None and not candidate.get("policy_complete"):
                    key, action, target_id = "tuning", "baseline_parameter_search", name
                    break
    elif phase == "optimizing":
        if state.get("experience_publication_queue"):
            key, action = "experience", "publish_completed_optimization_evidence"
        else:
            key, action = "integration", "freeze_completed_targets"
            for name, row in state["targets"].items():
                if row["closed"]:
                    continue
                target_id = name
                if row["pending"]:
                    key, action = "tuning", "evaluate_current_source_version"
                else:
                    view = canonical_digest([name, row["best"]["candidate_id"]])
                    if view not in state.get("experience_views", {}):
                        key, action = "experience", "retrieve_and_freeze_target_experience"
                    else:
                        key, action = "branch", "author_and_review_next_candidate"
                break
    elif phase == "integrating":
        key, action = "integration", "build_and_check_unified_entry"
    elif phase == "final_tuning":
        key, action = "tuning", "unified_entry_final_tuning_and_confirmation"
    elif phase == "independent_acceptance":
        key, action = "integration", "evaluate_frozen_submission_once"
    elif phase == "complete":
        key, action = "results", "report_per_target_results_and_total_costs"
    else:
        raise ValueError(f"Cannot route unknown controller phase {phase}")
    return {"entrypoint": "$kspecflow", "phase": phase, "target_id": target_id,
            "current_subskill": skill_reference(key), "next_action": action,
            "execution_subskill": skill_reference("execution"),
            "workflow_order": [skill_reference(name) for name in SKILLS],
            "dispatcher": "scripts/kernel_opt.py"}
