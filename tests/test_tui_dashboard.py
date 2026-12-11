import asyncio
import io
import json
from argparse import Namespace

from textual.widgets import Button, Checkbox, ContentSwitcher, Input, RichLog, Select, TextArea

from tui_dashboard import ApplyDialog, WizCoderApp


def options(tmp_path, **overrides):
    return Namespace(**{
        "session": None, "project": None, "executor": "docker", "lockfile": None,
        "runner_image": None, "allow_dependency_downloads": None, "allow_network": False,
        "requirements": None, "test_command": None, "allow_shell": False, "context_window": None,
        "sessions_dir": tmp_path,
        **overrides,
    })


def test_keyboard_navigation_and_generation(tmp_path, monkeypatch):
    launched = []

    class Process:
        def __init__(self, argv, **kwargs):
            launched.append((argv, kwargs["env"]))
            self.stdout = io.StringIO("Verified and saved answer.py\n")

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def wait(self):
            return 0

    monkeypatch.setattr("tui_dashboard.Popen", Process)

    async def exercise():
        app = WizCoderApp(options(tmp_path))
        async with app.run_test(size=(110, 34)) as pilot:
            assert app.mode == "repo"
            await pilot.press("down", "enter", "f2")
            assert app.query_one("#pages", ContentSwitcher).current == "settings"
            app.query_one("#provider", Select).value = "openrouter"
            app.query_one("#openrouter-model", Select).value = "openrouter/free"
            app.query_one("#executor", Select).value = "browser"
            assert app.query_one("#dependencies", Checkbox).value is True
            assert await pilot.click("#back")
            await pilot.pause()
            assert app.query_one("#pages", ContentSwitcher).current == "editor"
            app.query_one("#task", TextArea).load_text("Add two numbers")
            app.query_one("#output", Input).value = "answer.py"
            app.query_one("#artifact", Input).value = "prices.png"
            await pilot.press("ctrl+enter")
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert not app.busy
            assert len(app.query_one("#output-log", RichLog).lines) == 1
            await pilot.press("f3")
            assert app.query_one("#pages", ContentSwitcher).current == "sessions"

    asyncio.run(exercise())
    command, env = launched[0]
    assert command[-2:] == ["--", "Add two numbers"]
    assert command[command.index("--output") + 1] == "answer.py"
    assert command[command.index("--artifact") + 1] == "prices.png"
    assert command[command.index("--bundle") + 1].replace("\\", "/").startswith("runs/")
    assert command[command.index("--executor") + 1] == "docker"
    assert command[command.index("--runner-image") + 1] == "wizcoder-browser:latest"
    assert "--allow-dependency-downloads" in command
    assert "--allow-network" not in command
    assert env["LLM_PROVIDER"] == "openrouter"
    assert env["OPENROUTER_MODEL"] == "openrouter/free"


async def wait_until(predicate):
    # A Textual message handler may still be mounting the modal after Pilot.pause.
    async with asyncio.timeout(5):
        while not predicate():
            await asyncio.sleep(0.01)


def test_session_selection_and_apply_confirmation(tmp_path, monkeypatch):
    sessions_dir = tmp_path / "sessions"
    folder = sessions_dir / "abcdef123456"
    folder.mkdir(parents=True)
    checkout = tmp_path / "sample"
    (folder / "history.jsonl").write_text(
        json.dumps({"kind": "session", "repo": str(checkout)}) + "\n", encoding="utf-8"
    )
    requested = []

    async def exercise():
        app = WizCoderApp(options(sessions_dir))
        monkeypatch.setattr(app, "start_apply", lambda opts, identity: requested.append((opts.project, identity)))
        async with app.run_test(size=(120, 38)) as pilot:
            await pilot.press("f3", "down", "enter")
            assert app.mode == "repo"
            assert app.session_id == folder.name
            assert app.query_one("#dependencies", Checkbox).value is True
            assert app.query_one("#project", Input).value == str(checkout)
            def cancel_is_focused():
                return isinstance(app.screen, ApplyDialog) and getattr(app.screen.focused, "id", None) == "cancel"

            app.query_one("#apply", Button).press()
            await wait_until(cancel_is_focused)
            await pilot.press("enter")
            await wait_until(lambda: not isinstance(app.screen, ApplyDialog))
            assert requested == []
            app.query_one("#apply", Button).press()
            await wait_until(cancel_is_focused)
            await pilot.press("tab")
            await wait_until(lambda: getattr(app.screen.focused, "id", None) == "confirm-apply")
            await pilot.press("enter")
            await wait_until(lambda: bool(requested))

    asyncio.run(exercise())
    assert requested == [(checkout, folder.name)]

def test_review_shows_project_check_and_patch(tmp_path):
    from repo_cli import runner_settings
    from sessions import Session
    from workspace import git

    checkout = tmp_path / "repo"
    checkout.mkdir()
    git(["init", "-q"], checkout)
    (checkout / "value.py").write_bytes(b"VALUE = 1\n")
    git(["add", "value.py"], checkout)
    defaults = options(tmp_path / "sessions", project=checkout, test_command="pytest -q")
    key = runner_settings(defaults, checkout)[-1]
    with Session.open(defaults.sessions_dir, project=checkout) as session:
        defaults.session = session.id
        with session.workspace() as workspace:
            workspace.write("value.py", "= 2", old="= 1")
            session.save_turn("fix", {
                "messages": [], "reply": "done", "verified": True,
                "checks": [{"scope": "project", "command": "pytest -q", "status": "passed",
                            "directory": ".", "logs": "1 passed"}],
            }, workspace.patch(), verification_key=key)

    async def exercise():
        app = WizCoderApp(defaults)
        async with app.run_test(size=(120, 40)) as pilot:
            app.query_one("#diff", Button).press()
            await pilot.pause()
            log = "\n".join(line.text for line in app.query_one("#output-log", RichLog).lines)
            assert "Verified" in log
            assert "[project] passed | . > pytest -q" in log
            assert "1 passed" in log
            assert "+VALUE = 2" in log

    asyncio.run(exercise())
