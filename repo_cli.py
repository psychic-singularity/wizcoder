"""Command-line entry point for multi-file repository tasks."""

import hashlib
import json
import tempfile
from pathlib import Path

from agent import get_llm
from context_budget import ContextBudget
from dependencies import NODE_RUNNER, PYTHON_RUNNER, dependency_inputs
from executors import executor_for
from project_setup import project_options, project_root
from repo_agent import RepoAgent
from sessions import DEFAULT_STORE, Session
from terminal import run_turn, show_sessions, terminal
from workspace import Workspace, relative_path


def add_project_options(parser):
    parser.add_argument("--project", type=Path)
    parser.add_argument("--working-directory", help="Project directory relative to the Git root.")
    parser.add_argument("--context-window", type=int, help="Override the model context window in tokens.")
    parser.add_argument("--lockfile", help="Path in the draft to a hashed Python lock or package-lock.json.")
    parser.add_argument("--requirements", type=Path, help="Named Python packages for the project runner.")
    parser.add_argument("--allow-shell", action="store_true", help="Allow Bash in offline Docker copies of the draft.")
    parser.add_argument("--test-command", help="Operator-supplied verification command for a Docker runner.")
    parser.add_argument("--include-untracked", action="append", default=[],
                        help="Include a selected untracked, unignored file in a new draft. Repeat for each file.")
    parser.add_argument("--session", help="Resume a session by ID.")
    parser.add_argument("--sessions-dir", type=Path, default=DEFAULT_STORE)
    parser.add_argument("--list-sessions", action="store_true")


def runner_settings(args, root=None, *, announce=False):
    root = root or project_root(args.project)
    directory, mode, language, lock, image, test_command, downloads = project_options(args, root)
    requirements = args.requirements.read_text(encoding="utf-8") if args.requirements else ""
    if (args.allow_shell or test_command or language == "Node") and mode != "docker":
        raise ValueError("Node projects, custom test commands, and --allow-shell require Docker.")
    if lock and (args.requirements or mode != "docker"):
        raise ValueError("--lockfile requires Docker and cannot be combined with --requirements.")
    test_command = test_command or ("npm test" if language == "Node" else None)
    image = image or (NODE_RUNNER if language == "Node" else PYTHON_RUNNER)
    if announce:
        print(f"[PROJECT] {language} in {directory} | {mode}{' / ' + image if mode == 'docker' else ''}", flush=True)
        print(f"[PROJECT] Dependencies: {lock or ('requirements override' if requirements else 'runner defaults')}"
              f" | Downloads: {'enabled' if mode == 'docker' and downloads else 'disabled'}"
              f" | Tests: {test_command or 'python -m pytest'}"
              f" | Network: {'host' if mode == 'local' else 'enabled' if args.allow_network else 'offline'}", flush=True)
    manifests = {}
    if lock:
        try:
            _, manifests = dependency_inputs(root, lock, ())
        except (OSError, ValueError) as exc:
            raise ValueError(f"Dependency setup for {lock}: {exc}") from exc
    executor = executor_for(
        mode, allow_network=args.allow_network, image=image, allow_dependency_downloads=downloads,
        lockfile=lock, build_runner=True, directory=directory,
    )
    verification_key = hashlib.sha256(json.dumps([
        mode, image, args.allow_network, requirements, lock, directory, downloads, test_command,
        {name: hashlib.sha256(content).hexdigest() for name, content in manifests.items()},
    ], sort_keys=True).encode("utf-8")).hexdigest()
    return executor, requirements, test_command, verification_key


def repo_command(args):
    from main import atomic_write

    if args.list_sessions:
        show_sessions(args.sessions_dir)
        return 0
    if args.context_window is not None and args.context_window < 2048:
        raise ValueError("--context-window must be at least 2048 tokens.")
    task = " ".join(getattr(args, "task", ())).strip()
    if not args.tui and not task:
        raise ValueError("Provide a repository task.")

    def prepare(root):
        executor, requirements, test_command, key = runner_settings(args, root, announce=True)
        model = get_llm(repo_mode=True, context_window=args.context_window)
        options = dict(allow_shell=args.allow_shell, test_command=test_command,
                       context=ContextBudget.for_model(model, args.context_window))
        return model, executor, requirements, options, key

    included = sorted({relative_path(name.replace("\\", "/")).as_posix() for name in args.include_untracked})

    def ensure_current(root, key):
        if runner_settings(args, root)[-1] != key:
            raise ValueError("Project runner settings changed. Reopen the session with the current settings and verify again.")

    if args.tui or args.session or args.save_session:
        with Session.open(args.sessions_dir, project=args.project, session_id=args.session,
                          include_untracked=included) as session:
            print(f"Session {session.id}", flush=True)
            root = Path(session.header["repo"])
            model, executor, requirements, options, key = prepare(root)
            if args.tui:
                return terminal(session, args.sessions_dir, model, executor, requirements,
                                **options, verification_key=key, ensure_current=lambda: ensure_current(root, key))
            outcome = run_turn(session, task, model, executor, requirements, **options, verification_key=key)
            def publish():
                ensure_current(Path(session.header["repo"]), key)
                session.publish(verification_key=key)

            return show_result(args, outcome, session.patch, publish, atomic_write)

    with tempfile.TemporaryDirectory() as folder:
        workspace = Workspace(args.project or Path.cwd(), folder, include_untracked=included)
        model, executor, requirements, options, key = prepare(workspace.repo)
        agent = RepoAgent(model, workspace, executor, requirements=requirements, **options)
        outcome = agent.run(task)
        patch = workspace.patch()
        def publish():
            ensure_current(workspace.repo, key)
            workspace.apply(patch)

        return show_result(args, outcome, patch, publish, atomic_write)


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
