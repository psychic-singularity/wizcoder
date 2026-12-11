import os
from unittest.mock import patch

import pytest
from langchain_core.messages import HumanMessage

import main
from context_budget import ContextBudget, message_tokens
from executors import DockerSandboxExecutor
from repo_agent import Action, RepoAgent
from sessions import Session, list_sessions
from terminal import terminal
from workspace import Workspace, git, safe_path


class Model:
    def __init__(self, actions):
        self.actions = iter(actions)

    def with_structured_output(self, schema):
        return self

    def invoke(self, messages):
        return next(self.actions)


@pytest.fixture
def sample_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(["init", "-q"], repo)
    (repo / "first.py").write_bytes(b"NUMBER = 1\n")
    (repo / "second.py").write_bytes(b"NUMBER = 2\n")
    (repo / "test_numbers.py").write_bytes(
        b"import first, second\n\ndef test_total():\n    assert first.NUMBER + second.NUMBER == 9\n"
    )
    (repo / ".env").write_bytes(b"FAKE_KEY=fixture\n")
    git(["-c", "core.autocrlf=false", "add", "."], repo)
    return repo


def model_actions():
    return [
        Action(action="read_file", path="first.py"),
        Action(action="replace_text", path="first.py", old="= 1", text="= 4"),
        Action(action="replace_text", path="second.py", old="= 2", text="= 5"),
        Action(action="run_tests"),
        Action(action="reply", text="Both files updated."),
    ]


@pytest.mark.parametrize("apply", [False, True])
def test_multiple_files(sample_repo, tmp_path, apply):
    diff = tmp_path / "review.patch"
    argv = ["repo", "--project", str(sample_repo), "--executor", "local", "--patch", str(diff)]
    with patch("repo_cli.get_llm", return_value=Model(model_actions())):
        assert main.main([*argv, *(["--apply"] if apply else []), "fix both values"]) == 0
    assert b"--- a/first.py" in diff.read_bytes()
    assert b"--- a/second.py" in diff.read_bytes()
    assert (sample_repo / "first.py").read_text().strip() == ("NUMBER = 4" if apply else "NUMBER = 1")
    assert (sample_repo / "second.py").read_text().strip() == ("NUMBER = 5" if apply else "NUMBER = 2")


def test_workspace_protected_paths(sample_repo, tmp_path):
    directory = tmp_path / "session"
    directory.mkdir()
    workspace = Workspace(sample_repo, directory)
    assert ".env" not in workspace.files()
    for relative in ("../first.py", "/etc/passwd", "C:/foo", ".git/config", "abc/.env", "dir/CON"):
        with pytest.raises(ValueError):
            safe_path(workspace.draft, relative)
    workspace.write("new.py", "value = 1\n")
    assert b"+++ b/new.py" in workspace.patch()


def test_write_after_test_invalidates_apply(sample_repo):
    actions = model_actions()
    actions.insert(-1, Action(action="write_file", path="new.py", text="changed = True"))
    with patch("repo_cli.get_llm", return_value=Model(actions)):
        assert main.main(["repo", "--project", str(sample_repo), "--executor", "local", "--apply", "fix"]) == 1
    assert not (sample_repo / "new.py").exists()


def test_session_resume_rewind_and_publish(sample_repo, tmp_path):
    store = tmp_path / "sessions"
    with Session.open(store, project=sample_repo) as session:
        session_id = session.id
        with session.workspace() as workspace:
            workspace.write("first.py", "= 4", old="= 1")
            outcome = {"messages": [HumanMessage(content="Raise first")], "verified": True, "reply": "first"}
            session.save_turn("raise first", outcome, workspace.patch())
        assert session.publish()
    assert (sample_repo / "first.py").read_bytes() == b"NUMBER = 4\n"
    assert list_sessions(store) == [(session_id, str(sample_repo))]
    with Session.open(store, session_id=session_id) as session:
        assert session.messages[0].content == "Raise first"
        with session.workspace() as workspace:
            assert workspace.read("first.py") == "NUMBER = 4\n"
            workspace.write("second.py", "= 5", old="= 2")
            outcome = {"messages": [*session.messages, HumanMessage(content="Raise second")],
                       "verified": True, "reply": "second"}
            session.save_turn("raise second", outcome, workspace.patch())
        assert session.publish()
        assert session.rewind(1) is None
        assert len(session.turns) == 1
        with session.workspace() as workspace:
            assert workspace.read("second.py") == "NUMBER = 2\n"
    assert (sample_repo / "second.py").read_bytes() == b"NUMBER = 5\n"


