"""Entry point staged to an SSH target, including its optional Slurm submitter."""

import argparse
from pathlib import Path
import sys

from ksopt.common import atomic_json, read_json
from ksopt.execution import execute_requests


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch", required=True)
    args = parser.parse_args()
    path = Path(args.batch).resolve()
    batch = read_json(path)
    results = execute_requests(batch["task"], path.parent / "run", batch["requests"])
    atomic_json(path.parent / "results" / "transport-result.json", {"results": results})
    return 0


if __name__ == "__main__":
    sys.exit(main())
