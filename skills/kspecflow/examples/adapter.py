"""JSON protocol adapter for the two real portable kernel examples."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import time
import traceback

from example_runtime import integrate, measure, probe


def execute(request):
    if request.get("schema") != "ksopt-adapter-request-v1":
        raise ValueError("unsupported adapter request schema")
    if not Path(request["run_root"]).is_absolute():
        raise ValueError("run_root must be an explicit absolute path")
    action = request["action"]
    handlers = {"probe": probe, "measure": measure, "integrate": integrate}
    if action not in handlers:
        raise ValueError(f"unsupported example action {action!r}")
    result = handlers[action](request)
    result["schema"] = "ksopt-adapter-result-v1"
    result["request_id"] = request["request_id"]
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    request = json.loads(Path(args.request).read_text(encoding="utf-8"))
    started = time.perf_counter()
    try:
        result = execute(request)
    except Exception as error:
        if isinstance(error, subprocess.TimeoutExpired):
            status = "timeout"
        elif isinstance(error, ValueError):
            status = "invalid"
        elif "compiler unavailable" in str(error):
            status = "unsupported"
        elif "compilation failed" in str(error):
            status = "compile_failed"
        else:
            status = "runtime_error"
        result = {"schema": "ksopt-adapter-result-v1", "request_id": request.get("request_id"),
                  "status": status, "error_type": type(error).__name__,
                  "message": str(error), "traceback": traceback.format_exc()}
    result["adapter_elapsed_s"] = time.perf_counter()-started
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_suffix(output.suffix + ".tmp")
    temporary.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    temporary.replace(output)
    return 0 if result["status"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
