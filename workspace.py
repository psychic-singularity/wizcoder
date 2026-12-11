"""A Git checkout snapshot that keeps proposed edits away from the original."""

import os
import re
import shutil
import stat
import subprocess
from itertools import islice
from pathlib import Path, PurePosixPath, PureWindowsPath


def git(args, cwd, *, allowed=(0,), input_data=None):
    env = {key: val for key, val in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_OPTIONAL_LOCKS="0")
    completed = subprocess.run(
        ["git", *args], cwd=cwd, env=env, input=input_data,
        capture_output=True, timeout=30, check=False,
    )
    if completed.returncode not in allowed:
        raise ValueError(completed.stderr.decode("utf-8", errors="replace").strip() or "Git command failed.")
    return completed.stdout


def relative_path(relative):
    path = PurePosixPath(relative)
    windows = PureWindowsPath(relative)
    if (
        not path.parts or path.is_absolute() or windows.drive or "\\" in relative
        or any(part in {"..", ".git", ".wizcoder"} or ":" in part
               or part != part.rstrip(" .") or PureWindowsPath(part).is_reserved()
               for part in (part.casefold() for part in path.parts))
        or any(part.casefold().startswith(".env") and part.casefold() != ".env.example" for part in path.parts)
    ):
        raise ValueError("Enter a safe relative workspace path.")
    return path


def safe_path(root, relative):
    path = relative_path(relative)
    current = root
    for part in path.parts:
        current = current / part
        try:
            metadata = current.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(metadata.st_mode) or (
            getattr(metadata, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise ValueError("Workspace tools exclude symbolic links and junctions.")
    return current


def snapshot(repo, target, include_untracked=()):
    paths = set(git(["ls-files", "--cached", "-z"], repo).decode("utf-8").split("\0"))
    if include_untracked:
        available = set(git(["ls-files", "--others", "--exclude-standard", "-z"], repo).decode("utf-8").split("\0"))
        for relative in include_untracked:
            source = safe_path(repo, relative)
            if relative not in available or not source.is_file():
                raise ValueError(f"Select an untracked, unignored regular file: {relative}")
            paths.add(relative)
    target.mkdir()
    target.chmod(0o755)
    for relative in sorted(filter(None, paths)):
        try:
            source = safe_path(repo, relative)
        except ValueError:
            continue
        if source.is_file():
            dest = target / relative
            dest.parent.mkdir(parents=True, exist_ok=True)
            for parent in dest.parents:
                if parent == target:
                    break
                parent.chmod(0o755)
            shutil.copyfile(source, dest)
            dest.chmod(0o755 if source.stat().st_mode & 0o111 else 0o644)


class Workspace:
    def __init__(self, repo, directory, *, existing=False, include_untracked=()):
        self.repo = Path(git(["rev-parse", "--show-toplevel"], Path(repo)).decode("utf-8").strip())
        self.directory = Path(directory)
        self.base = self.directory / "baseline"
        self.draft = self.directory / "draft"
        if not existing:
            snapshot(self.repo, self.base, include_untracked)
            shutil.copytree(self.base, self.draft)

    def files(self):
        return sorted(path.relative_to(self.draft).as_posix()
                      for path in self.draft.rglob("*") if path.is_file())

    def read(self, relative, *, start_line=None, end_line=None):
        path = safe_path(self.draft, relative)
        if start_line is None and end_line is None:
            if path.stat().st_size > 128_000:
                raise ValueError("File exceeds the workspace text limit. Request a line range.")
            content = path.read_bytes()
        else:
            if start_line is None or end_line is None or not 1 <= start_line <= end_line:
                raise ValueError("Provide an inclusive line range with 1 <= start_line <= end_line.")
            parts = []
            size = 0
            with path.open("rb") as stream:
                for line in islice(stream, start_line - 1, end_line):
                    size += len(line)
                    if size > 128_000:
                        raise ValueError("Line range exceeds the workspace text limit.")
                    parts.append(line)
            if not parts:
                raise ValueError("The start line is past the end of the file.")
            content = b"".join(parts)
        text = content.decode("utf-8")
        if "\0" in text:
            raise ValueError("Workspace editing supports UTF-8 text.")
        return text.replace("\r\n", "\n")

    def rename(self, source, destination):
        original = safe_path(self.draft, source)
        target = safe_path(self.draft, destination)
        if not original.is_file():
            raise ValueError(f"Source is not a draft file: {source}")
        if target.exists():
            raise ValueError(f"Destination already exists: {destination}")
        self.ensure_parent(target)
        original.rename(target)

    def delete(self, relative):
        path = safe_path(self.draft, relative)
        if not path.is_file():
            raise ValueError(f"Path is not a draft file: {relative}")
        path.unlink()

    def write(self, relative, text, *, old=None):
        path = safe_path(self.draft, relative)
        if old is None and path.exists():
            raise ValueError("Use replace_text to edit an existing file.")
        if old is not None:
            source = self.read(relative)
            old = old.replace("\r\n", "\n")
            text = text.replace("\r\n", "\n")
            if not old or source.count(old) != 1:
                raise ValueError("The old text must match exactly once.")
            text = source.replace(old, text, 1)
            original = path.read_bytes()
            if b"\r\n" in original and b"\n" not in original.replace(b"\r\n", b""):
                text = text.replace("\n", "\r\n")
        encoded = text.encode("utf-8")
        if len(encoded) > 128_000 or "\0" in text:
            raise ValueError("Edit exceeds the workspace text limit.")
        self.ensure_parent(path)
        path.write_bytes(encoded)
        path.chmod(0o755 if path.stat().st_mode & 0o111 else 0o644)

    def ensure_parent(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        for parent in path.parents:
            if parent == self.draft:
                break
            parent.chmod(0o755)

    def patch(self, base="baseline"):
        diff = git(
            ["-c", "core.quotePath=false", "diff", "--no-index", "--no-ext-diff",
             "--no-textconv", "--no-renames", "--binary", "--", base, "draft"],
            self.directory, allowed=(0, 1),
        )
        output = []
        header = False
        for line in diff.splitlines(keepends=True):
            if line.startswith(b"diff --git "):
                header = True
            elif line.startswith((b"@@", b"GIT binary patch")):
                header = False
            if header and line.startswith((b"diff --git ", b"--- ", b"+++ ")):
                line = re.sub(rb'([ "])([ab]/)(?:baseline|published|draft)/', rb'\1\2', line,
                              count=2 if line.startswith(b"diff --git ") else 1)
            output.append(line)
        return b"".join(output)

    def apply(self, patch):
        if patch:
            git(["apply", "--check", "-"], self.repo, input_data=patch)
            git(["apply", "-"], self.repo, input_data=patch)
