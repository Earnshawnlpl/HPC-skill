"""Real native CPU correctness and unified dispatch regression checks."""
from __future__ import annotations

import copy
import importlib.util
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest


EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
sys.path.insert(0, str(EXAMPLES))
from adapter import execute
from example_runtime import build_runner, check_output, create_arrays, digest, structure, structure_key
from prepare_demo import artifact, example_task
from ksopt.common import canonical_digest
from ksopt.parameters import candidate_pool


class StructureAndReferenceTests(unittest.TestCase):
    def test_same_dimensions_different_offsets_are_distinct(self):
        first = {"shape": {"n": 7, "k": 5}, "structure": {"offsets": [0, 1, 8]}}
        second = {"shape": {"n": 7, "k": 5}, "structure": {"offsets": [0, 4, 8]}}
        self.assertNotEqual(structure_key(first, "grouped_gemm"), structure_key(second, "grouped_gemm"))

    def test_default_adapter_command_is_platform_resolved(self):
        task, _ = example_task("grouped_gemm", "cpu")
        self.assertEqual(task["adapter"], ["{python}", "{skill_root}/examples/adapter.py"])

    def test_prepared_routes_bind_exact_source_pool_guard_and_dependency_content(self):
        for operator in ("grouped_gemm", "segmented_reduction"):
            task, proposals = example_task(operator, "cpu")
            for target, proposal in zip(task["targets"], proposals):
                self.assertEqual(target["routes"], [proposal["route_id"]])
                rows = target["route_plan"][proposal["route_id"]]
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0], {
                    "source_sha256": artifact(proposal["source"]["path"])["sha256"],
                    "pool_sha256": canonical_digest(candidate_pool(proposal, seed=task["measurement"]["seed"])),
                    "guard_sha256": canonical_digest(proposal["guard"]),
                    "dependency_content_sha256": canonical_digest({name: artifact(value["path"])["sha256"]
                                                                for name, value in proposal["dependencies"].items()})})

    def test_negative_or_decreasing_offsets_are_rejected(self):
        for ptr in ([0, 3, 2], [0, -1, 4], [1, 4], [0, True]):
            with self.subTest(ptr=ptr), self.assertRaises(ValueError):
                structure({"structure": {"offsets": ptr}}, "segmented_reduction")

    def test_numeric_seed_changes_values_without_changing_structure(self):
        target = {"structure": {"offsets": [0, 0, 7]}}
        one = create_arrays(target, "segmented_reduction", 5)
        two = create_arrays(target, "segmented_reduction", 6)
        self.assertNotEqual(one["sha256"], two["sha256"])
        self.assertEqual(one["offsets"], two["offsets"])
        self.assertEqual(one["expected"][0], 0)

    def test_nonfinite_candidate_failure_has_serializable_evidence(self):
        correct, errors = check_output([float("nan")], [0.0], {})
        self.assertFalse(correct)
        self.assertEqual(errors["nonfinite_outputs"], 1)
        json.dumps(errors, allow_nan=False)