def test_terminal_slash_commands(sample_repo, tmp_path, capsys):
    store = tmp_path / "sessions"
    commands = iter(("/sessions", "/diff", "/compact", "/rewind 0", "/quit"))
    with Session.open(store, project=sample_repo) as session:
        assert terminal(session, store, None, None, "", read=lambda prompt: next(commands)) == 0
        output = capsys.readouterr().out
        assert session.id in output
    assert "draft has no edits" in output
    assert "Draft restored to turn 0" in output


def test_context_is_bounded():
    messages = [HumanMessage(content="Earlier user goal")]
    messages += [HumanMessage(content="Tool result (read_file): " + "x" * 7000) for _ in range(30)]
    messages.append(HumanMessage(content="Current goal"))
    small = ContextBudget.for_model(None, 4096)
    large = ContextBudget.for_model(None, 16384)
    kept = small.compact(messages)
    assert sum(map(message_tokens, kept)) <= small.history_tokens
    assert len(large.compact(messages)) > len(kept)
    assert "Earlier user goal" in kept[0].content
    assert kept[-1].content == "Current goal"


def test_worker_cannot_write_or_run_tools(sample_repo, tmp_path):
    directory = tmp_path / "session"
    directory.mkdir()
    workspace = Workspace(sample_repo, directory)
    model = Model([
        Action(action="delegate", text="Find the first value."),
        Action(action="write_file", path="unexpected.py", text="forbidden"),
        Action(action="run_tests"),
        Action(action="read_file", path="first.py"),
        Action(action="reply", text="first.py contains the first value."),
        Action(action="shell", text="echo forbidden"),
        Action(action="reply", text="Done."),
    ])
    engine = RepoAgent(model, workspace, None)
    outcome = engine.run("Inspect the first value.")
    messages = [message.content for message in outcome["messages"]]
    assert any("first.py contains the first value" in message for message in messages)
    assert any("--allow-shell" in message for message in messages)
    assert not (workspace.draft / "unexpected.py").exists()


def test_action_accepts_provider_null_line_ranges():
    action = Action(action="list_files", start_line="None", end_line="null")
    assert action.start_line is None
    assert action.end_line is None


@pytest.mark.skipif(not os.getenv("WIZCODER_DOCKER_TEST"), reason="runner image required")
def test_shell_runs_in_disposable_copy(sample_repo, tmp_path):
    directory = tmp_path / "session"
    directory.mkdir()
    workspace = Workspace(sample_repo, directory)
    runner = DockerSandboxExecutor(image=os.environ["WIZCODER_DOCKER_TEST"])
    outcome = runner.run_shell(workspace.draft, "echo fixture > first.py; cat first.py")
    assert outcome["is_passed"], outcome["execution_logs"]
    assert "fixture" in outcome["execution_logs"]
    assert workspace.read("first.py") == "NUMBER = 1\n"


def test_windows_line_endings_survive_edit(sample_repo, tmp_path):
    (sample_repo / "first.py").write_bytes(b"NUMBER = 1\r\nNEXT = 2\r\n")
    directory = tmp_path / "session"
    directory.mkdir()
    workspace = Workspace(sample_repo, directory)
    workspace.write("first.py", "NUMBER = 4\n", old="NUMBER = 1\n")
    assert (workspace.draft / "first.py").read_bytes() == b"NUMBER = 4\r\nNEXT = 2\r\n"
    workspace.apply(workspace.patch())
    assert (sample_repo / "first.py").read_bytes() == b"NUMBER = 4\r\nNEXT = 2\r\n"


@pytest.mark.skipif(not os.getenv("WIZCODER_DOCKER_TEST"), reason="runner image required")
def test_operator_configured_test_command(sample_repo):
    command = "grep -q 'NUMBER = 4' first.py && grep -q 'NUMBER = 5' second.py"
    with patch("repo_cli.get_llm", return_value=Model(model_actions())):
        assert main.main(["repo", "--project", str(sample_repo), "--runner-image", os.environ["WIZCODER_DOCKER_TEST"],
                          "--test-command", command, "--apply", "fix"]) == 0
    assert (sample_repo / "first.py").read_text().strip() == "NUMBER = 4"


