"""Portable executable example support, separate from the generic controller."""
from __future__ import annotations

from array import array
import ctypes
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import platform as host_platform
import random
import shutil
import subprocess
import sys
import time


EXAMPLES = Path(__file__).resolve().parent
OPERATORS = {"grouped_gemm", "segmented_reduction"}


def digest(value):
    content = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return hashlib.sha256(content).hexdigest()


def file_digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def backend_name(platform):
    name = platform.get("backend", platform.get("kind", "cpu"))
    if name not in {"cpu", "cuda", "hip"}:
        raise ValueError(f"Example backend must be cpu, cuda or hip, got {name!r}")
    return name


def resolve_source(reference):
    if isinstance(reference, str):
        reference = {"path": reference}
    path = Path(reference["path"]).resolve(strict=True)
    if reference.get("sha256") and file_digest(path) != reference["sha256"]:
        raise ValueError("source digest mismatch")
    return path


def structure(target, operator):
    shape = target.get("shape", {})
    values = target.get("structure", {})
    offsets = values.get("offsets", values.get("m_indptr"))
    if offsets is None and "lengths" in values:
        offsets = [0]
        for length in values["lengths"]:
            if type(length) is not int or length < 0:
                raise ValueError("segment lengths must be nonnegative integers")
            offsets.append(offsets[-1] + length)
    if not isinstance(offsets, list) or len(offsets) < 2 or offsets[0] != 0:
        raise ValueError("nonempty grouped offsets starting at zero are required")
    if any(type(x) is not int or x < 0 for x in offsets):
        raise ValueError("offsets must be nonnegative integers")
    if any(lo > hi for lo, hi in zip(offsets, offsets[1:])):
        raise ValueError("offsets must be nondecreasing")
    n = shape.get("n", shape.get("N", values.get("n", 1)))
    k = shape.get("k", shape.get("K", values.get("k", 1)))
    if operator == "segmented_reduction":
        n = k = 1
    if type(n) is not int or type(k) is not int or n < 1 or k < 1:
        raise ValueError("N and K must be positive integers")
    total = offsets[-1]
    groups = len(offsets) - 1
    sizes = [total * k, groups * n * k, total * n, groups]
    if max(sizes) > 2**31 - 1:
        raise ValueError("example adapter uses signed 32-bit dimensions")
    return offsets, n, k


def structure_key(target, operator):
    offsets, n, k = structure(target, operator)
    return digest({"operator": operator, "offsets": offsets, "n": n, "k": k})


def create_arrays(target, operator, seed):
    offsets, n, k = structure(target, operator)
    total = offsets[-1]
    rng = random.Random(seed)
    # Converting before reference evaluation makes the oracle use the exact
    # float32 input values, with a separate double-precision accumulation.
    a = array("f", (rng.uniform(-0.5, 0.5) for _ in range(total * k)))
    b = array("f", (rng.uniform(-0.5, 0.5) for _ in range((len(offsets)-1)*n*k))) if operator == "grouped_gemm" else array("f")
    if operator == "grouped_gemm":
        expected = []
        for expert, (lo, hi) in enumerate(zip(offsets, offsets[1:])):
            for row in range(lo, hi):
                for column in range(n):
                    expected.append(math.fsum(float(a[row*k+i]) * float(b[(expert*n+column)*k+i]) for i in range(k)))
    else:
        expected = [math.fsum(float(a[i]) for i in range(lo, hi)) for lo, hi in zip(offsets, offsets[1:])]
    identity = hashlib.sha256(a.tobytes() + b.tobytes() + json.dumps(offsets).encode()).hexdigest()
    return {"a": a, "b": b, "offsets": offsets, "n": n, "k": k, "expected": expected, "sha256": identity}


