"""Persistent, adapter-neutral specialization, tuning and final acceptance."""

from __future__ import annotations

import copy
import json
import math
from pathlib import Path
import re
import secrets
import statistics
import sys
import time

from .common import atomic_json, canonical_digest, file_digest, paired_summary, read_json, run_lock, utc_now
from .parameters import candidate_pool
from .flow import route as workflow_route


FINITE_VERSION_FIELDS = {"source_sha256", "pool_sha256", "guard_sha256", "dependency_content_sha256"}


class ReconciliationRequired(RuntimeError):
    """A dispatched operation has no verified terminal result yet."""


def _absolute(path, base):
    result = Path(path).expanduser()
    return (base / result).resolve() if not result.is_absolute() else result.resolve()


def _source(value, base):
    result = {"path": str(value)} if isinstance(value, (str, Path)) else dict(value)
    path = _absolute(result["path"], base)
    if not path.is_file():
        raise ValueError(f"Source artifact is missing: {path}")
    actual = file_digest(path)
    if result.get("sha256") not in (None, actual):
        raise ValueError("Source artifact SHA256 differs from the proposal")
    return {"path": str(path), "sha256": actual}


def _samples(result, field, minimum):
    values = result.get(field)
    if not isinstance(values, list) or len(values) < minimum:
        raise ValueError(f"Measurement needs at least {minimum} {field}")
    if any(type(value) not in (int, float) or not math.isfinite(value) or value <= 0 for value in values):
        raise ValueError(f"Measurement contains invalid {field}")
    return values


