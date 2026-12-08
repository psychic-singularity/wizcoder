"""WizCoder command-line interface."""

import argparse
import os
import sys
import tempfile
from pathlib import Path

from agent import build_graph, iteration_limit
from executors import executor_for


def atomic_write(path, content):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete=False,
    ) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(content)
        except BaseException:
            stream.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def generate(args):
    task = " ".join(args.task).strip() or input("Enter your coding task: ").strip()
    if not task:
        raise ValueError("No task provided.")
    acceptance_tests = args.tests.read_text(encoding="utf-8") if args.tests else ""
    if args.tests and not acceptance_tests.strip():
        raise ValueError("The acceptance test file is empty.")
    limit = iteration_limit()
    result = build_graph().invoke({
        "task": task, "code": "", "test_code": "", "requirements": "",
        "execution_logs": "", "is_passed": False, "iteration": 0, "needs_network": False,
        "max_iterations": limit, "executor_mode": args.executor, "allow_network": args.allow_network,
        "runner_image": args.runner_image, "acceptance_tests": acceptance_tests,
    }, config={"recursion_limit": 2 * limit + 2})
    if not result["is_passed"]:
        print(f"Verification failed after {result['iteration']} attempt(s).", file=sys.stderr)
        return 1
    atomic_write(args.output, result["code"])
    print(f"Verified and saved {args.output} after {result['iteration']} attempt(s).")
    return 0


def add_runner_options(parser):
    parser.add_argument("--executor", choices=("docker", "local"),
                        default=os.getenv("WIZCODER_EXECUTOR", "docker"),
                        help="Only select local for code you trust. Host network access is unrestricted.")
    parser.add_argument("--allow-network", action="store_true",
                        help="Enable network access and dependency downloads in Docker.")
    parser.add_argument("--runner-image", default="wizcoder-runner:latest")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    add_runner_options(parser)
    parser.add_argument("--output", type=Path, default=Path("output.py"))
    parser.add_argument("--tests", type=Path, help="Existing acceptance tests that must pass.")
    parser.add_argument("task", nargs="*")
    args = parser.parse_args(argv)
    try:
        executor_for(args.executor)  # Validate configuration before invoking the provider.
        return generate(args)
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