def compile_library(source, backend, run_root, platform, *, runtime_reference=None):
    source = Path(source).resolve(strict=True)
    if source.suffix not in {".cpp", ".cc", ".cu", ".hip"}:
        raise ValueError("compiled example candidate must be C++/CUDA/HIP source")
    compiler = platform.get("compiler") or {"cpu": "g++", "cuda": "nvcc", "hip": "hipcc"}[backend]
    resolved = shutil.which(compiler) if not Path(compiler).is_absolute() else compiler
    if not resolved:
        raise RuntimeError(f"backend compiler unavailable: {compiler}")
    version = subprocess.run([resolved, "--version"], capture_output=True, text=True, timeout=20, check=True)
    shared = resolve_source(runtime_reference) if runtime_reference else EXAMPLES / "portable.hpp"
    dependency_bytes = shared.read_bytes()
    identity = digest({"source": file_digest(source), "runtime": hashlib.sha256(dependency_bytes).hexdigest(),
                       "backend": backend, "compiler": resolved, "version": version.stdout + version.stderr,
                       "flags": platform.get("compile_flags", [])})
    cache = Path(run_root).resolve() / "adapter-cache" / identity
    cache.mkdir(parents=True, exist_ok=True)
    include_header = cache / "portable.hpp"
    if include_header.exists():
        if include_header.read_bytes() != dependency_bytes:
            raise ValueError("cached portable runtime differs from the declared dependency")
    else:
        include_header.write_bytes(dependency_bytes)
    compiled_source = cache / ("candidate_source" + source.suffix)
    source_bytes = source.read_bytes()
    if compiled_source.exists():
        if compiled_source.read_bytes() != source_bytes:
            raise ValueError("cached source differs from the declared implementation")
    else:
        compiled_source.write_bytes(source_bytes)
    suffix = ".dll" if os.name == "nt" else ".so"
    binary = cache / ("kernel" + suffix)
    if binary.exists():
        return binary, identity
    flags = platform.get("compile_flags", [])
    if not isinstance(flags, list) or any(not isinstance(x, str) for x in flags):
        raise ValueError("compile_flags must be an argv list")
    common = ["-std=c++17", "-O3", "-I", str(cache), "-shared"]
    if backend == "cuda":
        command = [resolved, *common, "-DKS_CUDA", "-x", "cu", str(compiled_source), "-o", str(binary)]
        if os.name != "nt":
            command += ["-Xcompiler", "-fPIC"]
    elif backend == "hip":
        command = [resolved, *common, "-DKS_HIP", "-x", "hip", str(compiled_source), "-o", str(binary)]
        if os.name != "nt":
            command += ["-fPIC"]
    else:
        command = [resolved, *common, str(compiled_source), "-o", str(binary)]
        if os.name != "nt":
            command += ["-fPIC"]
        else:
            command += ["-static-libgcc", "-static-libstdc++"]
    command += flags
    started = time.perf_counter()
    result = subprocess.run(command, text=True, capture_output=True, timeout=platform.get("compile_timeout_s", 300))
    receipt = {"command": command, "compiler_version": version.stdout + version.stderr,
               "returncode": result.returncode, "stdout": result.stdout, "stderr": result.stderr,
               "elapsed_s": time.perf_counter()-started, "backend": backend, "source_sha256": file_digest(source)}
    (cache / "build.json").write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    if result.returncode or not binary.exists():
        raise RuntimeError("candidate compilation failed: " + result.stderr[-5000:])
    return binary, identity