@unittest.skipUnless(shutil.which("g++"), "A real C++ compiler is required for executable example tests")
class NativeExecutionTests(unittest.TestCase):
    def request(self, directory, operator, target, candidate, baseline, stage="O_search"):
        return {"schema": "ksopt-adapter-request-v1", "request_id": digest([operator, target, stage, candidate]),
                "action": "measure", "stage": stage, "task_id": "cpu-real-test", "operator_id": operator,
                "run_root": str(directory), "platform": {"execution": "local", "backend": "cpu"},
                "measurement": {"warmup": 0, "pairs": 2, "seed": 11},
                "contract": {"tolerances": {"output": {"rtol": 1e-4, "atol": 1e-4}}},
                "target": target, "candidate": candidate, "reference": baseline}

    def test_both_operators_all_real_parameter_configurations(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            for operator in ("grouped_gemm", "segmented_reduction"):
                task, proposals = example_task(operator, "cpu")
                baseline = copy.deepcopy(task["baseline"])
                baseline.pop("parameter_space")
                configurations = ([{"tile": x} for x in (8, 16, 32)] if operator == "grouped_gemm" else
                                  [{"block_size": b, "items_per_thread": i} for b in (64, 128, 256) for i in (1, 4)])
                for target, candidate in zip(task["targets"], proposals):
                    for configuration in configurations:
                        with self.subTest(operator=operator, target=target["id"], configuration=configuration):
                            candidate = {**candidate, "configuration": configuration}
                            result = execute(self.request(directory, operator, target, candidate, baseline))
                            self.assertTrue(result["correct"])
                            self.assertTrue(result["reference_correct"])
                            self.assertTrue(result["errors"]["inputs_unchanged"])
                            self.assertEqual(len(result["samples_us"]), 2)
                            self.assertTrue(all(t > 0 for t in result["samples_us"]))

    def test_all_empty_targets_produce_defined_outputs(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            for operator in ("grouped_gemm", "segmented_reduction"):
                task, proposals = example_task(operator, "cpu")
                target = {"id": "all-empty", "shape": {"n": 5, "k": 7}, "structure": {"offsets": [0, 0, 0]}}
                candidate = {**proposals[0], "configuration": {"tile": 8} if operator == "grouped_gemm" else {"block_size": 64, "items_per_thread": 4}}
                result = execute(self.request(directory, operator, target, candidate, task["baseline"]))
                self.assertTrue(result["correct"])

    def test_unified_entry_loads_after_source_snapshot_and_dispatches_each_structure(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            task, proposals = example_task("grouped_gemm", "cpu")
            originals = directory / "original-branches"
            originals.mkdir()
            for name in ("grouped_gemm_baseline.cpp", "grouped_gemm_candidate.cpp", "portable.hpp"):
                shutil.copyfile(EXAMPLES / name, originals / name)
            task["baseline"]["source"] = artifact(originals / "grouped_gemm_baseline.cpp")
            task["baseline"]["dependencies"]["portable_runtime"] = artifact(originals / "portable.hpp")
            for proposal in proposals:
                proposal["source"] = artifact(originals / "grouped_gemm_candidate.cpp")
                proposal["dependencies"]["portable_runtime"] = artifact(originals / "portable.hpp")
            routes = [{"target_id": target["id"], "target": target, "candidate": proposal, "configuration": {"tile": 8}}
                      for target, proposal in zip(task["targets"], proposals)]
            integrated = execute({"schema": "ksopt-adapter-request-v1", "request_id": "integration", "action": "integrate",
                                  "operator_id": "grouped_gemm", "run_root": str(directory), "routes": routes,
                                  "fallback": task["baseline"]})
            candidate = integrated["candidate"]
            snapshots = directory / "source-snapshots"
            snapshots.mkdir()
            source = Path(candidate["source"]["path"])
            copied = snapshots / (candidate["source"]["sha256"] + source.suffix)
            shutil.copyfile(source, copied)
            candidate["source"] = artifact(copied)
            for name, reference in candidate["dependencies"].items():
                source = Path(reference["path"])
                destination = snapshots / (reference["sha256"] + source.suffix)
                if not destination.exists():
                    shutil.copyfile(source, destination)
                candidate["dependencies"][name] = artifact(destination)
            baseline = copy.deepcopy(task["baseline"])
            baseline["source"] = candidate["dependencies"]["fallback_source"]
            baseline["dependencies"]["portable_runtime"] = candidate["dependencies"]["fallback_dependency_portable_runtime"]
            self.assertTrue(originals.resolve().is_relative_to(directory.resolve()))
            self.assertTrue((directory / "integrations").resolve().is_relative_to(directory.resolve()))
            shutil.rmtree(originals)
            shutil.rmtree(directory / "integrations")
            candidate["configuration"] = {"routes": {target["id"]: {"tile": 16} for target in task["targets"]}}
            for target in task["targets"]:
                result = execute(self.request(directory, "grouped_gemm", target, candidate, baseline, "A"))
                self.assertTrue(result["correct"])
                self.assertEqual(result["execution"]["selected_route"], target["id"])
            unseen = {"id": "unseen-offsets", "shape": {"n": 65, "k": 31}, "structure": {"offsets": [0, 5, 5, 9]}}
            result = execute(self.request(directory, "grouped_gemm", unseen, candidate, baseline, "A"))
            self.assertTrue(result["correct"])
            self.assertEqual(result["execution"]["selected_route"], "fallback")
            target = task["targets"][0]
            request = self.request(directory, "grouped_gemm", target, candidate, baseline, "A")
            arrays = create_arrays(target, "grouped_gemm", 5)
            prepared = build_runner(candidate, request, arrays)
            try:
                prepared.run()
                offsets_object = arrays["offsets"]
                original_identity = id(offsets_object)
                offsets_object[1] += 1
                self.assertEqual(id(arrays["offsets"]), original_identity)
                with self.assertRaisesRegex(ValueError, "structure changed"):
                    prepared.run()
            finally:
                prepared.close()

    def test_changed_source_digest_and_invalid_parameter_are_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            task, proposals = example_task("grouped_gemm", "cpu")
            candidate = {**proposals[0], "configuration": {"tile": 7}}
            with self.assertRaises(RuntimeError):
                execute(self.request(directory, "grouped_gemm", task["targets"][0], candidate, task["baseline"]))
            candidate = copy.deepcopy(proposals[0])
            candidate["source"]["sha256"] = "0" * 64
            with self.assertRaises(ValueError):
                execute(self.request(directory, "grouped_gemm", task["targets"][0], candidate, task["baseline"]))
            candidate = {**proposals[0], "configuration": {"tile": 16, "unused_typo": 128}}
            with self.assertRaises(ValueError):
                execute(self.request(directory, "grouped_gemm", task["targets"][0], candidate, task["baseline"]))


if __name__ == "__main__":
    unittest.main()
