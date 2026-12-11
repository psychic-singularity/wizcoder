"""Durable repository sessions, with an append-only JSONL history."""

import base64
import json
import os
import re
import shutil
import tempfile
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from langchain_core.messages import messages_from_dict, messages_to_dict

from workspace import Workspace, git

DEFAULT_STORE = Path.home() / ".wizcoder" / "sessions"


@contextmanager
def locked(path):
    with path.open("a+b") as stream:
        stream.seek(0)
        if os.name == "nt":
            import msvcrt

            lock = lambda: msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            unlock = lambda: msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            lock = lambda: fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            unlock = lambda: fcntl.flock(stream, fcntl.LOCK_UN)
        try:
            lock()
        except OSError as exc:
            raise ValueError("This session is in use by another WizCoder process.") from exc
        try:
            yield
        finally:
            stream.seek(0)
            unlock()


class Session:
    def __init__(self, directory, records):
        self.directory = directory
        self.header = records[0]
        self.id = directory.name
        self.turns = []
        self.published = b""
        for event in records[1:]:
            self.replay(event)

    @classmethod
    @contextmanager
    def open(cls, store, *, project=None, session_id=None, include_untracked=()):
        store.mkdir(parents=True, exist_ok=True, mode=0o700)
        if session_id is None:
            session_id = uuid4().hex[:12]
            directory = store / session_id
            directory.mkdir(mode=0o700)
            try:
                workspace = Workspace(project or Path.cwd(), directory, include_untracked=include_untracked)
                shutil.rmtree(workspace.draft)
                header = {"kind": "session", "repo": str(workspace.repo), "include_untracked": list(include_untracked)}
                (directory / "history.jsonl").write_text(json.dumps(header) + "\n", encoding="utf-8")
            except (OSError, ValueError):
                shutil.rmtree(directory, ignore_errors=True)
                raise
        if not re.fullmatch("[0-9a-f]{12}", session_id):
            raise ValueError("Invalid session ID.")
        directory = store / session_id
        if not directory.is_dir():
            raise ValueError(f"Unknown session {session_id}.")
        with locked(directory / "session.lock"):
            journal = directory / "history.jsonl"
            raw = journal.read_bytes()
            if not raw.endswith(b"\n"):
                raw = raw[:raw.rfind(b"\n") + 1]
                journal.write_bytes(raw)
            records = [json.loads(line) for line in raw.splitlines()]
            if not records or records[0].get("kind") != "session":
                raise ValueError("Session history is missing its header.")
            session = cls(directory, records)
            if project is not None:
                root = Path(git(["rev-parse", "--show-toplevel"], project).decode("utf-8").strip())
                if root.resolve() != Path(session.header["repo"]).resolve():
                    raise ValueError("The session belongs to a different checkout.")
            if include_untracked and list(include_untracked) != session.header.get("include_untracked", []):
                raise ValueError("Start a new draft to change the selected untracked files.")
            yield session

    def replay(self, event):
        match event["kind"]:
            case "turn":
                self.turns.append(event)
            case "rewind":
                del self.turns[event["turn"]:]
            case "compact":
                if self.turns:
                    self.turns[-1] = {**self.turns[-1], "messages": event["messages"]}
            case "publish":
                self.published = base64.b64decode(event["patch"])

    def record(self, event):
        with (self.directory / "history.jsonl").open("ab") as stream:
            stream.write((json.dumps(event, ensure_ascii=True) + "\n").encode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())
        self.replay(event)

    @property
    def latest(self):
        return self.turns[-1] if self.turns else {}

    @property
    def messages(self):
        return messages_from_dict(self.latest.get("messages", []))

    @property
    def patch(self):
        return base64.b64decode(self.latest.get("patch", ""))

    @property
    def verified(self):
        return self.latest.get("verified", False)

    def verified_for(self, verification_key):
        return self.verified and (
            verification_key is None or self.latest.get("verification_key") == verification_key
        )

    def rewind(self, turn):
        if not 0 <= turn <= len(self.turns):
            raise ValueError(f"Choose a turn between 0 and {len(self.turns)}.")
        self.record({"kind": "rewind", "turn": turn})

    def compact(self, messages):
        self.record({"kind": "compact", "messages": messages_to_dict(messages)})

    @contextmanager
    def workspace(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            shutil.copytree(self.directory / "baseline", root / "baseline")
            shutil.copytree(root / "baseline", root / "draft")
            workspace = Workspace(Path(self.header["repo"]), root, existing=True)
            if self.patch:
                git(["apply", "-"], workspace.draft, input_data=self.patch)
            yield workspace

    def save_turn(self, task, outcome, patch, *, verification_key=None):
        self.record({
            "kind": "turn", "task": task, "reply": outcome["reply"],
            "messages": messages_to_dict(outcome["messages"]),
            "patch": base64.b64encode(patch).decode("ascii"), "verified": outcome["verified"],
            "verification_key": verification_key, "checks": outcome.get("checks", []),
        })

    def publish(self, *, verification_key=None):
        if not self.verified_for(verification_key):
            raise ValueError("Run and pass project tests with the current runner settings before applying a draft.")
        patch = self.patch
        if self.published == patch:
            return False
        with self.workspace() as workspace:
            if self.published:
                published = workspace.directory / "published"
                shutil.copytree(workspace.base, published)
                git(["apply", "-"], published, input_data=self.published)
                delta = workspace.patch(base="published")
            else:
                delta = patch
            workspace.apply(delta)
        self.record({"kind": "publish", "patch": base64.b64encode(patch).decode("ascii")})
        return bool(delta)


def list_sessions(store):
    sessions = []
    for entry in sorted(store.glob("*/history.jsonl")):
        try:
            with entry.open(encoding="utf-8") as stream:
                repo = json.loads(stream.readline())["repo"]
        except (OSError, ValueError, KeyError):
            continue
        sessions.append((entry.parent.name, repo))
    return sessions