class CompiledRunner:
    def __init__(self, candidate, request, arrays):
        self.candidate = candidate
        self.configuration = candidate.get("configuration", {})
        self.operator = request["operator_id"]
        self.backend = backend_name(request["platform"])
        runtime_ref = candidate.get("dependencies", {}).get("portable_runtime")
        source = resolve_source(candidate["source"])
        binary, self.build_id = compile_library(source, self.backend, request["run_root"], request["platform"],
                                               runtime_reference=runtime_ref)
        self.library = ctypes.CDLL(str(binary))
        lib = self.library
        fp = ctypes.POINTER(ctypes.c_float)
        ip = ctypes.POINTER(ctypes.c_int64)
        lib.ks_last_error.restype = ctypes.c_char_p
        lib.ks_device.restype = ctypes.c_char_p
        lib.ks_parameters.restype = ctypes.c_char_p
        parameters = set(lib.ks_parameters().decode().split(","))
        if set(self.configuration) != parameters:
            raise ValueError(f"native configuration keys must be exactly {sorted(parameters)}")
        lib.ks_create.argtypes = [fp, fp, ip, *([ctypes.c_int] * 5)]
        lib.ks_create.restype = ctypes.c_void_p
        lib.ks_run.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
        lib.ks_run.restype = ctypes.c_int
        lib.ks_copy_output.argtypes = [ctypes.c_void_p, fp]
        lib.ks_copy_output.restype = ctypes.c_int
        lib.ks_destroy.argtypes = [ctypes.c_void_p]
        self.a = (ctypes.c_float * max(1, len(arrays["a"])))()
        self.b = (ctypes.c_float * max(1, len(arrays["b"])))()
        for i, value in enumerate(arrays["a"]): self.a[i] = value
        for i, value in enumerate(arrays["b"]): self.b[i] = value
        offsets = arrays["offsets"]
        self.offsets = (ctypes.c_int64 * len(offsets))(*offsets)
        self.output = (ctypes.c_float * max(1, len(arrays["expected"])))()
        self.output_size = len(arrays["expected"])
        self.handle = lib.ks_create(self.a, self.b, self.offsets, len(offsets)-1, offsets[-1],
                                    arrays["n"], arrays["k"], int(self.operator == "segmented_reduction"))
        if not self.handle:
            self._raise_error()
        device = lib.ks_device()
        if not device:
            self.close()
            self._raise_error()
        self.device = device.decode()
        self._input_bytes = bytes(self.a) + bytes(self.b) + bytes(self.offsets)

    def _raise_error(self):
        raise RuntimeError((self.library.ks_last_error() or b"native runner failed").decode())

    def run(self):
        config = self.configuration
        if self.operator == "grouped_gemm":
            knob0 = config.get("tile", config.get("block_size", 128))
            knob1 = 1
        else:
            knob0 = config.get("block_size", 128)
            knob1 = config.get("items_per_thread", 1)
        if type(knob0) is not int or type(knob1) is not int:
            raise ValueError("example integer knobs cannot be booleans or strings")
        if self.library.ks_run(self.handle, knob0, knob1):
            self._raise_error()

    def output_values(self):
        if self.library.ks_copy_output(self.handle, self.output):
            self._raise_error()
        return list(self.output)[:self.output_size]

    def inputs_unchanged(self):
        return self._input_bytes == bytes(self.a) + bytes(self.b) + bytes(self.offsets)

    def close(self):
        if getattr(self, "handle", None):
            self.library.ks_destroy(self.handle)
            self.handle = None


class UnifiedRunner:
    def __init__(self, manifest, candidate, request, arrays):
        manifest = rebind_manifest(manifest, candidate)
        self.arrays = arrays
        self.operator = request["operator_id"]
        offsets, n, k = structure(request["target"], self.operator)
        self.key = (self.operator, n, k, tuple(offsets))
        self.configuration = candidate.get("configuration", {}).get("routes", {})
        self.routes = {}
        for row in manifest["routes"]:
            offsets, n, k = structure(row["target"], self.operator)
            key = (self.operator, n, k, tuple(offsets))
            if key in self.routes:
                raise ValueError("overlapping exact structural guards in unified entry")
            branch = dict(row["candidate"])
            branch["configuration"] = self.configuration.get(row["target_id"], row["configuration"])
            self.routes[key] = (row["target_id"], branch)
        if self.key not in self.routes:
            branch = manifest.get("fallback")
            if not branch:
                raise ValueError("unified entry has no legal fallback")
            self.selected_id = "fallback"
        else:
            self.selected_id, branch = self.routes[self.key]
        self.child = CompiledRunner(branch, request, arrays)
        self.device = self.child.device
        self.build_id = self.child.build_id

    def run(self):
        # The actual input structure is rechecked in the timed full entry.
        observed = (self.operator, self.arrays["n"], self.arrays["k"], tuple(self.arrays["offsets"]))
        if observed != self.key:
            raise ValueError("input structure changed after preparation")
        if self.selected_id != "fallback":
            target_id, _ = self.routes[observed]
            if target_id != self.selected_id:
                raise ValueError("unified dispatch selected a different branch")
        self.child.run()

    def output_values(self): return self.child.output_values()
    def inputs_unchanged(self): return self.child.inputs_unchanged()
    def close(self): self.child.close()