class Controller:
    """Only this class transitions evidence into best implementations or submissions."""

    def __init__(self, run_root, *, executor=None):
        self.root = Path(run_root).expanduser().resolve()
        self.path = self.root / "state.json"
        self.executor = executor
        self.state = read_json(self.path)
        if self.state["task_sha256"] != canonical_digest(self.state["task"]):
            raise ValueError("The registered task changed")

    @classmethod
    def initialize(cls, task_path, run_root, *, executor=None):
        task_path = Path(task_path).resolve()
        task = read_json(task_path)
        root = Path(run_root).expanduser()
        if not root.is_absolute():
            raise ValueError("run_root must be absolute")
        root = root.resolve()
        cls._validate_task(task)
        if task.get("storage", {}).get("root"):
            storage = Path(task["storage"]["root"]).expanduser()
            if not storage.is_absolute() or not root.is_relative_to(storage.resolve()):
                raise ValueError("run_root must be beneath the declared absolute storage.root")
        task = copy.deepcopy(task)
        task.setdefault("measurement", {})
        for key, value in {"warmup": 10, "pairs": 30, "confidence": .95, "resamples": 2000, "seed": 0}.items():
            task["measurement"].setdefault(key, value)
        task.setdefault("optimization", {})
        for key, value in {"speedup_goal": 1.0, "no_gain_patience": 3, "progress_interval_s": 900}.items():
            task["optimization"].setdefault(key, value)
        cls._validate_task(task)
        task["baseline"]["source"] = _source(task["baseline"]["source"], task_path.parent)
        task["baseline"]["dependencies"] = {
            name: _source(ref, task_path.parent) for name, ref in task["baseline"].get("dependencies", {}).items()
        }
        if task.get("experience", {}).get("repository"):
            task["experience"]["repository"] = str(_absolute(task["experience"]["repository"], task_path.parent))
        command = task["adapter"]
        if isinstance(command, dict):
            command = command.get("command")
        if not isinstance(command, list) or not command or any(not isinstance(arg, str) or not arg for arg in command):
            raise ValueError("adapter requires a nonempty command argument list")
        task["adapter"] = [str(_absolute(arg, task_path.parent))
                           if (task_path.parent / arg).is_file() else arg for arg in command]
        def interpreter(index, argument):
            if index != 0:
                return False
            return (argument == "{python}" or Path(argument).resolve() == Path(sys.executable).resolve()
                    or re.fullmatch(r"python(?:\d+(?:\.\d+)*)?(?:\.exe)?", Path(argument).name, re.I) is not None)
        task["adapter_files"] = [_source(arg, task_path.parent) for index, arg in enumerate(task["adapter"])
                                  if Path(arg).is_file() and not interpreter(index, arg)]
        task["adapter_dependencies"] = {name: _source(ref, task_path.parent)
                                         for name, ref in task.get("adapter_dependencies", {}).items()}
        root.mkdir(parents=True, exist_ok=True)
        with run_lock(root / ".controller-owner"):
            if (root / "state.json").exists():
                existing = cls(root, executor=executor)
                if existing.state["task_sha256"] != canonical_digest(task):
                    raise ValueError("Existing run belongs to a different task")
                return existing
            state = {"schema": "ksopt-controller-state-v1", "task": task,
                     "task_sha256": canonical_digest(task), "task_directory": str(task_path.parent),
                     "started_at": utc_now(), "started_epoch": time.time(), "phase": "setup",
                     "private_input_salt": secrets.token_hex(32),
                     "environment": None, "candidates": {}, "operations": {}, "journal": [],
                     "targets": {target["id"]: {"target": target, "baseline": None, "best": None,
                                  "pending": None, "closed": False, "episodes": []}
                                 for target in task["targets"]}, "final_searches": {}, "A": {}}
            planned = task["optimization"].get("routes", [])
            for target in task["targets"]:
                names = target.get("routes", planned)
                if not isinstance(names, list) or any(not isinstance(name, str) or not name for name in names) or len(set(names)) != len(names):
                    raise ValueError("A route plan requires unique nonempty route names")
                finite = target.get("route_plan", {})
                if not isinstance(finite, dict):
                    raise ValueError("route_plan must map route names to finite version identities")
                for name, versions in finite.items():
                    if not isinstance(name, str) or not name or not isinstance(versions, list) or not versions:
                        raise ValueError("A finite route needs its name and nonempty version domain")
                    for version in versions:
                        if not isinstance(version, dict) or set(version) != FINITE_VERSION_FIELDS or any(
                                not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value) for value in version.values()):
                            raise ValueError("Finite route versions require the four source, pool, guard and dependency digests")
                    if len({canonical_digest(version) for version in versions}) != len(versions):
                        raise ValueError("A finite route contains duplicate versions")
                names = list(dict.fromkeys([*names, *finite]))
                state["targets"][target["id"]]["routes"] = {
                    name: {"status": "pending", "no_gain": 0, "episodes": []} for name in names}
                state["targets"][target["id"]]["planned_routes"] = list(names)
                state["targets"][target["id"]]["finite_routes"] = copy.deepcopy(finite)
            atomic_json(root / "state.json", state)
        return cls(root, executor=executor)

    @staticmethod
    def _validate_task(task):
        for name in ("task_id", "operator_id"):
            if not isinstance(task.get(name), str) or not task[name].strip():
                raise ValueError(f"Task requires {name}")
        if not isinstance(task.get("contract"), dict) or not task["contract"]:
            raise ValueError("An explicit operator contract is required")
        targets = task.get("targets")
        if (not isinstance(targets, list) or not targets
                or any(not isinstance(t, dict) or not isinstance(t.get("id"), str) or not t["id"] for t in targets)
                or len({t["id"] for t in targets}) != len(targets)):
            raise ValueError("Task targets require unique nonempty IDs")
        if not isinstance(task.get("platform"), dict) or task["platform"].get("execution") not in {"local", "ssh", "slurm"}:
            raise ValueError("platform.execution must be local, ssh or slurm")
        if task["platform"].get("environment_policy", "physical") not in {"physical", "architecture"}:
            raise ValueError("environment_policy must be physical or architecture")
        if not isinstance(task.get("baseline"), dict) or "source" not in task["baseline"]:
            raise ValueError("Task requires an executable baseline source")
        measurement = task.get("measurement", {})
        for field, minimum in (("warmup", 0), ("pairs", 1), ("resamples", 1), ("seed", 0)):
            value = measurement.get(field, minimum)
            if type(value) is not int or value < minimum:
                raise ValueError(f"Invalid measurement.{field}")
        if not 0 < measurement.get("confidence", .95) < 1:
            raise ValueError("Invalid confidence")
        optimization = task.get("optimization", {})
        for name, default in (("speedup_goal", 1), ("progress_interval_s", 900)):
            value = optimization.get(name, default)
            if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
                raise ValueError(f"Invalid optimization.{name}")
        patience = optimization.get("no_gain_patience", 3)
        if type(patience) is not int or patience < 1:
            raise ValueError("no_gain_patience must be a positive integer")
        agents = task.get("maximum_parallel_agents", 4)
        if type(agents) is not int or not 1 <= agents <= 4:
            raise ValueError("maximum_parallel_agents must be an integer from 1 to 4")
        candidate_pool(task["baseline"])

    @property
    def task(self):
        return self.state["task"]

    def _save(self, event=None, details=None):
        if event:
            self.state["journal"].append({"at": utc_now(), "event": event, "details": details or {}})
        atomic_json(self.path, self.state)

    def _reload(self):
        self.state = read_json(self.path)
        if canonical_digest(self.task) != self.state["task_sha256"]:
            raise ValueError("The registered task changed")
        expected = {target["id"]: target for target in self.task["targets"]}
        if set(expected) != set(self.state["targets"]) or any(
                row["target"] != expected[name] for name, row in self.state["targets"].items()):
            raise ValueError("A registered target structure changed")

    def _snapshot_source(self, ref):
        original = Path(ref["path"])
        if file_digest(original) != ref["sha256"]:
            raise ValueError("Source changed before snapshot")
        directory = self.root / "sources"
        directory.mkdir(exist_ok=True)
        target = directory / (ref["sha256"] + original.suffix)
        if target.exists():
            if file_digest(target) != ref["sha256"]:
                raise ValueError("Immutable source snapshot changed")
        else:
            with target.open("xb") as stream:
                stream.write(original.read_bytes())
        return {"path": str(target), "sha256": ref["sha256"]}

    def _register_candidate(self, manifest, target_id, *, base):
        manifest = copy.deepcopy(manifest)
        pool = candidate_pool(manifest, seed=self.task["measurement"]["seed"])
        source = self._snapshot_source(_source(manifest["source"], base))
        dependencies = {name: self._snapshot_source(_source(ref, base))
                        for name, ref in manifest.get("dependencies", {}).items()}
        binding = {"task_sha256": self.state["task_sha256"], "target_id": target_id,
                   "target_sha256": canonical_digest(self.state["targets"][target_id]["target"])
                   if target_id in self.state["targets"] else canonical_digest(self.task["targets"]),
                   "source_sha256": source["sha256"], "dependencies": dependencies,
                   "guard": manifest.get("guard", {}), "pool_sha256": canonical_digest(pool),
                   "environment_sha256": canonical_digest(self.state["environment"]),
                   "entry_point": manifest.get("entry_point", "run"),
                   "parent_candidate_id": manifest.get("parent_candidate_id")}
        candidate_id = canonical_digest(binding)
        review_binding = {"source_sha256": source["sha256"], "pool_sha256": canonical_digest(pool),
                          "guard_sha256": canonical_digest(binding["guard"]),
                          "dependency_sha256": canonical_digest(dependencies)}
        candidate = {"candidate_id": candidate_id, "source": source, "dependencies": dependencies,
                     "entry_point": binding["entry_point"], "guard": binding["guard"],
                     "binding": binding, "pool": pool, "pool_sha256": canonical_digest(pool),
                     "trials": {}, "selection": None, "replay": None,
                     "mechanism_ids": manifest.get("mechanism_ids", []),
                     "experience_ids": manifest.get("experience_ids", []),
                     "review": manifest.get("review", {}), "hypothesis": manifest.get("hypothesis"),
                     "review_binding": review_binding,
                     "mechanism_cards": manifest.get("mechanism_cards", []),
                     "route_id": manifest.get("route_id") or "mechanisms:" + canonical_digest(manifest.get("mechanism_ids", []))[:16],
                     "finish_target": manifest.get("finish_target", False), "finish_reason": manifest.get("finish_reason")}
        if type(candidate["finish_target"]) is not bool:
            raise ValueError("finish_target must be boolean")
        if candidate["finish_target"] and (not isinstance(candidate["finish_reason"], str) or not candidate["finish_reason"].strip()):
            raise ValueError("An explicit target completion requires finish_reason")
        if not isinstance(candidate["route_id"], str) or not candidate["route_id"]:
            raise ValueError("route_id must be a nonempty string")
        if not isinstance(candidate["guard"], dict):
            raise ValueError("A specialization guard must be declarative metadata")
        for key in ("mechanism_ids", "experience_ids"):
            if not isinstance(candidate[key], list) or any(not isinstance(item, str) or not item for item in candidate[key]):
                raise ValueError(f"{key} requires string identifiers")
        if candidate_id in self.state["candidates"]:
            raise ValueError("This immutable candidate version is already registered")
        self.state["candidates"][candidate_id] = candidate
        return candidate_id

    def _verify_candidate(self, candidate):
        if file_digest(candidate["source"]["path"]) != candidate["source"]["sha256"]:
            raise ValueError("Frozen source bytes changed")
        for ref in candidate.get("dependencies", {}).values():
            if file_digest(ref["path"]) != ref["sha256"]:
                raise ValueError("Frozen dependency bytes changed")
        if canonical_digest(candidate["pool"]) != candidate["pool_sha256"]:
            raise ValueError("Frozen candidate parameter pool changed")
        binding = candidate["binding"]
        actual = {"task_sha256": self.state["task_sha256"], "target_id": binding["target_id"],
                  "target_sha256": canonical_digest(self.state["targets"][binding["target_id"]]["target"])
                  if binding["target_id"] in self.state["targets"] else canonical_digest(self.task["targets"]),
                  "source_sha256": candidate["source"]["sha256"], "dependencies": candidate["dependencies"],
                  "guard": candidate["guard"], "pool_sha256": candidate["pool_sha256"],
                  "environment_sha256": canonical_digest(self.state["environment"]),
                  "entry_point": candidate["entry_point"], "parent_candidate_id": binding.get("parent_candidate_id")}
        if actual != binding or canonical_digest(binding) != candidate["candidate_id"]:
            raise ValueError("Frozen candidate source, pool, guard or environment binding changed")

    def _entry(self, candidate_id, configuration):
        candidate = self.state["candidates"][candidate_id]
        self._verify_candidate(candidate)
        return {key: copy.deepcopy(candidate[key]) for key in
                ("candidate_id", "source", "dependencies", "entry_point", "guard")} | {"configuration": configuration}

    def _verify_runtime(self):
        references = self.task.get("adapter_files", []) + list(self.task.get("adapter_dependencies", {}).values())
        for ref in references:
            if file_digest(ref["path"]) != ref["sha256"]:
                raise ValueError("Registered adapter or runtime dependency changed")

    def _request(self, action, stage, *, target=None, candidate=None, reference=None, **extra):
        self._verify_runtime()
        request = {"schema": "ksopt-adapter-request-v1", "action": action, "stage": stage,
                   "task_id": self.task["task_id"], "operator_id": self.task["operator_id"],
                   "run_root": str(self.root), "platform": self.task["platform"],
                   "contract": self.task["contract"], "measurement": self.task["measurement"], **extra}
        if self.state["environment"] is not None:
            request["expected_environment"] = self.state["environment"]
        if target is not None:
            request["target"] = copy.deepcopy(target)
        if candidate is not None:
            request["candidate"] = candidate
        if reference is not None:
            request["reference"] = reference
        if action == "measure" and target is not None and "baseline" not in request:
            baseline_id = self.state["targets"][target["id"]]["baseline"]
            baseline = self.state["candidates"][baseline_id]
            request["baseline"] = self._entry(baseline_id, baseline["selection"]
                                               if baseline["selection"] is not None else baseline["pool"][0])
        request["input_seed"] = int(canonical_digest({"salt": self.state["private_input_salt"],
                "task": self.task["task_id"], "target": target, "stage": stage})[:12], 16)
        request_id = canonical_digest(request)
        request["request_id"] = request_id
        return request

    def _verify_execution(self, request, result):
        if request["action"] != "measure" or result.get("status") != "ok":
            return
        actual = result.get("execution")
        if not isinstance(actual, dict):
            raise ValueError("A measured result requires actual execution environment evidence")
        if self.executor is not None and actual.get("kind") == "unit_test_fixture":
            return
        expected = request.get("expected_environment")
        if not isinstance(expected, dict):
            raise ValueError("Measurement requires a registered probe environment")
        if not isinstance(actual.get("device_id"), str) or not actual["device_id"]:
            raise ValueError("Measurement did not identify the actual device")
        if actual.get("backend") != expected.get("backend"):
            raise ValueError("Measured backend differs from the registered probe")
        policy = self.task["platform"].get("environment_policy", "physical")
        if policy == "physical":
            if actual["device_id"] != expected.get("device_id"):
                raise ValueError("Measured physical device differs from the registered probe")
            if expected.get("host") is not None and actual.get("host") != expected["host"]:
                raise ValueError("Measured host differs from the registered physical environment")
        elif actual["device_id"].split("|pci=", 1)[0] != str(expected.get("device_id", "")).split("|pci=", 1)[0]:
            raise ValueError("Measured device architecture differs from the registered probe")
        if expected.get("cpu_architecture") is not None and actual.get("cpu_architecture") is not None:
            if expected["cpu_architecture"] != actual["cpu_architecture"]:
                raise ValueError("Measured host architecture differs from the registered probe")

    def _perform(self, action, stage, *, target=None, candidate=None, reference=None, **extra):
        request = self._request(action, stage, target=target, candidate=candidate, reference=reference, **extra)
        request_id = request["request_id"]
        operation = self.state["operations"].get(request_id)
        if operation and operation["request"] != request:
            raise ValueError("Operation request identity changed")
        if operation and operation["status"] == "done":
            return operation["result"]
        if operation is None:
            operation = {"request": request, "status": "intent", "started_at": utc_now(),
                         "started_epoch": time.time(), "attempts": 0}
            self.state["operations"][request_id] = operation
        operation["status"] = "running"
        operation["attempts"] += 1
        self._save("operation_intent", {"request_id": request_id, "stage": stage})
        execute = self.executor
        if execute is None:
            from .execution import execute_request
            execute = execute_request
        try:
            result = execute(self.task, self.root, copy.deepcopy(request))
        except Exception as error:
            operation["status"] = "interrupted"
            operation["error"] = f"{type(error).__name__}: {error}"
            self._save("operation_interrupted", {"request_id": request_id})
            raise ReconciliationRequired(operation["error"]) from error
        if not isinstance(result, dict):
            raise ValueError("Adapter must return an object")
        expected = canonical_digest(request)
        if result.get("request_sha256") != expected:
            raise ValueError("Adapter result is not bound to this exact request")
        if result.get("status") in {"pending", "running", "needs_reconciliation", "submission_unknown"}:
            operation["status"] = result["status"]
            operation["last_observation"] = result
            self._save("operation_wait", {"request_id": request_id, "status": result["status"]})
            raise ReconciliationRequired(result.get("reason", result["status"]))
        if result.get("status") not in {"ok", "incorrect", "invalid", "compile_failed", "runtime_error", "timeout", "unsupported"}:
            raise ValueError("Adapter returned an unknown status")
        try:
            self._verify_execution(request, result)
        except ValueError:
            operation["rejected_environment_result"] = result
            self._save("execution_environment_mismatch", {"request_id": request_id})
            raise
        operation.update(status="done", ended_at=utc_now(), ended_epoch=time.time(), result=result)
        operation["wall_s"] = operation["ended_epoch"] - operation["started_epoch"]
        self._save("operation_complete", {"request_id": request_id, "stage": stage})
        return result

    def _trial(self, candidate, configuration, target, stage, *, entry=None):
        key = canonical_digest(configuration)
        if key in candidate["trials"]:
            return
        invocation = entry or self._entry(candidate["candidate_id"], configuration)
        result = self._perform("measure", stage, target=target, candidate=invocation)
        if result["status"] == "ok" and type(result.get("correct")) is not bool:
            raise ValueError("A measured trial requires an explicit correctness result")
        correct = result.get("status") == "ok" and result.get("correct") is True
        samples = _samples(result, "samples_us", self.task["measurement"]["pairs"]) if correct else []
        candidate["trials"][key] = {"configuration": configuration, "status": "measured" if correct else
                                    "incorrect" if result.get("status") == "ok" and result.get("correct") is False else result["status"],
                                    "result": result, "median_us": statistics.median(samples) if samples else None}
        self._save("configuration_evaluated", {"candidate_id": candidate.get("candidate_id"), "stage": stage, "configuration_id": key})

    def _search_step(self, candidate, target, stage, *, integrated_routes=None):
        if canonical_digest(candidate["pool"]) != candidate["pool_sha256"]:
            raise ValueError("The registered search pool changed")
        pending = [configuration for configuration in candidate["pool"]
                   if canonical_digest(configuration) not in candidate["trials"]]
        if pending and self.task["platform"]["execution"] == "slurm" and self.executor is None:
            return self._batch_search(candidate, target, stage, pending, integrated_routes)
        for configuration in candidate["pool"]:
            if canonical_digest(configuration) not in candidate["trials"]:
                entry = None
                if integrated_routes is not None:
                    routes = {**integrated_routes, target["id"]: configuration}
                    entry = self._entry(self.state["integration"]["candidate_id"], {"routes": routes})
                self._trial(candidate, configuration, target, stage, entry=entry)
                return False
        candidate["policy_complete"] = True
        candidate["pool_exhausted"] = True
        valid = [row for row in candidate["trials"].values() if row["status"] == "measured"]
        candidate["selection"] = (min(valid, key=lambda row: (row["median_us"], canonical_digest(row["configuration"])))
                                  ["configuration"] if valid else None)
        self._save()
        return True

    def _batch_search(self, candidate, target, stage, pending, integrated_routes):
        """One queued Slurm allocation per finite version search, with per-trial receipts."""
        from .execution import execute_requests
        requests = []
        for configuration in pending:
            if integrated_routes is None:
                invocation = self._entry(candidate["candidate_id"], configuration)
            else:
                invocation = self._entry(self.state["integration"]["candidate_id"],
                                         {"routes": {**integrated_routes, target["id"]: configuration}})
            request = self._request("measure", stage, target=target, candidate=invocation)
            requests.append(request)
            operation = self.state["operations"].setdefault(request["request_id"],
                {"request": request, "status": "intent", "started_at": utc_now(),
                 "started_epoch": time.time(), "attempts": 0})
            if operation["request"] != request:
                raise ValueError("Frozen batch request changed")
            operation["status"] = "running"
            operation["attempts"] += 1
        self._save("search_batch_intent", {"stage": stage, "configurations": len(requests)})
        try:
            results = execute_requests(self.task, self.root, requests)
        except Exception as error:
            for request in requests:
                self.state["operations"][request["request_id"]]["status"] = "interrupted"
            self._save("search_batch_interrupted", {"reason": str(error)})
            raise ReconciliationRequired(f"Search batch needs reconciliation: {error}") from error
        if not isinstance(results, list) or len(results) != len(requests):
            raise ValueError("Batch must return one result per original request")
        waiting = []
        for configuration, request, result in zip(pending, requests, results):
            if not isinstance(result, dict) or result.get("request_sha256") != canonical_digest(request):
                raise ValueError("Batch result crossed a trial identity")
            operation = self.state["operations"][request["request_id"]]
            if result.get("status") in {"pending", "running", "needs_reconciliation", "submission_unknown"}:
                operation["status"] = result["status"]
                operation["last_observation"] = result
                waiting.append(request["request_id"])
                continue
            if result.get("status") not in {"ok", "incorrect", "invalid", "compile_failed", "runtime_error", "timeout", "unsupported"}:
                raise ValueError("Unknown terminal batch result status")
            try:
                self._verify_execution(request, result)
            except ValueError:
                operation["rejected_environment_result"] = result
                self._save("execution_environment_mismatch", {"request_id": request["request_id"]})
                raise
            correct = result.get("status") == "ok" and result.get("correct") is True
            samples = _samples(result, "samples_us", self.task["measurement"]["pairs"]) if correct else []
            operation.update(status="done", ended_at=utc_now(), ended_epoch=time.time(), result=result)
            operation["wall_s"] = operation["ended_epoch"] - operation["started_epoch"]
            candidate["trials"][canonical_digest(configuration)] = {
                "configuration": configuration, "status": "measured" if correct else
                "incorrect" if result.get("status") == "ok" and result.get("correct") is False else result["status"], "result": result,
                "median_us": statistics.median(samples) if samples else None}
            self._save("configuration_evaluated", {"stage": stage, "request_id": request["request_id"]})
        self._save()
        if waiting:
            raise ReconciliationRequired(f"{len(waiting)} trials remain queued or require reconciliation")
        return False

    def _paired(self, result):
        if result.get("status") != "ok" or result.get("correct") is not True:
            return None
        if result.get("reference_correct") is not True:
            raise ValueError("Independent comparison has no correct reference")
        policy = self.task["measurement"]
        samples = _samples(result, "samples_us", policy["pairs"])
        reference = _samples(result, "reference_samples_us", policy["pairs"])
        if len(samples) != len(reference):
            raise ValueError("Paired timings have different lengths")
        return paired_summary(samples, reference, confidence=policy["confidence"],
                              resamples=policy["resamples"], seed=policy["seed"])

    def _setup(self):
        if self.state["environment"] is None:
            result = self._perform("probe", "setup")
            if result["status"] != "ok" or not isinstance(result.get("environment"), dict):
                raise ValueError("Target backend probe failed")
            capabilities = result.get("capabilities")
            if capabilities is not None:
                if not isinstance(capabilities, (dict, list)):
                    raise ValueError("Probe capabilities must be an object or a list")
                self.state["capabilities"] = copy.deepcopy(capabilities)
            self.state["environment"] = result["environment"]
            self._save("platform_probed")
            return
        for target_id, row in self.state["targets"].items():
            if row["baseline"] is None:
                row["baseline"] = self._register_candidate(self.task["baseline"], target_id, base=Path(self.state["task_directory"]))
                self._save("baseline_registered", {"target_id": target_id})
            candidate = self.state["candidates"][row["baseline"]]
            if not candidate.get("policy_complete"):
                self._search_step(candidate, row["target"], "baseline_search")
                return
            if candidate["selection"] is None:
                raise ValueError(f"Baseline has no correct configuration for {target_id}")
            if candidate["replay"] is None:
                result = self._perform("measure", "baseline_replay", target=row["target"],
                                       candidate=self._entry(row["baseline"], candidate["selection"]))
                if result.get("status") != "ok" or result.get("correct") is not True:
                    raise ValueError(f"Baseline independent replay failed for {target_id}")
                _samples(result, "samples_us", self.task["measurement"]["pairs"])
                candidate["replay"] = result
                row["best"] = {"candidate_id": row["baseline"], "configuration": candidate["selection"]}
                self._save("baseline_confirmed", {"target_id": target_id})
                return
        self.state["phase"] = "optimizing"
        self._save("optimization_started")

    def _optimize(self, auto_finalize):
        publications = self.state.setdefault("experience_publication_queue", [])
        if publications:
            candidate_id = publications[0]
            candidate = self.state["candidates"][candidate_id]
            target_id = candidate["binding"]["target_id"]
            self._record_experience(target_id, self.state["targets"][target_id], candidate)
            publications.pop(0)
            self._save("experience_published", {"candidate_id": candidate_id})
            return
        for target_id, row in self.state["targets"].items():
            if row["closed"]:
                continue
            candidate_id = row["pending"]
            if candidate_id is None:
                return self._agent_handoff(target_id, row)
            candidate = self.state["candidates"][candidate_id]
            route = row["routes"].setdefault(candidate["route_id"], {"status": "active", "no_gain": 0, "episodes": []})
            if not candidate.get("policy_complete"):
                self._search_step(candidate, row["target"], "O_search")
                return
            outcome = "no_correct_configuration"
            if candidate["selection"] is not None:
                incumbent = row["best"]
                result = self._perform("measure", "O_replay", target=row["target"],
                    candidate=self._entry(candidate_id, candidate["selection"]),
                    reference=self._entry(incumbent["candidate_id"], incumbent["configuration"]),
                    baseline=self._entry(row["baseline"], self.state["candidates"][row["baseline"]]["selection"]))
                candidate["replay"] = result
                paired = self._paired(result)
                candidate["paired"] = paired
                outcome = "independent_correctness_failed" if paired is None else "no_verified_gain"
                if paired is not None:
                    if paired["lower"] > 1:
                        row["best"] = {"candidate_id": candidate_id, "configuration": candidate["selection"]}
                        route["no_gain"] = 0
                        outcome = "accepted"
                    else:
                        route["no_gain"] += 1
                    baseline_samples = result.get("baseline_samples_us")
                    if baseline_samples is None and incumbent["candidate_id"] == row["baseline"]:
                        baseline_samples = result["reference_samples_us"]
                    if baseline_samples is not None and result.get("baseline_correct", True) is True:
                        policy = self.task["measurement"]
                        candidate["baseline_paired"] = paired_summary(result["samples_us"], baseline_samples,
                            confidence=policy["confidence"], resamples=policy["resamples"], seed=policy["seed"])
                        if outcome == "accepted":
                            row["baseline_goal_met"] = candidate["baseline_paired"]["lower"] > self.task["optimization"]["speedup_goal"]
            candidate["outcome"] = outcome
            row["episodes"].append(candidate_id)
            route["episodes"].append(candidate_id)
            route["status"] = "paused" if route["no_gain"] >= self.task["optimization"]["no_gain_patience"] else "active"
            if self._finite_route_exhausted(row, candidate["route_id"]):
                route["status"] = "exhausted"
            row["pending"] = None
            stop = self._stop_evidence(row)
            if stop is not None:
                row["closed"] = True
                row["close_reason"] = stop
            publications.append(candidate_id)
            self._save("candidate_decided", {"target_id": target_id, "candidate_id": candidate_id, "outcome": outcome})
            return
        if auto_finalize:
            self._require_freeze_ready()
            self.state["phase"] = "integrating"
            self._save("algorithms_frozen")
            return
        return {"status": "ready_to_finalize", "phase": "optimizing", "next_action": "run --freeze"}

    def _agent_handoff(self, target_id, row):
        best = row["best"]
        handoff = {"schema": "ksopt-agent-task-v1", "task_id": self.task["task_id"],
                   "main_skill": "kspecflow", "stage": "O", "target_id": target_id,
                   "operator_id": self.task["operator_id"], "target": row["target"],
                   "parent_candidate_id": best["candidate_id"], "parent": self._entry(best["candidate_id"], best["configuration"]),
                   "contract": self.task["contract"], "platform": self.task["platform"],
                   "environment": self.state["environment"], "completed_candidate_ids": row["episodes"],
                   "routes": row["routes"], "planned_routes": row["planned_routes"],
                   "candidate_directory": str(self.root / "proposals" / canonical_digest(target_id)[:16]),
                   "roles": ["researcher", "analyst", "optimizer", "reviewer"],
                   "maximum_parallel_agents": min(4, self.task.get("maximum_parallel_agents", 4)),
                   "model_policy": "one controlling model; optional same-model subagents",
                   "required_delivery": ["target_id", "parent_candidate_id", "source", "entry_point",
                                         "guard", "parameter_space or configurations", "mechanism_ids", "experience_ids"],
                   "next_action": "submit a candidate or close this target with an explicit reason"}
        views = self.state.setdefault("experience_views", {})
        view_key = canonical_digest([target_id, best["candidate_id"]])
        if view_key not in views:
            repository = self._experience_repository()
            snapshot = repository.snapshot(task_id=self.task["task_id"], method_id=self.task.get("method_id"))
            query = {"task_id": self.task["task_id"], "method_id": self.task.get("method_id"),
                     "operator_id": self.task["operator_id"], "features": copy.deepcopy(row["target"].get("features", {})),
                     "contract": copy.deepcopy(self.task["contract"]),
                     "platform_id": canonical_digest(self.state["environment"]),
                     "mechanisms": self.task.get("experience", {}).get("mechanisms", []),
                     "tags": self.task.get("experience", {}).get("tags", [])}
            # Explicit contract/probe facts take precedence over similarly named
            # structural features. Unknown capabilities remain absent.
            for name in ("dtype", "layout"):
                if self.task["contract"].get(name) is not None:
                    query[name] = copy.deepcopy(self.task["contract"][name])
            if self.state["environment"].get("backend") is not None:
                query["backend"] = self.state["environment"]["backend"]
            if "capabilities" in self.state:
                query["capabilities"] = copy.deepcopy(self.state["capabilities"])
            views[view_key] = {"snapshot": snapshot, "query": query,
                               "retrieved": repository.retrieve(query, snapshot=snapshot)}
            self._save("experience_view_frozen", {"target_id": target_id})
        handoff["experience"] = views[view_key]
        handoff["evidence_refs"] = [
            {"kind": "parent_source", **handoff["parent"]["source"]},
            {"kind": "experience_snapshot", "sha256": canonical_digest(views[view_key]["snapshot"]),
             "snapshot": views[view_key]["snapshot"]},
            *[{"kind": "parent_dependency", "name": name, **reference}
              for name, reference in handoff["parent"]["dependencies"].items()]]
        handoff["flow"] = workflow_route(self.state)
        path = self.root / "agent-tasks" / (canonical_digest(target_id)[:16] + ".json")
        atomic_json(path, handoff)
        issued = {"target_id": target_id, "parent_candidate_id": best["candidate_id"],
                  "path": str(path), "sha256": file_digest(path), "view_key": view_key}
        if self.state.get("agent_handoff") != issued:
            self.state["agent_handoff"] = issued
            self._save("agent_handoff_issued", {"target_id": target_id})
        return {"status": "needs_agent", "phase": "optimizing", "target_id": target_id, "agent_task": str(path)}

    @staticmethod
    def _version_identity(candidate):
        return {"source_sha256": candidate["source"]["sha256"], "pool_sha256": candidate["pool_sha256"],
                "guard_sha256": canonical_digest(candidate["guard"]),
                "dependency_content_sha256": canonical_digest({name: ref["sha256"]
                    for name, ref in candidate["dependencies"].items()})}

    def _completed_episode(self, candidate):
        self._verify_candidate(candidate)
        expected = {canonical_digest(config) for config in candidate["pool"]}
        if (candidate.get("policy_complete") is not True or candidate.get("pool_exhausted") is not True
                or set(candidate["trials"]) != expected or not candidate.get("outcome")):
            return False
        if candidate["selection"] is not None and not isinstance(candidate.get("replay"), dict):
            return False
        return all(row["status"] in {"measured", "incorrect", "invalid", "compile_failed", "runtime_error", "timeout", "unsupported"}
                   for row in candidate["trials"].values())

    def _finite_route_exhausted(self, row, route_id):
        versions = row.get("finite_routes", {}).get(route_id)
        if not versions:
            return False
        done = {canonical_digest(self._version_identity(self.state["candidates"][candidate_id]))
                for candidate_id in row["routes"][route_id]["episodes"]
                if self._completed_episode(self.state["candidates"][candidate_id])}
        return all(canonical_digest(version) in done for version in versions)

    def _stop_evidence(self, row):
        if row["pending"] or not row["episodes"]:
            return None
        if not all(self._completed_episode(self.state["candidates"][identity]) for identity in row["episodes"]):
            return None
        if row.get("baseline_goal_met") is True:
            return "baseline_performance_goal_met"
        names = list(dict.fromkeys([*row["planned_routes"], *row["routes"]]))
        if names and all(self._finite_route_exhausted(row, name) if name in row.get("finite_routes", {})
                         else row["routes"][name]["status"] in {"paused", "exhausted"} for name in names):
            return "registered_routes_exhausted_goal_unmet"
        return None

    def _require_freeze_ready(self):
        if self.state.get("experience_publication_queue"):
            raise ValueError("Completed optimization experience must be published before integration")
        for name, row in self.state["targets"].items():
            if not row["closed"] or self._stop_evidence(row) is None:
                raise ValueError(f"Target {name} has no verified stopping evidence")

    def flow(self):
        self._reload()
        return workflow_route(self.state)

    def _experience_repository(self):
        from .experience import ExperienceRepository
        return ExperienceRepository(self.task.get("experience", {}).get("repository", self.root / "experience"))

    def _record_experience(self, target_id, row, candidate):
        if candidate.get("experience_episode"):
            return
        evidence_path = self.root / "episodes" / (candidate["candidate_id"] + ".json")
        atomic_json(evidence_path, candidate)
        reviewed = candidate["review"].get("status") == "passed" and candidate["review"].get("binding") == candidate["review_binding"]
        shared = reviewed and self.task.get("experience", {}).get("sharing", "reviewed") == "reviewed"
        repository = self._experience_repository()
        episode = repository.add_episode({
            "episode_id": canonical_digest([self.task["task_id"], candidate["candidate_id"]]),
            "task_id": self.task["task_id"], "method_id": self.task.get("method_id"),
            "operator_id": self.task["operator_id"], "target_id": target_id,
            "platform_id": canonical_digest(self.state["environment"]), "stage": "O",
            "outcome": candidate["outcome"], "features": row["target"].get("features", {}),
            "mechanism_ids": candidate["mechanism_ids"], "source": candidate["source"],
            "review": candidate["review"], "reviewed": reviewed,
            "visibility": "shared" if shared else "task",
            "evidence": [{"path": str(evidence_path), "sha256": file_digest(evidence_path)}]})
        for card in candidate["mechanism_cards"] if shared else []:
            card = copy.deepcopy(card)
            card.update(reviewed=True, evidence=[episode["episode_id"]], visibility="shared", operator_id=self.task["operator_id"])
            card["revision"] = str(card["revision"]) + ":" + candidate["candidate_id"][:16]
            card["status"] = "validated" if candidate["outcome"] == "accepted" else "negative"
            repository.add_mechanism(card)
        candidate["experience_episode"] = episode["episode_id"]

    def _integrate(self):
        self._require_freeze_ready()
        routes = [{"target_id": target_id, "target": row["target"],
                   "candidate": self._entry(row["best"]["candidate_id"], row["best"]["configuration"]),
                   "configuration": row["best"]["configuration"]} for target_id, row in self.state["targets"].items()]
        first = next(iter(self.state["targets"].values()))
        baseline = self.state["candidates"][first["baseline"]]
        fallback = self._entry(first["baseline"], self.task["baseline"].get("configuration", baseline["pool"][0]))
        result = self._perform("integrate", "integration", routes=routes, fallback=fallback)
        if result.get("status") != "ok" or not isinstance(result.get("candidate"), dict):
            raise ValueError("Integration did not provide an executable unified entry")
        entry_id = self._register_candidate(result["candidate"], "__unified__", base=self.root)
        o_routes = {target: row["best"]["configuration"] for target, row in self.state["targets"].items()}
        self.state["integration"] = {"candidate_id": entry_id, "o_routes": o_routes, "final_routes": {}}
        for target_id, row in self.state["targets"].items():
            original = self.state["candidates"][row["best"]["candidate_id"]]
            self.state["final_searches"][target_id] = {"candidate_id": entry_id,
                "pool": original["pool"], "pool_sha256": original["pool_sha256"], "trials": {}, "selection": None}
        self.state["phase"] = "final_tuning"
        self._save("unified_entry_created")

    def _final_tune(self):
        integration = self.state["integration"]
        for target_id, row in self.state["targets"].items():
            search = self.state["final_searches"][target_id]
            original = self.state["candidates"][row["best"]["candidate_id"]]
            self._verify_candidate(original)
            if search["pool_sha256"] != original["pool_sha256"]:
                raise ValueError("Final tuning cannot change the frozen legal parameter domain")
            if not search.get("policy_complete"):
                self._search_step(search, row["target"], "T_search", integrated_routes=integration["o_routes"])
                return
            if search["selection"] is None:
                raise ValueError(f"Unified entry has no correct T configuration for {target_id}")
            if "replay" not in search:
                routes = {**integration["o_routes"], target_id: search["selection"]}
                result = self._perform("measure", "T_replay", target=row["target"],
                    candidate=self._entry(integration["candidate_id"], {"routes": routes}),
                    reference=self._entry(integration["candidate_id"], {"routes": integration["o_routes"]}))
                paired = self._paired(result)
                if paired is None:
                    raise ValueError(f"Unified entry T confirmation failed for {target_id}")
                search["replay"] = result
                search["paired"] = paired
                integration["final_routes"][target_id] = search["selection"] if paired["lower"] > 1 else integration["o_routes"][target_id]
                search["retained"] = "T" if paired["lower"] > 1 else "O"
                self._save("final_configuration_confirmed", {"target_id": target_id, "retained": search["retained"]})
                return
        preflight = integration.setdefault("preflight", {})
        for target_id, row in self.state["targets"].items():
            if target_id not in preflight:
                result = self._perform("measure", "T_joint", target=row["target"],
                    candidate=self._entry(integration["candidate_id"], {"routes": integration["final_routes"]}))
                if result.get("status") != "ok" or result.get("correct") is not True:
                    raise ValueError(f"Joint unified-entry confirmation failed for {target_id}")
                _samples(result, "samples_us", self.task["measurement"]["pairs"])
                preflight[target_id] = result
                self._save("joint_entry_confirmed", {"target_id": target_id})
                return
        submission = {"task_sha256": self.state["task_sha256"], "environment": self.state["environment"],
                      "entry": self._entry(integration["candidate_id"], {"routes": integration["final_routes"]}),
                      "target_ids": list(self.state["targets"])}
        self.state["submission"] = submission
        self.state["submission_sha256"] = canonical_digest(submission)
        atomic_json(self.root / "submission.json", submission)
        self.state["phase"] = "independent_acceptance"
        self._save("submission_frozen")

    def _accept_final(self):
        submission = self.state["submission"]
        if canonical_digest(submission) != self.state["submission_sha256"]:
            raise ValueError("The final frozen submission changed")
        if read_json(self.root / "submission.json") != submission:
            raise ValueError("The frozen submission artifact changed")
        expected_entry = self._entry(self.state["integration"]["candidate_id"],
                                     {"routes": self.state["integration"]["final_routes"]})
        if expected_entry != submission["entry"]:
            raise ValueError("The frozen unified entry or final configuration changed")
        for target_id, row in self.state["targets"].items():
            if target_id in self.state["A"]:
                continue
            baseline_id = row["baseline"]
            result = self._perform("measure", "A", target=row["target"], candidate=submission["entry"],
                reference=self._entry(baseline_id, self.state["candidates"][baseline_id]["selection"]),
                submission_sha256=self.state["submission_sha256"])
            paired = self._paired(result)
            self.state["A"][target_id] = {"result": result, "correct": paired is not None,
                "paired": paired, "performance_goal_met": paired is not None and paired["lower"] > self.task["optimization"]["speedup_goal"]}
            self._save("independent_target_complete", {"target_id": target_id})
            return
        self.state["phase"] = "complete"
        self.state["ended_at"] = utc_now()
        self.state["overall_wall_s"] = time.time() - self.state["started_epoch"]
        self._save("workflow_complete")
        atomic_json(self.root / "report.json", self.report())

    def advance(self, *, auto_finalize=False):
        with run_lock(self.root / ".controller-owner"):
            self._reload()
            try:
                phase = self.state["phase"]
                if phase == "setup":
                    answer = self._setup()
                elif phase == "optimizing":
                    answer = self._optimize(auto_finalize)
                elif phase == "integrating":
                    answer = self._integrate()
                elif phase == "final_tuning":
                    answer = self._final_tune()
                elif phase == "independent_acceptance":
                    answer = self._accept_final()
                elif phase == "complete":
                    return {"status": "complete", "report": str(self.root / "report.json"),
                            "flow": workflow_route(self.state)}
                else:
                    raise ValueError(f"Unknown workflow phase: {phase}")
                self.state.pop("last_error", None)
                self._save()
                return {**(answer or {"status": "progress", "phase": self.state["phase"]}),
                        "flow": workflow_route(self.state)}
            except ReconciliationRequired as error:
                return {"status": "needs_reconciliation", "phase": self.state["phase"], "reason": str(error),
                        "flow": workflow_route(self.state)}
            except (ValueError, OSError) as error:
                self.state["last_error"] = f"{type(error).__name__}: {error}"
                self._save("workflow_blocked", {"reason": self.state["last_error"]})
                return {"status": "blocked", "phase": self.state["phase"], "reason": self.state["last_error"],
                        "flow": workflow_route(self.state)}

    def run(self, *, auto_finalize=False, progress=None):
        last_report = time.monotonic()
        while True:
            result = self.advance(auto_finalize=auto_finalize)
            if result["status"] != "progress":
                return result
            if progress and time.monotonic() - last_report >= self.task["optimization"]["progress_interval_s"]:
                progress(self.status())
                last_report = time.monotonic()

    def submit_candidate(self, manifest_or_path):
        if isinstance(manifest_or_path, (str, Path)):
            path = Path(manifest_or_path).resolve()
            manifest, base = read_json(path), path.parent
        else:
            manifest, base = copy.deepcopy(manifest_or_path), self.root
        with run_lock(self.root / ".controller-owner"):
            self._reload()
            if self.state["phase"] != "optimizing":
                raise ValueError("Candidates can be submitted only during code optimization")
            target_id = manifest.get("target_id")
            if target_id not in self.state["targets"]:
                raise ValueError("Unknown target")
            row = self.state["targets"][target_id]
            if row["closed"] or row["pending"]:
                raise ValueError("Target is closed or already has a pending candidate")
            if manifest.get("parent_candidate_id") != row["best"]["candidate_id"]:
                raise ValueError("Candidate must identify the current target parent")
            handoff = self.state.get("agent_handoff", {})
            if (handoff.get("target_id") != target_id or handoff.get("parent_candidate_id") != row["best"]["candidate_id"]
                    or handoff.get("view_key") not in self.state.get("experience_views", {})):
                raise ValueError("Advance $kspecflow to issue this target's current experience and parent handoff")
            if not Path(handoff.get("path", "")).is_file() or file_digest(handoff["path"]) != handoff.get("sha256"):
                raise ValueError("The issued agent handoff changed or is missing")
            reviewed = manifest.get("review", {})
            binding = self._review_binding(manifest, base)
            if reviewed.get("status") != "passed" or reviewed.get("binding") != binding:
                raise ValueError("Candidate requires a passed review bound to its actual source, pool, guard and dependencies")
            candidate_id = self._register_candidate(manifest, target_id, base=base)
            candidate = self.state["candidates"][candidate_id]
            versions = row.get("finite_routes", {}).get(candidate["route_id"])
            if versions is not None and self._version_identity(candidate) not in versions:
                del self.state["candidates"][candidate_id]
                raise ValueError("Candidate is outside the predeclared finite route domain")
            row["pending"] = candidate_id
            self.state.pop("agent_handoff", None)
            self._save("candidate_submitted", {"target_id": target_id, "candidate_id": candidate_id})
            return candidate_id

    def inspect_candidate(self, manifest_path):
        """Expose exact source/space/guard identities for the host's review delivery."""
        path = Path(manifest_path).resolve()
        manifest = read_json(path)
        return self._review_binding(manifest, path.parent)

    def _review_binding(self, manifest, base):
        source = _source(manifest["source"], base)
        dependencies = {}
        for name, ref in manifest.get("dependencies", {}).items():
            original = _source(ref, base)
            suffix = Path(original["path"]).suffix
            dependencies[name] = {"path": str(self.root / "sources" / (original["sha256"] + suffix)),
                                  "sha256": original["sha256"]}
        pool = candidate_pool(manifest, seed=self.task["measurement"]["seed"])
        return {"source_sha256": source["sha256"], "pool_sha256": canonical_digest(pool),
                "guard_sha256": canonical_digest(manifest.get("guard", {})),
                "dependency_sha256": canonical_digest(dependencies)}

    def close_target(self, target_id, reason):
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("Closing a target requires an explicit reason")
        with run_lock(self.root / ".controller-owner"):
            self._reload()
            if self.state["phase"] != "optimizing" or target_id not in self.state["targets"]:
                raise ValueError("Target can be closed only during optimization")
            row = self.state["targets"][target_id]
            if row["pending"]:
                raise ValueError("A pending version must finish its evaluation before closing the target")
            stop = self._stop_evidence(row)
            if stop is None:
                raise ValueError("A close reason cannot replace actual optimization and verified stopping evidence")
            row["closed"] = True
            row["close_reason"] = stop
            row["host_close_note"] = reason
            self._save("target_closed", {"target_id": target_id, "reason": reason})

    def freeze(self, reason="host_requested_finalization"):
        with run_lock(self.root / ".controller-owner"):
            self._reload()
            if self.state["phase"] != "optimizing":
                raise ValueError("Freeze is allowed only after baseline setup and code optimization")
            self._require_freeze_ready()
            self.state["phase"] = "integrating"
            self._save("algorithms_frozen", {"reason": reason})

    def status(self):
        self._reload()
        return {"task_id": self.task["task_id"], "phase": self.state["phase"],
                "flow": workflow_route(self.state),
                "registered_targets": len(self.state["targets"]),
                "closed_targets": sum(row["closed"] for row in self.state["targets"].values()),
                "candidate_versions": len(self.state["candidates"]),
                "completed_operations": sum(op["status"] == "done" for op in self.state["operations"].values()),
                "independent_targets": len(self.state["A"]),
                "last_error": self.state.get("last_error"),
                "overall_wall_s": self.state.get("overall_wall_s", time.time() - self.state["started_epoch"])}

    def report(self):
        from .usage import usage_summary
        from .reporting import execution_costs
        targets = {}
        for target_id, row in self.state["targets"].items():
            best_id = row["best"]["candidate_id"] if row["best"] else None
            targets[target_id] = {"target": row["target"], "best": row["best"],
                "specialized": best_id is not None and best_id != row["baseline"],
                "routes": row["routes"], "baseline_goal_met_in_O": row.get("baseline_goal_met"),
                "close_reason": row.get("close_reason"), "candidate_versions": row["episodes"],
                "final_tuning": self.state["final_searches"].get(target_id),
                "independent_acceptance": self.state["A"].get(target_id)}
        operations = list(self.state["operations"].values())
        return {"schema": "ksopt-report-v1", "task_id": self.task["task_id"],
                "operator_id": self.task["operator_id"], "task_sha256": self.state["task_sha256"],
                "environment": self.state["environment"], "workflow_complete": self.state["phase"] == "complete",
                "registered_targets": len(targets), "evaluated_targets": len(self.state["A"]),
                "correct_targets": sum(row["correct"] for row in self.state["A"].values()),
                "performance_goal_targets": sum(row["performance_goal_met"] for row in self.state["A"].values()),
                "overall_wall_s": self.state.get("overall_wall_s", time.time() - self.state["started_epoch"]),
                "recorded_operation_wall_sum_s": sum(op.get("wall_s", 0) for op in operations),
                "token_usage": usage_summary(self.root),
                "execution_costs": execution_costs(self.root, self.state),
                "submission_sha256": self.state.get("submission_sha256"), "targets": targets,
                "operation_costs": [{"request_id": op["request"]["request_id"], "stage": op["request"]["stage"],
                    "status": op["status"], "wall_s": op.get("wall_s"),
                    "costs": op.get("result", {}).get("costs"),
                    "backend_receipt": op.get("result", {}).get("backend_receipt")} for op in operations]}
