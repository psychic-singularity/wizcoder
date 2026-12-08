"""Command-line entry point for multi-file repository tasks."""

import tempfile
from pathlib import Path

from agent import get_llm
from executors import executor_for
from repo_agent import RepoAgent
from workspace import Workspace


def add_project_options(parser):
    parser.add_argument("--project", type=Path, default=Path.cwd())
    parser.add_argument("--requirements", type=Path, help="Named Python packages for the project runner.")


def repo_command(args):
    from main import atomic_write

    task = " ".join(args.task).strip()
    if not task:
        raise ValueError("Provide a repository task.")
    requirements = args.requirements.read_text(encoding="utf-8") if args.requirements else ""
    executor = executor_for(args.executor, allow_network=args.allow_network, image=args.runner_image)
    with tempfile.TemporaryDirectory() as folder:
        workspace = Workspace(args.project, folder)
        agent = RepoAgent(get_llm(), workspace, executor, requirements=requirements)
        outcome = agent.run(task)
        patch = workspace.patch()
        print(outcome["reply"])
        if not patch:
            return int(not outcome["finished"])
        if args.patch:
            atomic_write(args.patch, patch)
            print(f"Saved draft patch to {args.patch}")
        else:
            print(patch.decode("utf-8", errors="replace"), end="")
        if not outcome["verified"]:
            print("The current draft has no passing test run.")
            return 1
        if args.apply:
            workspace.apply(patch)
            print("Applied the verified patch to the checkout.")
        return 0
