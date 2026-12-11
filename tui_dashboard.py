"""Keyboard-driven dashboard for the WizCoder CLI and repository sessions."""

import os
import re
import subprocess
import sys
from argparse import Namespace
from pathlib import Path
from subprocess import Popen
from uuid import uuid4

from rich.text import Text
from textual import on, work
from textual.events import Resize
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Checkbox, ContentSwitcher, Footer, Input, Label, OptionList, RichLog, Select, Static, TextArea
from textual.widgets.option_list import Option

from dependencies import BROWSER_RUNNER
from repo_cli import runner_settings
from sessions import Session, list_sessions

PROVIDERS = [("OpenRouter", "openrouter"), ("Ollama", "ollama"), ("Groq", "groq"), ("Gemini", "gemini")]
OPENROUTER_MODELS = [
    ("Use configured model", ""),
    ("OpenRouter Free Router", "openrouter/free"),
    ("Particle-1 Free", "particle-ai/particle-1:free"),
]
SESSION_LINE = re.compile(r"Session ([\da-f]{12})\s*$")


class ApplyDialog(ModalScreen[bool]):
    AUTO_FOCUS = "#cancel"
    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    def compose(self) -> ComposeResult:
        with Vertical(id="confirm"):
            yield Label("Apply verified draft?", id="confirm-title")
            yield Static("This writes the patch to your Git checkout.", markup=False)
            with Horizontal(classes="actions"):
                yield Button("Cancel", id="cancel")
                yield Button("Apply patch", id="confirm-apply", variant="primary")

    def on_button_pressed(self, event: Button.Pressed):
        self.dismiss(event.button.id == "confirm-apply")

    def action_cancel(self):
        self.dismiss(False)


