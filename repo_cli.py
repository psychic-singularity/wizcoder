"""Command-line entry point for multi-file repository tasks."""

import tempfile
from pathlib import Path

from agent import get_llm
from executors import executor_for
from repo_agent import RepoAgent
from sessions import DEFAULT_STORE, Session
from terminal import run_turn, show_sessions, terminal
from workspace import Workspace


def add_project_options(parser):
    parser.add_argument("--project", type=Path)
    parser.add_argument("--requirements", type=Path, help="Named Python packages for the project runner.")
    parser.add_argument("--allow-shell", action="store_true", help="Allow Bash in offline Docker copies of the draft.")
    parser.add_argument("--session", help="Resume a session by ID.")
    parser.add_argument("--sessions-dir", type=Path, default=DEFAULT_STORE)
    parser.add_argument("--list-sessions", action="store_true")


def repo_command(args):
    from main import atomic_write

    if args.list_sessions:
        show_sessions(args.sessions_dir)
        return 0
    requirements = args.requirements.read_text(encoding="utf-8") if args.requirements else ""
    if args.allow_shell and args.executor != "docker":
        raise ValueError("--allow-shell requires the Docker runner.")
    executor = executor_for(args.executor, allow_network=args.allow_network, image=args.runner_image)
    if args.tui:
        with Session.open(args.sessions_dir, project=args.project, session_id=args.session) as session:
            return terminal(session, args.sessions_dir, get_llm(), executor, requirements, allow_shell=args.allow_shell)

    task = " ".join(args.task).strip()
    if not task:
        raise ValueError("Provide a repository task.")
    if args.session or args.save_session:
        with Session.open(args.sessions_dir, project=args.project, session_id=args.session) as session:
            print(f"Session {session.id}")
            outcome = run_turn(session, task, get_llm(), executor, requirements, allow_shell=args.allow_shell)
            return show_result(args, outcome, session.patch, session.publish, atomic_write)

    with tempfile.TemporaryDirectory() as folder:
        workspace = Workspace(args.project or Path.cwd(), folder)
        agent = RepoAgent(get_llm(), workspace, executor, requirements=requirements, allow_shell=args.allow_shell)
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
    if args.apply:
        publish()
        print("Applied the verified patch to the checkout.")
    return 0
