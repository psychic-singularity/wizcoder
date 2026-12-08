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
