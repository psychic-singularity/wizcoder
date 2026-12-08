"""Command-line entry point for multi-file repository tasks."""

import hashlib
import json
import tempfile
from pathlib import Path

from agent import get_llm
from context_budget import ContextBudget
from executors import executor_for
from repo_agent import RepoAgent
from sessions import DEFAULT_STORE, Session
from terminal import run_turn, show_sessions, terminal
from workspace import Workspace, relative_path


def add_project_options(parser):
    parser.add_argument("--project", type=Path)
    parser.add_argument("--context-window", type=int, help="Override the model context window in tokens.")
    parser.add_argument("--lockfile", help="Path in the draft to a hashed Python lock or package-lock.json.")
    parser.add_argument("--requirements", type=Path, help="Named Python packages for the project runner.")
    parser.add_argument("--allow-shell", action="store_true", help="Allow Bash in offline Docker copies of the draft.")
    parser.add_argument("--test-command", help="Operator-supplied verification command for a Docker runner.")
    parser.add_argument("--session", help="Resume a session by ID.")
    parser.add_argument("--sessions-dir", type=Path, default=DEFAULT_STORE)
    parser.add_argument("--list-sessions", action="store_true")


def runner_settings(args):
    requirements = args.requirements.read_text(encoding="utf-8") if args.requirements else ""
    if (args.allow_shell or args.test_command) and args.executor != "docker":
        raise ValueError("--allow-shell and --test-command require the Docker runner.")
    if args.test_command and args.requirements:
        raise ValueError("Use a prebuilt runner image for dependencies with --test-command.")
    lock = relative_path(args.lockfile.replace("\\", "/")) if args.lockfile else None
    if lock and (args.requirements or args.executor != "docker"):
        raise ValueError("--lockfile requires Docker and cannot be combined with --requirements.")
    npm = lock and lock.name == "package-lock.json"
    test_command = args.test_command or ("npm test" if npm else None)
    image = args.runner_image or ("wizcoder-node:latest" if npm else "wizcoder-runner:latest")
    executor = executor_for(
        args.executor, allow_network=args.allow_network, image=image,
        allow_dependency_downloads=bool(args.allow_dependency_downloads), lockfile=lock.as_posix() if lock else None,
    )
    verification_key = hashlib.sha256(json.dumps([
        args.executor, image, args.allow_network, requirements, lock.as_posix() if lock else None,
        test_command,
    ]).encode("utf-8")).hexdigest()
    return executor, requirements, test_command, verification_key


def repo_command(args):
    from main import atomic_write

    if args.list_sessions:
        show_sessions(args.sessions_dir)
        return 0
    executor, requirements, test_command, verification_key = runner_settings(args)
    if args.context_window is not None and args.context_window < 2048:
        raise ValueError("--context-window must be at least 2048 tokens.")
    model = get_llm(repo_mode=True, context_window=args.context_window)
    context = ContextBudget.for_model(model, args.context_window)
    if args.tui:
        with Session.open(args.sessions_dir, project=args.project, session_id=args.session) as session:
            return terminal(
                session, args.sessions_dir, model, executor, requirements,
                allow_shell=args.allow_shell, test_command=test_command, context=context,
                verification_key=verification_key,
            )

    task = " ".join(args.task).strip()
    if not task:
        raise ValueError("Provide a repository task.")
    if args.session or args.save_session:
        with Session.open(args.sessions_dir, project=args.project, session_id=args.session) as session:
            print(f"Session {session.id}")
            outcome = run_turn(
                session, task, model, executor, requirements,
                allow_shell=args.allow_shell, test_command=test_command, context=context,
                verification_key=verification_key,
            )
            return show_result(
                args, outcome, session.patch, lambda: session.publish(verification_key=verification_key), atomic_write,
            )

    with tempfile.TemporaryDirectory() as folder:
        workspace = Workspace(args.project or Path.cwd(), folder)
        agent = RepoAgent(
            model, workspace, executor, requirements=requirements,
            allow_shell=args.allow_shell, test_command=test_command, context=context,
        )
        outcome = agent.run(task)
        patch = workspace.patch()
        return show_result(args, outcome, patch, lambda: workspace.apply(patch), atomic_write)


def show_result(args, outcome, patch, publish, atomic_write):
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
    if not outcome["finished"]:
        print("The agent reached its tool step limit. Review the verified draft before applying it.")
        return 1
    if args.apply:
        publish()
        print("Applied the verified patch to the checkout.")
    return 0