def test_session_verification_requires_matching_runner_settings(sample_repo, tmp_path):
    with Session.open(tmp_path / "sessions", project=sample_repo) as session:
        outcome = {"messages": [], "reply": "verified", "verified": True}
        session.save_turn("test", outcome, b"", verification_key="runner-a")
        assert session.verified_for("runner-a")
        assert not session.verified_for("runner-b")
        with pytest.raises(ValueError, match="current runner settings"):
            session.publish(verification_key="runner-b")

def test_resume_selected_untracked_with_rename_and_delete(sample_repo, tmp_path):
    (sample_repo / "notes.txt").write_bytes(b"first\nsecond\nthird\n")
    (sample_repo / "excluded.txt").write_bytes(b"excluded\n")
    store = tmp_path / "sessions"
    with Session.open(store, project=sample_repo, include_untracked=["notes.txt"]) as session:
        identity = session.id
        with session.workspace() as workspace:
            assert "excluded.txt" not in workspace.files()
            agent = RepoAgent(Model([]), workspace, None)
            assert agent.execute(Action(action="read_file", path="notes.txt", start_line=2, end_line=3), True) == (
                "second\nthird\n", True,
            )
            assert agent.execute(Action(action="rename_file", path="notes.txt", destination="docs/notes.txt"), True)[1] is False
            assert agent.execute(Action(action="delete_file", path="second.py"), True)[1] is False
            session.save_turn("edit", {"messages": [], "verified": False, "reply": "draft"}, workspace.patch())
        assert (sample_repo / "notes.txt").is_file()
        assert (sample_repo / "second.py").is_file()
        with pytest.raises(ValueError, match="before applying"):
            session.publish()
    with Session.open(store, session_id=identity) as session:
        with session.workspace() as workspace:
            assert workspace.read("docs/notes.txt") == "first\nsecond\nthird\n"
            assert "second.py" not in workspace.files()
        session.save_turn("tests", {"messages": [], "verified": True, "reply": "verified"}, session.patch)
        assert session.publish()
    assert not (sample_repo / "notes.txt").exists()
    assert not (sample_repo / "second.py").exists()
    assert (sample_repo / "docs" / "notes.txt").is_file()
    assert (sample_repo / "excluded.txt").is_file()


def test_explicit_untracked_paths_cannot_include_ignored_files(sample_repo, tmp_path):
    (sample_repo / ".gitignore").write_bytes(b"ignored.txt\n")
    (sample_repo / "ignored.txt").write_bytes(b"ignored\n")
    with pytest.raises(ValueError, match="untracked, unignored"):
        Workspace(sample_repo, tmp_path / "workspace", include_untracked=["ignored.txt"])

def test_focused_checks_do_not_verify_until_configured_check_passes(sample_repo, tmp_path, capsys):
    from executors import result
    from terminal import run_turn

    class Runner:
        directory = "."
        npm_project = False

        def run_tests(self, root, paths, *, requirements):
            assert paths == ["test_numbers.py::test_total"]
            return result("passed", "focused fixture passed")

        def run_test_command(self, root, command, requirements):
            assert command == "pytest -q"
            return result("passed", "project fixture passed")

    runner = Runner()
    store = tmp_path / "sessions"
    with Session.open(store, project=sample_repo) as session:
        identity = session.id
        outcome = run_turn(session, "fix one file", Model([
            Action(action="replace_text", path="first.py", old="= 1", text="= 4"),
            Action(action="run_tests", paths=["test_numbers.py::test_total"]),
            Action(action="reply", text="Focused check passed."),
        ]), runner, "", test_command="pytest -q", verification_key="config")
        assert not outcome["verified"]
        with pytest.raises(ValueError, match="before applying"):
            session.publish(verification_key="config")
    with Session.open(store, session_id=identity) as session:
        assert session.latest["checks"][0]["scope"] == "focused"
        outcome = run_turn(session, "verify", Model([
            Action(action="run_tests"), Action(action="reply", text="Full check passed."),
        ]), runner, "", test_command="pytest -q", verification_key="config")
        assert outcome["verified"]
        assert session.latest["checks"][0]["command"] == "pytest -q"
        assert session.latest["checks"][0]["status"] == "passed"
        assert session.publish(verification_key="config")
    output = capsys.readouterr().out
    assert "[CHECK] focused in . > python -m pytest test_numbers.py::test_total" in output
    assert "[CHECK] project in . > pytest -q" in output
    assert "project fixture passed" in output
