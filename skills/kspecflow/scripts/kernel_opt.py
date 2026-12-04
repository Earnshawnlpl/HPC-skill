#!/usr/bin/env python3
"""Command-line entry for the standalone, agent-driven kernel workflow."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from ksopt.common import atomic_json, read_json
from ksopt.controller import Controller


def parser():
    root = argparse.ArgumentParser(description=__doc__)
    commands = root.add_subparsers(dest="command", required=True)
    initialize = commands.add_parser("init", help="Freeze a task and its independent run directory")
    initialize.add_argument("task", help="Task JSON")
    initialize.add_argument("--run-root", required=True)
    for name in ("advance", "run", "resume", "flow", "status", "report", "freeze"):
        command = commands.add_parser(name)
        command.add_argument("--run-root", required=True)
        if name in {"advance", "run", "resume"}:
            command.add_argument("--freeze", action="store_true", help="Finalize once all target routes have closed")
        if name in {"run", "resume"}:
            command.add_argument("--auto", action="store_true", help="Advance until a host-agent action, wait or terminal result")
        if name == "report":
            command.add_argument("--output", help="Optional JSON report destination")
        if name == "freeze":
            command.add_argument("--reason", required=True)
    candidate = commands.add_parser("candidate")
    actions = candidate.add_subparsers(dest="candidate_command", required=True)
    for name in ("submit", "inspect"):
        submit = actions.add_parser(name)
        submit.add_argument("--run-root", required=True)
        submit.add_argument("--proposal", required=True, help="Proposal JSON with parent, source, guard and finite pool")
    target = commands.add_parser("target")
    actions = target.add_subparsers(dest="target_command", required=True)
    close = actions.add_parser("close")
    close.add_argument("--run-root", required=True)
    close.add_argument("--target", required=True)
    close.add_argument("--reason", required=True)
    experience = commands.add_parser("experience")
    actions = experience.add_subparsers(dest="experience_command", required=True)
    search = actions.add_parser("search")
    search.add_argument("--repository", required=True)
    search.add_argument("--query", required=True, help="Query JSON containing operator, features and capabilities")
    search.add_argument("--limit", type=int, default=5)
    search.add_argument("--snapshot", help="Optional frozen snapshot JSON")
    publish = actions.add_parser("publish")
    publish.add_argument("--repository", required=True)
    publish.add_argument("--card", required=True)
    usage = commands.add_parser("usage")
    actions = usage.add_subparsers(dest="usage_command", required=True)
    record = actions.add_parser("record")
    record.add_argument("--run-root", required=True)
    record.add_argument("--record", required=True)
    return root


def emit(value):
    print(json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False), flush=True)


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        if args.command == "experience":
            from ksopt.experience import ExperienceRepository
            repository = ExperienceRepository(args.repository)
            if args.experience_command == "publish":
                result = repository.add_mechanism(read_json(args.card))
            else:
                result = repository.retrieve(read_json(args.query), limit=args.limit,
                    snapshot=read_json(args.snapshot) if args.snapshot else None)
        elif args.command == "usage":
            from ksopt.usage import record_usage
            result = record_usage(args.run_root, read_json(args.record))
        elif args.command == "init":
            result = Controller.initialize(args.task, args.run_root).status()
        else:
            controller = Controller(args.run_root)
            if args.command == "advance":
                result = controller.advance(auto_finalize=args.freeze)
            elif args.command in {"run", "resume"}:
                result = controller.run(auto_finalize=args.freeze, progress=lambda value: emit({"progress": value}))
            elif args.command == "status":
                result = controller.status()
            elif args.command == "flow":
                result = controller.flow()
            elif args.command == "report":
                result = controller.report()
                if args.output:
                    atomic_json(Path(args.output).resolve(), result)
                    result = {"status": "report_saved", "path": str(Path(args.output).resolve())}
            elif args.command == "candidate":
                if args.candidate_command == "inspect":
                    result = {"status": "review_binding", "binding": controller.inspect_candidate(args.proposal)}
                else:
                    result = {"status": "candidate_registered", "candidate_id": controller.submit_candidate(args.proposal)}
            elif args.command == "target":
                controller.close_target(args.target, args.reason)
                result = controller.status()
            elif args.command == "freeze":
                controller.freeze(args.reason)
                result = controller.status()
            else:
                raise ValueError("Unknown command")
        emit(result)
        if isinstance(result, dict) and result.get("status") == "blocked":
            return 2
        if isinstance(result, dict) and result.get("status") == "needs_reconciliation":
            return 3
        return 0
    except (ValueError, OSError, KeyError) as error:
        emit({"status": "error", "error": f"{type(error).__name__}: {error}"})
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
