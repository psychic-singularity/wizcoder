"""WizCoder command-line interface."""

import argparse
import os
import sys
import tempfile
from pathlib import Path

from agent import build_graph, iteration_limit
from artifacts import export_bundle, validate_artifact_paths
from executors import executor_for


def atomic_write(path, content):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, str):
        content = content.encode("utf-8")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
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
    if args.artifact and not args.bundle:
        raise ValueError("--artifact requires --bundle.")
    if args.bundle and args.bundle.exists():
        raise ValueError(f"Bundle destination already exists: {args.bundle}")
    artifacts = validate_artifact_paths(args.artifact)
    limit = iteration_limit()
    result = build_graph().invoke({
        "task": task, "code": "", "test_code": "", "requirements": "",
        "execution_logs": "", "is_passed": False, "iteration": 0, "needs_network": False,
        "max_iterations": limit, "executor_mode": args.executor, "allow_network": args.allow_network,
        "allow_dependency_downloads": args.allow_dependency_downloads is not False,
        "runner_image": args.runner_image or "", "acceptance_tests": acceptance_tests, "artifact_paths": artifacts,
    }, config={"recursion_limit": 2 * limit + 2})
    if args.bundle:
        export_bundle(args.bundle, result)
        print(f"Run bundle saved to {args.bundle}.")
    if not result["is_passed"]:
        print(f"Verification failed after {result['iteration']} attempt(s).", file=sys.stderr)
        return 1
    atomic_write(args.output, result["code"])
    print(f"Verified and saved {args.output} after {result['iteration']} attempt(s).")
    return 0


def add_runner_options(parser, *, repo_mode=False):
    parser.add_argument("--executor", choices=("docker", "local"),
                        default=None if repo_mode else os.getenv("WIZCODER_EXECUTOR", "docker"),
                        help="Only select local for code you trust. Host network access is unrestricted.")
    parser.add_argument("--allow-network", action="store_true",
                        help="Enable network access for Docker verification.")
    dependency_flags = parser.add_mutually_exclusive_group()
    dependency_flags.add_argument("--allow-dependency-downloads", action="store_true",
                                  help="Allow package downloads (the default for Docker).")
    dependency_flags.add_argument("--offline-dependencies", action="store_false", dest="allow_dependency_downloads",
                                  help="Use only installed or cached dependencies.")
    parser.set_defaults(allow_dependency_downloads=None)
    parser.add_argument("--runner-image")


def main(argv=None):
    from repo_cli import add_project_options, repo_command

    tokens = list(sys.argv[1:] if argv is None else argv)
    if not tokens and sys.stdin.isatty() and sys.stdout.isatty():
        tokens = ["tui"]
    mode = tokens[0] if tokens and tokens[0] in {"repo", "tui"} else "generate"
    repo_mode = mode != "generate"
    if repo_mode:
        tokens.pop(0)
    parser = argparse.ArgumentParser(
        description="Work across an existing Git checkout." if repo_mode else __doc__,
        prog=f"wizcoder {mode}" if repo_mode else "wizcoder",
        epilog=None if repo_mode else "Use 'wizcoder repo --help' or 'wizcoder tui --help' for repository tasks.",
    )
    add_runner_options(parser, repo_mode=repo_mode)
    if repo_mode:
        add_project_options(parser)
        parser.set_defaults(tui=mode == "tui")
        if mode == "tui":
            parser.add_argument("--classic", action="store_true", help="Use the line-oriented session console.")
        if mode == "repo":
            parser.add_argument("--patch", type=Path, help="Save the proposed diff.")
            parser.add_argument("--apply", action="store_true", help="Apply the verified diff to the checkout.")
            parser.add_argument("--save-session", action="store_true", help="Save the run as a new session.")
    else:
        parser.add_argument("--output", type=Path, default=Path("output.py"))
        parser.add_argument("--bundle", type=Path, help="Save code, tests, logs and requested files in a new directory.")
        parser.add_argument("--artifact", action="append", default=[], help="Expected artifact path, relative to the test workspace.")
        parser.add_argument("--tests", type=Path, help="Existing acceptance tests that must pass.")
    if mode != "tui":
        parser.add_argument("task", nargs="*")
    args = parser.parse_args(tokens)
    try:
        if mode == "tui" and not (args.classic or args.list_sessions):
            from tui_dashboard import WizCoderApp

            WizCoderApp(args).run()
            return 0
        if not repo_mode:
            executor_for(args.executor)  # Validate configuration before invoking the provider.
        return repo_command(args) if repo_mode else generate(args)
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
