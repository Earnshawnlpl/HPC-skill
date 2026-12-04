"""Control invariants use deterministic adapter fixtures, never GPU performance data."""

from __future__ import annotations

from collections import Counter
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from ksopt.common import atomic_json, canonical_digest, file_digest, read_json
from ksopt.controller import Controller
from ksopt.experience import ExperienceRepository
from ksopt.parameters import candidate_pool, configurations


class AdapterFixture:
    def __init__(self):
        self.entered = Counter()
        self.cache = {}
        self.interrupt_stage = None
        self.interrupted = False
        self.ambiguous_a = False
        self.environment = None
        self.execution_environment = None
        self.capabilities = None

    def __call__(self, task, run_root, request):
        identity = request["request_id"]
        if identity in self.cache:
            return copy.deepcopy(self.cache[identity])
        if request["stage"] == "A" and self.ambiguous_a:
            return {"status": "needs_reconciliation", "request_sha256": canonical_digest(request),
                    "reason": "Worker dispatch status is unknown"}
        self.entered[identity] += 1
        action = request["action"]
        if action == "probe":
            result = {"status": "ok", "environment": self.environment or {"backend": "test_fixture", "device_id": "cpu-fixture"}}
            if self.capabilities is not None:
                result["capabilities"] = copy.deepcopy(self.capabilities)
        elif action == "integrate":
            source = Path(run_root) / "fixture-unified.json"
            atomic_json(source, {"routes": request["routes"]})
            result = {"status": "ok", "candidate": {"source": {"path": str(source), "sha256": file_digest(source)},
                                                    "entry_point": "run", "configuration": {}}}
        else:
            candidate = request["candidate"]
            text = Path(candidate["source"]["path"]).read_text()
            config = candidate["configuration"]
            if "routes" in config:
                config = config["routes"][request["target"]["id"]]
            knob = config.get("tile", 1)
            correct = "incorrect" not in text and knob != 3
            if request["stage"] == "T_search":
                latency = {1: 50.0, 2: 30.0, 3: 90.0}[knob]
            else:
                latency = 100.0 if "baseline" in text else {1: 40.0, 2: 60.0, 3: 90.0}[knob]
            reference = 100.0
            if request["stage"] == "T_replay":
                latency, reference = 120.0, 80.0
            if request["stage"] == "O_replay" and "slow" in text:
                latency, reference = 150.0, 100.0
            if request["stage"] == "A":
                latency, reference = 40.0, 100.0
            count = request["measurement"]["pairs"]
            result = {"status": "ok", "correct": correct, "reference_correct": True,
                      "samples_us": [latency] * count, "reference_samples_us": [reference] * count,
                      "execution": self.execution_environment or {"kind": "unit_test_fixture", "device_id": "cpu-fixture"}}
        result["request_sha256"] = canonical_digest(request)
        self.cache[identity] = result
        if request["stage"] == self.interrupt_stage and not self.interrupted:
            self.interrupted = True
            raise ConnectionError("Response lost after worker committed its result")
        return copy.deepcopy(result)


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ksopt-controller-test-")
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.baseline = self.directory / "baseline.cpp"
        self.baseline.write_text("baseline fixture", encoding="utf-8")
        self.candidate = self.directory / "candidate.cpp"
        self.candidate.write_text("candidate fixture", encoding="utf-8")
        self.task_path = self.directory / "task.json"
        self.task = {"task_id": "independent-test", "operator_id": "custom.operator",
                     "contract": {"dtype": "float32", "tolerance": {"rtol": .001, "atol": .001}},
                     "targets": [{"id": "short", "structure": {"offsets": [0, 1, 5]}, "features": {"groups": 2}},
                                 {"id": "empty", "structure": {"offsets": [0, 0, 0]}, "features": {"groups": 2}}],
                     "adapter": [sys.executable, "fixture_adapter.py"], "platform": {"execution": "local"},
                     "baseline": {"source": "baseline.cpp", "configuration": {"tile": 1}},
                     "measurement": {"warmup": 0, "pairs": 4, "resamples": 40, "confidence": .95, "seed": 1},
                     "optimization": {"no_gain_patience": 2}}
        atomic_json(self.task_path, self.task)
        self.backend = AdapterFixture()
        self.root = self.directory / "run"
        self.controller = Controller.initialize(self.task_path, self.root, executor=self.backend)

    def proposal(self, target, **changes):
        best = self.controller.state["targets"][target]["best"]["candidate_id"]
        value = {"target_id": target, "parent_candidate_id": best,
                 "source": str(self.candidate), "guard": {"target": target},
                 "parameter_space": {"tile": {"type": "int", "values": [1, 2, 3]}},
                 "mechanism_ids": ["compact_tasks"], "review": {"status": "passed"},
                 "mechanism_cards": [{"mechanism_id": "compact_tasks", "revision": "1", "transformation": "compact empty task slots", "conditions": {}}],
                 "finish_target": True, "finish_reason": "registered demonstration route completed",
                 "route_id": "compact_tasks"}
        value.update(changes)
        value["review"] = {"status": "passed", "binding": {
            "source_sha256": file_digest(value["source"]),
            "pool_sha256": canonical_digest(candidate_pool(value, seed=self.task["measurement"]["seed"])),
            "guard_sha256": canonical_digest(value["guard"]), "dependency_sha256": canonical_digest({})}}
        return value

    def optimize_all(self):
        result = self.controller.run()
        while result["status"] == "needs_agent":
            self.controller.submit_candidate(self.proposal(result["target_id"]))
            result = self.controller.run()
        self.assertEqual(result["status"], "ready_to_finalize")

    def test_full_lifecycle_every_version_tuned_and_unified_t_retains_o(self):
        self.optimize_all()
        result = self.controller.run(auto_finalize=True)
        self.assertEqual(result["status"], "complete")
        report = self.controller.report()
        self.assertEqual(report["registered_targets"], 2)
        self.assertEqual(report["correct_targets"], 2)
        self.assertEqual(report["performance_goal_targets"], 2)
        for row in self.controller.state["targets"].values():
            candidate = self.controller.state["candidates"][row["best"]["candidate_id"]]
            self.assertEqual(len(candidate["trials"]), 3)
            self.assertTrue(candidate["policy_complete"])
            self.assertIsNotNone(candidate["replay"])
        for search in self.controller.state["final_searches"].values():
            self.assertEqual(len(search["trials"]), 3)
            self.assertEqual(search["retained"], "O")
        before = dict(self.backend.entered)
        self.assertEqual(Controller(self.root, executor=self.backend).run()["status"], "complete")
        self.assertEqual(before, dict(self.backend.entered))
        self.assertTrue(all(count == 1 for count in self.backend.entered.values()))

    def test_old_parent_and_guard_mutation_are_rejected(self):
        first = self.controller.run()
        with self.assertRaisesRegex(ValueError, "current target parent"):
            self.controller.submit_candidate(self.proposal(first["target_id"], parent_candidate_id="stale"))
        candidate_id = self.controller.submit_candidate(self.proposal(first["target_id"]))
        state = read_json(self.controller.path)
        state["candidates"][candidate_id]["guard"] = {"target": "different"}
        atomic_json(self.controller.path, state)
        self.assertEqual(self.controller.run()["status"], "blocked")
        self.assertEqual(len(self.controller.state["candidates"][candidate_id]["trials"]), 0)

    def test_snapshot_source_change_blocks_before_measurement(self):
        first = self.controller.run()
        candidate_id = self.controller.submit_candidate(self.proposal(first["target_id"]))
        Path(self.controller.state["candidates"][candidate_id]["source"]["path"]).write_text("tampered")
        result = self.controller.run()
        self.assertEqual(result["status"], "blocked")
        self.assertIn("source bytes changed", result["reason"])

    def test_lost_response_recovers_same_operation_without_duplicate_execution(self):
        first = self.controller.run()
        self.controller.submit_candidate(self.proposal(first["target_id"]))
        self.backend.interrupt_stage = "O_search"
        self.assertEqual(self.controller.run()["status"], "needs_reconciliation")
        self.controller = Controller(self.root, executor=self.backend)
        self.assertEqual(self.controller.run()["status"], "needs_agent")
        self.assertTrue(all(count == 1 for count in self.backend.entered.values()))

    def test_ambiguous_a_does_not_advance_or_repair_frozen_source(self):
        self.optimize_all()
        self.backend.ambiguous_a = True
        self.assertEqual(self.controller.run(auto_finalize=True)["status"], "needs_reconciliation")
        frozen = self.controller.state["submission_sha256"]
        self.assertEqual(self.controller.run()["status"], "needs_reconciliation")
        self.assertEqual(self.controller.state["A"], {})
        self.assertEqual(self.controller.state["submission_sha256"], frozen)
        with self.assertRaisesRegex(ValueError, "only during code optimization"):
            self.controller.submit_candidate({})

    def test_incorrect_version_does_not_increment_no_gain(self):
        first = self.controller.run()
        incorrect = self.directory / "incorrect.cpp"
        incorrect.write_text("incorrect fixture")
        identity = self.controller.submit_candidate(self.proposal(first["target_id"], source=str(incorrect), finish_target=False))
        self.assertEqual(self.controller.run()["status"], "needs_agent")
        row = self.controller.state["targets"][first["target_id"]]
        self.assertEqual(row["routes"]["compact_tasks"]["no_gain"], 0)
        self.assertEqual(row["best"]["candidate_id"], row["baseline"])
        self.assertEqual(self.controller.state["candidates"][identity]["outcome"], "no_correct_configuration")

    def test_cross_kernel_experience_requires_destination_validation(self):
        self.optimize_all()
        repository = ExperienceRepository(self.root / "experience")
        options = repository.retrieve({"task_id": "second-task", "operator_id": "another.operator", "mechanisms": ["compact_tasks"]})
        self.assertTrue(options)
        self.assertTrue(all(row["transfer_requires_target_validation"] for row in options))
        self.assertTrue(any(row["kind"] == "mechanism" for row in options))

    def test_stagnation_pauses_one_route_and_keeps_other_routes_available(self):
        planned = copy.deepcopy(self.task)
        planned["optimization"]["routes"] = ["route-a", "route-b"]
        atomic_json(self.task_path, planned)
        self.controller = Controller.initialize(self.task_path, self.directory / "planned", executor=self.backend)
        first = self.controller.run()
        target_id = first["target_id"]
        for index in range(2):
            slow = self.directory / f"slow-{index}.cpp"
            slow.write_text(f"slow candidate revision {index}")
            self.controller.submit_candidate(self.proposal(target_id, source=str(slow), route_id="route-a", finish_target=False))
            self.assertEqual(self.controller.run()["status"], "needs_agent")
        row = self.controller.state["targets"][target_id]
        self.assertEqual(row["routes"]["route-a"]["status"], "paused")
        self.assertEqual(row["routes"]["route-b"]["status"], "pending")
        self.assertFalse(row["closed"])

    def test_all_planned_routes_exhausted_closes_target_with_unmet_goal(self):
        task = copy.deepcopy(self.task)
        task["targets"] = task["targets"][:1]
        task["optimization"]["routes"] = ["route-a"]
        atomic_json(self.task_path, task)
        self.controller = Controller.initialize(self.task_path, self.directory / "unmet", executor=self.backend)
        target = self.controller.run()["target_id"]
        for index in range(2):
            slow = self.directory / f"slow-unmet-{index}.cpp"
            slow.write_text(f"slow candidate revision {index}")
            self.controller.submit_candidate(self.proposal(target, source=str(slow), route_id="route-a", finish_target=False))
            result = self.controller.run()
        self.assertEqual(result["status"], "ready_to_finalize")
        row = self.controller.state["targets"][target]
        self.assertTrue(row["closed"])
        self.assertFalse(row.get("baseline_goal_met", False))
        self.assertEqual(row["best"]["candidate_id"], row["baseline"])
        self.assertEqual(row["close_reason"], "registered_routes_exhausted_goal_unmet")

    def test_reaching_goal_closes_target_without_manual_finish_flag(self):
        first = self.controller.run()
        target = first["target_id"]
        self.controller.submit_candidate(self.proposal(target, finish_target=False))
        self.assertEqual(self.controller.run()["status"], "needs_agent")
        row = self.controller.state["targets"][target]
        self.assertTrue(row["closed"])
        self.assertTrue(row["baseline_goal_met"])
        self.assertEqual(row["close_reason"], "baseline_performance_goal_met")

    def test_target_structure_and_adapter_runtime_drift_are_rejected(self):
        self.controller.run()
        state = read_json(self.controller.path)
        state["targets"]["short"]["target"]["structure"] = {"offsets": [0, 7, 9]}
        atomic_json(self.controller.path, state)
        with self.assertRaisesRegex(ValueError, "target structure changed"):
            self.controller.status()

    def test_stage_seeds_are_private_and_independent(self):
        self.optimize_all()
        self.controller.run(auto_finalize=True)
        requests = [op["request"] for op in self.controller.state["operations"].values()
                    if op["request"].get("target", {}).get("id") == "short"]
        seeds = {request["stage"]: request["input_seed"] for request in requests}
        self.assertEqual(len(set(seeds.values())), len(seeds))
        handoff = read_json(next((self.root / "agent-tasks").glob("*.json")))
        self.assertNotIn("private_input_salt", handoff)
        self.assertNotIn(str(seeds["A"]), str(handoff))

    def test_publication_failure_preserves_committed_acceptance_and_measurements(self):
        first = self.controller.run()
        candidate_id = self.controller.submit_candidate(self.proposal(first["target_id"]))
        with patch.object(ExperienceRepository, "add_episode", side_effect=OSError("repository temporarily unavailable")):
            self.assertEqual(self.controller.run()["status"], "blocked")
        state = self.controller.state
        self.assertEqual(state["targets"][first["target_id"]]["best"]["candidate_id"], candidate_id)
        self.assertIsNone(state["targets"][first["target_id"]]["pending"])
        count_before = dict(self.backend.entered)
        self.assertEqual(self.controller.run()["status"], "needs_agent")
        self.assertEqual(count_before, dict(self.backend.entered))
        self.assertFalse(self.controller.state["experience_publication_queue"])

    def test_physical_device_drift_blocks_before_trial_acceptance(self):
        expected = {"backend": "cuda", "device_id": "GPU-X|sm_90|pci=0001", "host": "node-a"}
        self.backend.environment = expected
        self.backend.execution_environment = {**expected, "device_id": "GPU-X|sm_90|pci=0002"}
        result = self.controller.run()
        self.assertEqual(result["status"], "blocked")
        self.assertIn("physical device differs", result["reason"])
        self.assertTrue(any("rejected_environment_result" in op for op in self.controller.state["operations"].values()))
        self.assertFalse(self.controller.state["targets"]["short"]["best"])

    def test_architecture_policy_allows_pci_and_host_changes_but_rejects_architecture(self):
        task = copy.deepcopy(self.task)
        task["platform"]["environment_policy"] = "architecture"
        atomic_json(self.task_path, task)
        self.controller = Controller.initialize(self.task_path, self.directory / "architecture", executor=self.backend)
        expected = {"backend": "cuda", "device_id": "GPU-X|sm_90|pci=0001", "host": "node-a"}
        self.backend.environment = expected
        self.backend.execution_environment = {**expected, "device_id": "GPU-X|sm_90|pci=0002", "host": "node-b"}
        ready = self.controller.run()
        self.assertEqual(ready["status"], "needs_agent")
        self.controller.submit_candidate(self.proposal(ready["target_id"]))
        self.backend.execution_environment["device_id"] = "GPU-X|sm_100|pci=0002"
        result = self.controller.run()
        self.assertEqual(result["status"], "blocked")
        self.assertIn("architecture differs", result["reason"])

    def test_test_fixture_marker_cannot_bypass_real_executor_checks(self):
        real = Controller(self.root)
        with self.assertRaisesRegex(ValueError, "backend differs"):
            real._verify_execution({"action": "measure", "expected_environment": {"backend": "cuda", "device_id": "a"}},
                {"status": "ok", "execution": {"kind": "unit_test_fixture", "device_id": "a"}})
        self.assertFalse(any(ref["path"] == sys.executable for ref in real.task["adapter_files"]))

    def test_main_flow_routes_stages_without_a_second_state_machine(self):
        initial = self.controller.flow()
        self.assertEqual(initial["entrypoint"], "$kspecflow")
        self.assertEqual(initial["current_subskill"]["name"], "kernel-platform-adaptation")
        result = self.controller.run()
        self.assertEqual(result["flow"]["current_subskill"]["name"], "kernel-branch-optimization")
        handoff = read_json(result["agent_task"])
        self.assertEqual((handoff["main_skill"], handoff["stage"], handoff["target_id"]), ("kspecflow", "O", result["target_id"]))
        self.assertTrue(handoff["evidence_refs"])
        self.controller.submit_candidate(self.proposal(result["target_id"]))
        self.assertEqual(self.controller.flow()["current_subskill"]["name"], "kernel-parameter-tuning")
        self.assertTrue(all(row["path"].startswith("subskills/") for row in initial["workflow_order"]))

    def test_untouched_baseline_cannot_be_closed_or_frozen_by_a_reason(self):
        first = self.controller.run()
        with self.assertRaisesRegex(ValueError, "stopping evidence"):
            self.controller.close_target(first["target_id"], "skip optimization")
        with self.assertRaisesRegex(ValueError, "stopping evidence"):
            self.controller.freeze("skip to final tuning")
        self.assertEqual(self.controller.state["phase"], "optimizing")

    def test_candidate_requires_current_target_handoff_and_bound_review(self):
        first = self.controller.run()
        other = next(name for name in self.controller.state["targets"] if name != first["target_id"])
        with self.assertRaisesRegex(ValueError, "current experience and parent handoff"):
            self.controller.submit_candidate(self.proposal(other))
        unreviewed = self.proposal(first["target_id"], review={})
        unreviewed["review"] = {}
        with self.assertRaisesRegex(ValueError, "passed review"):
            self.controller.submit_candidate(unreviewed)
        wrong = self.proposal(first["target_id"])
        wrong["review"]["binding"]["pool_sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "passed review"):
            self.controller.submit_candidate(wrong)
        Path(first["agent_task"]).unlink()
        with self.assertRaisesRegex(ValueError, "handoff changed or is missing"):
            self.controller.submit_candidate(self.proposal(first["target_id"]))

    def test_finish_flag_alone_cannot_close_a_slow_route(self):
        first = self.controller.run()
        target_id = first["target_id"]
        slow = self.directory / "slow-finish.cpp"
        slow.write_text("slow source with an unsupported finish shortcut")
        self.controller.submit_candidate(self.proposal(target_id, source=str(slow), finish_target=True))
        again = self.controller.run()
        self.assertEqual(again["status"], "needs_agent")
        self.assertEqual(again["target_id"], target_id)
        self.assertFalse(self.controller.state["targets"][target_id]["closed"])

    def test_finite_route_requires_all_predeclared_versions_even_when_patience_is_one(self):
        task = copy.deepcopy(self.task)
        task["targets"] = task["targets"][:1]
        task["optimization"]["no_gain_patience"] = 1
        versions, sources = [], []
        for index in range(2):
            source = self.directory / f"slow-finite-{index}.cpp"
            source.write_text(f"slow finite source {index}")
            sources.append(source)
            versions.append({"source_sha256": file_digest(source),
                "pool_sha256": canonical_digest(candidate_pool({"parameter_space": {"tile": {"type": "int", "values": [1, 2, 3]}}}, seed=task["measurement"]["seed"])),
                "guard_sha256": canonical_digest({"target": "short"}),
                "dependency_content_sha256": canonical_digest({})})
        task["targets"][0]["routes"] = ["finite-route"]
        task["targets"][0]["route_plan"] = {"finite-route": versions}
        atomic_json(self.task_path, task)
        self.controller = Controller.initialize(self.task_path, self.directory / "finite", executor=self.backend)
        self.controller.run()
        self.controller.submit_candidate(self.proposal("short", source=str(sources[0]), route_id="finite-route"))
        self.assertEqual(self.controller.run()["status"], "needs_agent")
        self.assertFalse(self.controller.state["targets"]["short"]["closed"])
        with self.assertRaisesRegex(ValueError, "stopping evidence"):
            self.controller.close_target("short", "patience alone")
        self.controller.submit_candidate(self.proposal("short", source=str(sources[1]), route_id="finite-route"))
        self.assertEqual(self.controller.run()["status"], "ready_to_finalize")
        self.assertEqual(self.controller.state["targets"]["short"]["routes"]["finite-route"]["status"], "exhausted")
        self.assertFalse(self.controller.state["targets"]["short"].get("baseline_goal_met", False))

    def test_experience_query_uses_actual_contract_and_probe_with_frozen_snapshot(self):
        task = copy.deepcopy(self.task)
        task["contract"]["layout"] = "contiguous"
        task["platform"]["backend"] = "requested-backend"
        task["targets"][0]["features"]["dtype"] = "feature-label"
        atomic_json(self.task_path, task)
        self.controller = Controller.initialize(self.task_path, self.directory / "query-facts", executor=self.backend)
        self.backend.capabilities = {"compiler_verified": True, "async_copy": False}
        repository = ExperienceRepository(self.controller.root / "experience")
        base = {"revision": "1", "operator_id": task["operator_id"], "status": "candidate",
                "transformation": "A source-backed route to validate on the destination"}
        repository.add_mechanism({**base, "mechanism_id": "applicable", "conditions": {
            "dtype": ["float32"], "layout": "contiguous", "backend": "test_fixture",
            "capabilities": {"compiler_verified": True}, "groups": {"min": 2, "max": 2}}})
        repository.add_mechanism({**base, "mechanism_id": "wrong-capability", "conditions": {"capabilities": {"async_copy": True}}})
        repository.add_mechanism({**base, "mechanism_id": "wrong-contract", "conditions": {"contract": {"layout": "strided"}}})
        ready = self.controller.run()
        handoff = read_json(ready["agent_task"])
        view = handoff["experience"]
        query = view["query"]
        self.assertEqual(query["contract"], task["contract"])
        self.assertEqual((query["dtype"], query["layout"], query["backend"]), ("float32", "contiguous", "test_fixture"))
        self.assertEqual(query["features"], task["targets"][0]["features"])
        self.assertEqual(query["capabilities"], self.backend.capabilities)
        self.assertEqual([row["record_id"] for row in view["retrieved"]], ["applicable@1"])
        self.assertNotIn(self.controller.state["private_input_salt"], json.dumps(query))
        self.assertNotIn("A", query)
        repository.add_mechanism({**base, "mechanism_id": "later", "conditions": {}})
        again = read_json(self.controller.run()["agent_task"])["experience"]
        self.assertEqual(again, view)

    def test_requested_capability_does_not_invent_probe_support(self):
        task = copy.deepcopy(self.task)
        task["platform"]["capabilities"] = {"async_copy": True}
        atomic_json(self.task_path, task)
        self.controller = Controller.initialize(self.task_path, self.directory / "query-unknown", executor=self.backend)
        repository = ExperienceRepository(self.controller.root / "experience")
        repository.add_mechanism({"mechanism_id": "requires-async", "revision": "1", "operator_id": task["operator_id"],
            "status": "candidate", "transformation": "Use supported asynchronous copies",
            "conditions": {"capabilities": {"async_copy": True}}})
        view = read_json(self.controller.run()["agent_task"])["experience"]
        self.assertNotIn("capabilities", view["query"])
        self.assertEqual(view["retrieved"], [])


class ParameterTests(unittest.TestCase):
    def test_typed_and_conditional_pool_has_canonical_inactive_values(self):
        pool = configurations({"split": {"type": "bool", "values": [False, True]},
            "parts": {"type": "int", "values": [2, 4], "when": {"split": [True]}},
            "scale": {"type": "float", "values": [0, .5]},
            "method": {"type": "enum", "values": ["serial", "parallel"]}}, seed=4)
        self.assertEqual(len(pool), 12)
        self.assertTrue(all("parts" not in row for row in pool if row["split"] is False))
        self.assertEqual(pool, configurations({"split": {"type": "bool", "values": [False, True]},
            "parts": {"type": "int", "values": [2, 4], "when": {"split": [True]}},
            "scale": {"type": "float", "values": [0, .5]},
            "method": {"type": "enum", "values": ["serial", "parallel"]}}, seed=4))

    def test_invalid_types_duplicates_and_cycles_rejected(self):
        cases = [{"x": {"type": "int", "values": [True]}},
                 {"x": {"type": "float", "values": [1, 1.0]}},
                 {"x": {"type": "bool", "values": [0]}},
                 {"x": {"type": "float", "values": [float("nan")]}},
                 {"x": {"type": "int", "values": [1], "when": {"y": [1]}},
                  "y": {"type": "int", "values": [1], "when": {"x": [1]}}}]
        for case in cases:
            with self.subTest(case=case), self.assertRaises(ValueError):
                configurations(case)
        with self.assertRaisesRegex(ValueError, "Duplicate configurations"):
            candidate_pool({"configurations": [{"x": 1}, {"x": 1}]})


if __name__ == "__main__":
    unittest.main()