def build_runner(candidate, request, arrays):
    source = resolve_source(candidate["source"])
    if source.suffix == ".py":
        for reference in candidate.get("dependencies", {}).values():
            resolve_source(reference)
        runtime = candidate.get("dependencies", {}).get("example_runtime")
        if runtime is None or runtime.get("sha256") != file_digest(__file__):
            raise ValueError("loaded example_runtime differs from the integrated dependency")
        module_name = "ksopt_unified_" + file_digest(source)
        specification = importlib.util.spec_from_file_location(module_name, source)
        module = importlib.util.module_from_spec(specification)
        specification.loader.exec_module(module)
        return module.create(candidate, request, arrays)
    if source.suffix == ".json":
        manifest = json.loads(source.read_text(encoding="utf-8"))
        if manifest.get("schema") != "ksopt-example-unified-entry-v1":
            raise ValueError("unrecognized unified source manifest")
        return UnifiedRunner(manifest, candidate, request, arrays)
    return CompiledRunner(candidate, request, arrays)


def rebind_manifest(manifest, candidate):
    """Resolve nested source references from the frozen outer dependency closure."""
    available = {}
    for reference in candidate.get("dependencies", {}).values():
        path = resolve_source(reference)
        available.setdefault(file_digest(path), {"path": str(path), "sha256": file_digest(path)})

    def relocated(value):
        if isinstance(value, dict):
            if {"path", "sha256"} <= set(value):
                replacement = available.get(value["sha256"])
                if replacement is None:
                    raise ValueError("unified manifest references an undeclared artifact")
                return {**value, **replacement}
            return {key: relocated(item) for key, item in value.items()}
        if isinstance(value, list):
            return [relocated(item) for item in value]
        return value

    return relocated(manifest)


def check_output(values, expected, contract):
    tolerance = contract.get("tolerance", contract.get("tolerances", {}))
    if "output" in tolerance: tolerance = tolerance["output"]
    rtol = float(tolerance.get("rtol", 1e-4))
    atol = float(tolerance.get("atol", 1e-4))
    if len(values) != len(expected):
        return False, {"reason": "output shape mismatch"}
    errors = [abs(float(x)-y) for x,y in zip(values, expected)]
    ok = all(math.isfinite(float(x)) and abs(float(x)-y) <= atol+rtol*abs(y) for x,y in zip(values, expected))
    finite_errors = [value for value in errors if math.isfinite(value)]
    nonfinite = sum(not math.isfinite(float(value)) for value in values)
    return ok, {"max_abs_error": max(finite_errors, default=0.0) if not nonfinite else None,
                "nonfinite_outputs": nonfinite, "rtol": rtol, "atol": atol}