class WizCoderApp(App):
    TITLE = "WizCoder"
    CSS_PATH = "tui_dashboard.tcss"
    BINDINGS = [
        Binding("ctrl+enter", "run_task", "Run task", priority=True),
        Binding("f2", "settings", "Settings"),
        Binding("f3", "sessions", "Sessions"),
        Binding("escape", "editor", "Task", show=False),
        Binding("ctrl+q", "quit", "Quit"),
    ]

    def __init__(self, defaults):
        super().__init__()
        self.defaults = defaults
        self.session_id = defaults.session
        self.mode = "repo"
        permission = defaults.allow_dependency_downloads
        self.dependency_downloads = {
            "generate": permission is not False,
            "repo": permission is not False,
        }
        self.busy = False

    def compose(self) -> ComposeResult:
        provider = os.getenv("LLM_PROVIDER", "groq").lower()
        if provider not in {value for _, value in PROVIDERS}:
            provider = "groq"
        with Horizontal(id="top"):
            yield Static("[bold]WIZ[/][bold #7af4be]CODER[/]", id="brand")
            yield Static(id="environment", markup=False)
        with Horizontal(id="body"):
            with Vertical(id="sidebar"):
                yield Label("WORKFLOWS", classes="section-label")
                yield OptionList(
                    Option("Work in a repo", id="repo"),
                    Option("Generate Python", id="generate"),
                    Option("Saved sessions", id="sessions"),
                    Option("Settings", id="settings"),
                    id="navigation",
                )
                yield Static(id="session-status", markup=False)
            with Vertical(id="main"):
                with ContentSwitcher(initial="editor", id="pages"):
                    with VerticalScroll(id="editor", classes="panel"):
                        yield Label(id="editor-title", classes="panel-title")
                        yield Static(id="editor-hint", markup=False)
                        yield TextArea(id="task", placeholder="Describe what you want WizCoder to build or fix.")
                        with Vertical(id="project-options"):
                            yield Label("Git checkout", classes="field-label")
                            yield Input(value=str(self.defaults.project or Path.cwd()), id="project")
                            yield Label("Dependency lockfile", classes="field-label")
                            yield Input(value=self.defaults.lockfile or "", placeholder="Optional — requirements.lock or package-lock.json", id="lockfile")
                            yield Label("Include untracked files", classes="field-label")
                            yield Input(value="; ".join(getattr(self.defaults, "include_untracked", ())),
                                        placeholder="Optional, separate paths with ;", id="include-untracked")
                        with Horizontal(id="output-option"):
                            with Vertical(classes="setting"):
                                yield Label("Python output", classes="field-label")
                                yield Input(value="output.py", id="output")
                            with Vertical(classes="setting"):
                                yield Label("Artifact file", classes="field-label")
                                yield Input(placeholder="Optional, e.g. prices.png", id="artifact")
                        with Horizontal(classes="actions"):
                            yield Button("Run task", id="run", variant="primary")
                            yield Button("Diff", id="diff", classes="repo-action")
                            yield Button("Apply", id="apply", classes="repo-action")
                            yield Button("New draft", id="new", classes="repo-action")
                    with VerticalScroll(id="settings", classes="panel"):
                        with Horizontal(id="settings-header"):
                            yield Label("Run settings", classes="panel-title")
                            yield Button("Back to task", id="back")
                        with Horizontal(classes="settings-row"):
                            with Vertical(classes="setting"):
                                yield Label("Provider", classes="field-label")
                                yield Select(PROVIDERS, value=provider, allow_blank=False, id="provider")
                            with Vertical(classes="setting"):
                                yield Label("Runner", classes="field-label")
                                yield Select(
                                    [("Project default", "auto"), ("Docker · Auto", "docker"), ("Docker · Browser + charts", "browser"),
                                     ("Local · trusted code only", "local")],
                                    value="browser" if self.defaults.executor == "docker"
                                    and self.defaults.runner_image == BROWSER_RUNNER else (self.defaults.executor or "auto"),
                                    allow_blank=False, id="executor",
                                )
                        with Vertical(id="openrouter-options"):
                            yield Label("OpenRouter model", classes="field-label")
                            yield Select(OPENROUTER_MODELS, value="", allow_blank=False, id="openrouter-model")
                        yield Label("Model ID override", classes="field-label")
                        yield Input(placeholder="Optional — overrides the preset or environment", id="model")
                        yield Label("Runner image override", classes="field-label")
                        yield Input(
                            value=self.defaults.runner_image if self.defaults.runner_image not in (None, BROWSER_RUNNER)
                            else "",
                            placeholder="Optional, use the selected runner image", id="runner-image",
                        )
                        yield Checkbox("Allow dependency downloads during setup",
                                       value=self.dependency_downloads[self.mode], id="dependencies")
                        yield Checkbox("Allow network access during tests",
                                       value=self.defaults.allow_network, id="network")
                    with VerticalScroll(id="sessions", classes="panel"):
                        yield Label("Saved sessions", classes="panel-title")
                        yield OptionList(id="session-list")
                        yield Static(id="sessions-empty", markup=False)
                with Vertical(id="activity"):
                    with Horizontal(id="activity-heading"):
                        yield Label("OUTPUT", classes="section-label")
                        yield Static("Ready", id="run-status", markup=False)
                    yield RichLog(id="output-log", markup=False, highlight=False, wrap=True, max_lines=800)
        yield Footer()

    def on_resize(self, event: Resize):
        self.set_class(event.size.width < 100, "narrow")

    def on_mount(self):
        if self.session_id and self.defaults.project is None:
            saved = dict(list_sessions(self.defaults.sessions_dir)).get(self.session_id)
            if saved:
                self.query_one("#project", Input).value = saved
        self.select_mode(self.mode)
        self.refresh_environment()
        self.query_one("#navigation", OptionList).highlighted = 0
        self.query_one("#navigation", OptionList).focus()

    def refresh_environment(self):
        provider = self.query_one("#provider", Select).value
        runner = self.query_one("#executor", Select).value
        model = self.query_one("#model", Input).value or (
            self.query_one("#openrouter-model", Select).value if provider == "openrouter" else ""
        )
        label = dict((value, name) for name, value in PROVIDERS).get(provider, str(provider))
        self.query_one("#environment", Static).update(f"{label}{' / ' + model if model else ''}  ·  {runner.upper()}")
        self.query_one("#openrouter-options").display = provider == "openrouter"
        for setting in ("#dependencies", "#network"):
            self.query_one(setting, Checkbox).disabled = runner == "local"

    def select_mode(self, mode):
        if mode != self.mode:
            checkbox = self.query_one("#dependencies", Checkbox)
            self.dependency_downloads[self.mode] = checkbox.value
            checkbox.value = self.dependency_downloads[mode]
        self.mode = mode
        repo = mode == "repo"
        self.query_one("#pages", ContentSwitcher).current = "editor"
        self.query_one("#editor-title", Label).update("Work in a repo" if repo else "Generate Python")
        self.query_one("#editor-hint", Static).update(
            "Edit a draft across files, run tests, and review the patch." if repo
            else "Generate a Python solution and verify it with pytest."
        )
        self.query_one("#project-options").display = repo
        self.query_one("#output-option").display = not repo
        for button in self.query(".repo-action"):
            button.display = repo
        self.refresh_session()

    def refresh_session(self):
        self.query_one("#session-status", Static).update(
            f"Session\n{self.session_id}" if self.session_id else "No session selected"
        )
        for name in ("diff", "apply"):
            self.query_one(f"#{name}", Button).disabled = self.busy or self.session_id is None
        self.query_one("#run", Button).disabled = self.busy
        self.query_one("#new", Button).disabled = self.busy

    @on(Select.Changed, "#provider")
    @on(Select.Changed, "#executor")
    @on(Select.Changed, "#openrouter-model")
    @on(Input.Changed, "#model")
    def update_environment(self):
        self.refresh_environment()

    @on(OptionList.OptionSelected, "#navigation")
    def navigate(self, event: OptionList.OptionSelected):
        target = event.option.id
        if target == "settings":
            self.action_settings()
        elif target == "sessions":
            self.action_sessions()
        else:
            self.select_mode(target)
            self.query_one("#task", TextArea).focus()

    def action_editor(self):
        self.select_mode(self.mode)
        self.query_one("#task", TextArea).focus()

    def action_settings(self):
        self.query_one("#pages", ContentSwitcher).current = "settings"
        self.query_one("#provider", Select).focus()

    def action_sessions(self):
        self.query_one("#pages", ContentSwitcher).current = "sessions"
        menu = self.query_one("#session-list", OptionList)
        menu.clear_options()
        entries = list_sessions(self.defaults.sessions_dir)
        menu.add_options([
            Option(Text(f"{Path(repo).name}  ·  {session_id}"), id=session_id) for session_id, repo in entries
        ])
        menu.display = bool(entries)
        self.query_one("#sessions-empty", Static).update("" if entries else "No saved sessions yet.")
        if entries:
            menu.focus()

    @on(OptionList.OptionSelected, "#session-list")
    def select_session(self, event: OptionList.OptionSelected):
        if self.busy:
            return
        folders = dict(list_sessions(self.defaults.sessions_dir))
        if event.option.id in folders:
            self.session_id = event.option.id
            self.query_one("#project", Input).value = folders[self.session_id]
            self.query_one("#include-untracked", Input).value = ""
            self.select_mode("repo")
            self.query_one("#task", TextArea).focus()

    @on(Button.Pressed)
    async def press_button(self, event: Button.Pressed):
        match event.button.id:
            case "run":
                self.action_run_task()
            case "back":
                self.action_editor()
            case "new":
                self.session_id = None
                self.refresh_session()
            case "diff":
                self.review_patch()
            case "apply":
                if self.session_id and not self.busy:
                    options, session_id = self.options(), self.session_id
                    await self.push_screen(
                        ApplyDialog(), lambda accepted: self.start_apply(options, session_id) if accepted else None,
                    )

    def options(self):
        value = lambda selector: self.query_one(selector, Input).value.strip()
        runner = self.query_one("#executor", Select).value
        return Namespace(
            executor={"browser": "docker", "auto": None}.get(runner, runner),
            project=Path(value("#project")).expanduser() if value("#project") else Path.cwd(),
            lockfile=value("#lockfile") or None,
            output=Path(value("#output") or "output.py").expanduser(),
            artifact=value("#artifact"),
            runner_image=value("#runner-image") or (BROWSER_RUNNER if runner == "browser" else None),
            allow_network=runner != "local" and self.query_one("#network", Checkbox).value,
            allow_dependency_downloads=self.download_permission(),
            include_untracked=[name.strip() for name in value("#include-untracked").split(";") if name.strip()],
            working_directory=getattr(self.defaults, "working_directory", None),
            requirements=self.defaults.requirements,
            test_command=self.defaults.test_command,
            allow_shell=self.defaults.allow_shell,
        )

    def download_permission(self):
        enabled = self.query_one("#dependencies", Checkbox).value
        if self.mode == "repo" and enabled and self.defaults.allow_dependency_downloads is None:
            return None
        return enabled

    def action_run_task(self):
        if self.busy or self.query_one("#pages", ContentSwitcher).current != "editor":
            return
        task = self.query_one("#task", TextArea).text.strip()
        if not task:
            self.set_status("Enter a task", "#ffd889")
            self.query_one("#task", TextArea).focus()
            return
        options = self.options()
        repo = self.mode == "repo"
        command = [sys.executable, "-u", str(Path(__file__).with_name("main.py")), *(["repo"] if repo else [])]
        if options.executor:
            command.extend(["--executor", options.executor])
        if options.runner_image:
            command.extend(["--runner-image", options.runner_image])
        if options.allow_network:
            command.append("--allow-network")
        if options.allow_dependency_downloads is not None:
            command.append("--allow-dependency-downloads" if options.allow_dependency_downloads else "--offline-dependencies")
        if repo:
            command.extend(["--project", str(options.project), "--sessions-dir", str(self.defaults.sessions_dir)])
            command.extend(["--session", self.session_id] if self.session_id else ["--save-session"])
            for name, value in (("--lockfile", options.lockfile), ("--requirements", options.requirements),
                                ("--test-command", options.test_command), ("--working-directory", options.working_directory),
                                ("--context-window", self.defaults.context_window)):
                if value is not None:
                    command.extend([name, str(value)])
            for name in options.include_untracked:
                command.extend(["--include-untracked", name])
            if options.allow_shell:
                command.append("--allow-shell")
        else:
            command.extend(["--output", str(options.output)])
            if options.artifact:
                bundle = Path("runs") / uuid4().hex[:12]
                command.extend(["--bundle", str(bundle), "--artifact", options.artifact])
        provider = self.query_one("#provider", Select).value
        environment = {**os.environ, "LLM_PROVIDER": provider, "PYTHONIOENCODING": "utf-8"}
        model = self.query_one("#model", Input).value.strip() or (
            self.query_one("#openrouter-model", Select).value if provider == "openrouter" else ""
        )
        if model:
            environment[f"{provider.upper()}_MODEL"] = model
        self.query_one("#output-log", RichLog).clear()
        self.start_work("Running task")
        self.run_cli([*command, "--", task], environment, repo)

    def start_work(self, status):
        self.busy = True
        self.set_status(status, "#7af4be")
        self.refresh_session()

    def set_status(self, text, color="#9aaec9"):
        self.query_one("#run-status", Static).update(Text(text, style=color))

    def write_log(self, line):
        clean = "".join(character for character in line if character.isprintable() or character in "\n\t")
        self.query_one("#output-log", RichLog).write(Text(clean))

    def finish_work(self, status, success):
        self.busy = False
        self.set_status(status, "#7af4be" if success else "#ff9ca7")
        self.refresh_session()

    def remember_session(self, session_id):
        self.session_id = session_id
        self.refresh_session()

    @work(thread=True, exit_on_error=False)
    def run_cli(self, command, environment, repo):
        try:
            with Popen(command, env=environment, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as process:
                session_seen = False
                for line in process.stdout:
                    if repo and not session_seen:
                        match = SESSION_LINE.fullmatch(line)
                        if match:
                            self.call_from_thread(self.remember_session, match.group(1))
                            session_seen = True
                    self.call_from_thread(self.write_log, line.rstrip("\n"))
                status = process.wait()
            self.call_from_thread(self.finish_work, "Complete" if status == 0 else "Needs attention", status == 0)
        except (OSError, ValueError) as exc:
            self.call_from_thread(self.write_log, f"Error: {exc}")
            self.call_from_thread(self.finish_work, "Could not start", False)

    def review_patch(self):
        if not self.session_id or self.busy:
            return
        try:
            with Session.open(self.defaults.sessions_dir, session_id=self.session_id) as session:
                patch = session.patch.decode("utf-8", errors="replace")
                checks = session.latest.get("checks", [])
                if not checks and session.verified:
                    checks = next((turn["checks"] for turn in reversed(session.turns)
                                   if turn.get("checks") and turn["patch"] == session.latest["patch"]
                                   and turn.get("verification_key") == session.latest.get("verification_key")), [])
                try:
                    key = runner_settings(self.options(), Path(session.header["repo"]))[-1]
                    verification = "Verified" if session.verified_for(key) else "Verification required"
                except (OSError, ValueError) as exc:
                    verification = f"Verification required: {exc}"
            self.query_one("#output-log", RichLog).clear()
            self.write_log(verification)
            for check in checks:
                self.write_log(f"[{check['scope']}] {check['status']} | {check['directory']} > {check['command']}")
                if check["logs"]:
                    self.write_log(check["logs"])
            self.write_log(patch or "The draft has no edits.")
            self.set_status("Patch preview")
        except (OSError, ValueError) as exc:
            self.write_log(f"Error: {exc}")

    def start_apply(self, options, session_id):
        self.start_work("Checking verified draft")
        self.apply_patch(options, session_id)

    @work(thread=True, exit_on_error=False)
    def apply_patch(self, options, session_id):
        try:
            _, _, _, verification_key = runner_settings(options)
            with Session.open(self.defaults.sessions_dir, project=options.project, session_id=session_id) as session:
                applied = session.publish(verification_key=verification_key)
            message = "Applied verified patch." if applied else "No new changes to apply."
            self.call_from_thread(self.write_log, message)
            self.call_from_thread(self.finish_work, "Complete", True)
        except (OSError, ValueError) as exc:
            self.call_from_thread(self.write_log, f"Error: {exc}")
            self.call_from_thread(self.finish_work, "Apply blocked", False)

    def action_quit(self):
        if self.busy:
            self.set_status("Run is still active", "#ffd889")
        else:
            self.exit()