def measure(request):
    operator = request["operator_id"]
    if operator not in OPERATORS:
        raise ValueError("example adapter handles grouped_gemm and segmented_reduction")
    if request.get("contract", {}).get("dtype", "float32") != "float32":
        raise ValueError("portable examples implement the float32 contract only")
    settings = request.get("measurement", {})
    pairs = settings.get("pairs", 30)
    warmup = settings.get("warmup", 10)
    if type(pairs) is not int or pairs < 1 or type(warmup) is not int or warmup < 0:
        raise ValueError("positive pair count and nonnegative warmup count are required")
    seed_material = [request["task_id"], request["target"]["id"], request.get("stage", "O_search"),
                     request.get("input_seed", settings.get("seed", 7))]
    seed = int(digest(seed_material)[:16], 16)
    arrays = create_arrays(request["target"], operator, seed)
    candidate = reference = baseline = None
    try:
        candidate = build_runner(request["candidate"], request, arrays)
        reference_spec = request.get("reference", request.get("baseline"))
        if reference_spec is None:
            raise ValueError("a primary baseline or explicit reference implementation is required")
        reference = build_runner(reference_spec, request, arrays)
        baseline_spec = request.get("baseline", reference_spec)
        baseline = reference if digest(baseline_spec) == digest(reference_spec) else build_runner(baseline_spec, request, arrays)
        if candidate.device != reference.device or candidate.device != baseline.device:
            raise ValueError("paired candidate and reference are on different devices")
        candidate.run()
        reference.run()
        if baseline is not reference:
            baseline.run()
        correct, error = check_output(candidate.output_values(), arrays["expected"], request.get("contract", {}))
        reference_correct, ref_error = check_output(reference.output_values(), arrays["expected"], request.get("contract", {}))
        baseline_correct, baseline_error = check_output(baseline.output_values(), arrays["expected"], request.get("contract", {}))
        if not correct or not reference_correct or not baseline_correct:
            return {"status": "ok", "correct": correct, "reference_correct": reference_correct,
                    "baseline_correct": baseline_correct, "samples_us": [], "reference_samples_us": [], "baseline_samples_us": [],
                    "errors": {"candidate": error, "reference": ref_error, "baseline": baseline_error},
                    "execution": {"device_id": candidate.device, "backend": backend_name(request["platform"]),
                                  "host": host_platform.node()}}
        for _ in range(warmup):
            candidate.run()
            reference.run()
            if baseline is not reference:
                baseline.run()
        rng = random.Random(seed ^ 0x5EED)
        samples = []
        ref_samples = []
        baseline_samples = []
        orders = []
        for _ in range(pairs):
            order = ["candidate", "reference"]
            if baseline is not reference:
                order.append("baseline")
            rng.shuffle(order)
            values = {}
            for name in order:
                runner = {"candidate": candidate, "reference": reference, "baseline": baseline}[name]
                start = time.perf_counter_ns()
                runner.run()
                values[name] = (time.perf_counter_ns()-start)/1000.0
            samples.append(values["candidate"])
            ref_samples.append(values["reference"])
            baseline_samples.append(values.get("baseline", values["reference"]))
            orders.append(order)
        correct_after, after_error = check_output(candidate.output_values(), arrays["expected"], request.get("contract", {}))
        ref_after, ref_after_error = check_output(reference.output_values(), arrays["expected"], request.get("contract", {}))
        baseline_after, baseline_after_error = check_output(baseline.output_values(), arrays["expected"], request.get("contract", {}))
        unchanged = candidate.inputs_unchanged() and reference.inputs_unchanged() and baseline.inputs_unchanged()
        return {"status": "ok", "correct": correct and correct_after and unchanged,
                "reference_correct": reference_correct and ref_after and unchanged,
                "baseline_correct": baseline_correct and baseline_after and unchanged,
                "samples_us": samples, "reference_samples_us": ref_samples, "baseline_samples_us": baseline_samples, "pair_order": orders,
                "errors": {"candidate": after_error, "reference": ref_after_error, "baseline": baseline_after_error, "inputs_unchanged": unchanged},
                "instance_sha256": arrays["sha256"], "execution": {
                    "device_id": candidate.device, "backend": backend_name(request["platform"]),
                    "timing_scope": "preloaded-inputs-output-allocation-dispatch-launch-sync",
                    "input_preparation_in_timing": False, "output_readback_in_timing": False,
                    "output_allocation_in_timing": True, "independent_reference": "python-float64-math.fsum",
                    "candidate_build": candidate.build_id, "reference_build": reference.build_id,
                    "selected_route": getattr(candidate, "selected_id", "direct"),
                    "host": host_platform.node(),
                    "visible_devices": {key: os.environ.get(key) for key in ("CUDA_VISIBLE_DEVICES", "HIP_VISIBLE_DEVICES", "ROCR_VISIBLE_DEVICES")},
                    "pid": os.getpid(), "slurm_job_id": os.environ.get("SLURM_JOB_ID")}}
    finally:
        if candidate: candidate.close()
        if reference: reference.close()
        if baseline and baseline is not reference: baseline.close()


def integrate(request):
    operator = request["operator_id"]
    routes = request["routes"]
    seen = set()
    frozen = []
    dependencies = {}

    def implementation(candidate, prefix):
        if candidate is None:
            return None
        result = dict(candidate)
        for name, reference in [("source", candidate["source"]),
                                *[("dependency_"+name, value) for name, value in candidate.get("dependencies", {}).items()]]:
            path = resolve_source(reference)
            bound = {"path": str(path), "sha256": file_digest(path)}
            dependencies[prefix + "_" + name] = bound
            if name == "source":
                result["source"] = bound
            else:
                result.setdefault("dependencies", {})
                result["dependencies"] = {**result["dependencies"], name.removeprefix("dependency_"): bound}
        return result

    for row in routes:
        key = structure_key(row["target"], operator)
        if key in seen:
            raise ValueError("duplicate structural guards cannot be integrated")
        seen.add(key)
        branch = implementation(row["candidate"], "branch_"+str(len(frozen)))
        frozen.append({"target_id": row["target_id"], "target": row["target"],
                       "candidate": branch, "configuration": row["configuration"]})
    manifest = {"schema": "ksopt-example-unified-entry-v1", "operator_id": operator,
                "routes": frozen, "fallback": implementation(request.get("fallback"), "fallback")}
    directory = Path(request["run_root"]).resolve() / "integrations" / digest(manifest)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "unified-entry.json"
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    callable_path = directory / "unified_entry.py"
    callable_path.write_text(
        '"""Unified complete callable for frozen grouped structures."""\n'
        'import json\nfrom pathlib import Path\nfrom example_runtime import UnifiedRunner\n'
        'def create(candidate, request, arrays):\n'
        '    manifest = json.loads(Path(candidate["dependencies"]["route_manifest"]["path"]).read_text(encoding="utf-8"))\n'
        '    return UnifiedRunner(manifest, candidate, request, arrays)\n'
        'def run(prepared):\n    prepared.run()\n', encoding="utf-8")
    return {"status": "ok", "candidate": {"source": {"path": str(callable_path), "sha256": file_digest(callable_path)},
            "entry_point": "run", "dependencies": {
                **dependencies,
                "route_manifest": {"path": str(path), "sha256": file_digest(path)},
                "example_runtime": {"path": str(Path(__file__).resolve()), "sha256": file_digest(__file__)},
                "portable_runtime": {"path": str(EXAMPLES / "portable.hpp"), "sha256": file_digest(EXAMPLES / "portable.hpp")}},
            "guard": {"kind": "exact-structure", "fallback": bool(request.get("fallback"))}},
            "routes": [{"target_id": row["target_id"], "configuration": row["configuration"]} for row in frozen],
            "callable": {"path": str(callable_path), "entry_point": "run"}}


def probe(request):
    backend = backend_name(request["platform"])
    source = EXAMPLES / "segmented_reduction_baseline.cpp"
    binary, build_id = compile_library(source, backend, request["run_root"], request["platform"])
    library = ctypes.CDLL(str(binary))
    library.ks_device.restype = ctypes.c_char_p
    library.ks_last_error.restype = ctypes.c_char_p
    device = library.ks_device()
    if not device:
        raise RuntimeError((library.ks_last_error() or b"device probe failed").decode())
    return {"status": "ok", "environment": {"backend": backend, "device_id": device.decode(),
            "cpu_architecture": host_platform.machine(), "host": host_platform.node(), "python": sys.version,
            "build_id": build_id, "slurm_job_id": os.environ.get("SLURM_JOB_ID"),
            "adapter_sha256": file_digest(EXAMPLES / "adapter.py"),
            "runtime_sha256": file_digest(__file__)},
            "capabilities": {"operators": sorted(OPERATORS), "dtype": ["float32"],
                             "real_device_probe": backend != "cpu", "compiler_verified": True}}
