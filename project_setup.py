"""Resolve repository runner settings from the CLI and wizcoder.toml."""

import os
import tomllib
from pathlib import Path, PurePosixPath

from workspace import git, relative_path, safe_path

PYTHON_LOCKS = ("requirements.lock", "requirements.txt")
UNSUPPORTED_LOCKS = ("uv.lock", "poetry.lock", "Pipfile.lock", "pdm.lock",
                     "yarn.lock", "pnpm-lock.yaml", "bun.lock", "bun.lockb", "npm-shrinkwrap.json")


def project_root(project):
    return Path(git(["rev-parse", "--show-toplevel"], project or Path.cwd()).decode("utf-8").strip())


def project_options(args, root):
    config_path = safe_path(root, "wizcoder.toml")
    config = tomllib.loads(config_path.read_text(encoding="utf-8")) if config_path.is_file() else {}
    types = {
        "working_directory": str, "executor": str, "runner_image": str,
        "lockfile": str, "dependency_downloads": bool, "test_command": str,
    }
    for name, value in config.items():
        if name not in types or type(value) is not types[name] or (isinstance(value, str) and not value.strip()):
            raise ValueError(f"Invalid wizcoder.toml setting: {name}")
    lockfile = args.lockfile or (None if args.requirements else config.get("lockfile"))
    if lockfile:
        lockfile = relative_path(lockfile.replace("\\", "/"))
        if lockfile.name in UNSUPPORTED_LOCKS:
            raise ValueError(f"Unsupported dependency lockfile: {lockfile}. Use npm or hashed pip locks.")
    lock_directory = lockfile.parent.as_posix() if lockfile else None
    directory = (getattr(args, "working_directory", None) or (lock_directory if args.lockfile else None)
                 or config.get("working_directory") or lock_directory or ".")
    directory = directory.replace("\\", "/")
    folder = root if directory == "." else safe_path(root, directory)
    if not folder.is_dir():
        raise ValueError(f"Project working directory does not exist: {directory}")
    directory = folder.relative_to(root).as_posix()
    mode = args.executor or config.get("executor") or os.getenv("WIZCODER_EXECUTOR", "docker")
    if mode == "local" and not (args.executor == "local" or os.getenv("WIZCODER_EXECUTOR") == "local"):
        raise ValueError("Select --executor local explicitly to run trusted project code on the host.")
    if lockfile:
        if lock_directory != directory:
            raise ValueError("The lockfile must be in the project working directory.")
        lockfile = lockfile.as_posix()
        if not safe_path(root, lockfile).is_file():
            raise ValueError(f"Dependency lockfile does not exist: {lockfile}")
    present = {entry.name for entry in folder.iterdir() if entry.is_file()}
    node = bool(present & {"package.json", "package-lock.json", "yarn.lock", "pnpm-lock.yaml",
                           "bun.lock", "bun.lockb", "npm-shrinkwrap.json"})
    python = bool(present & {"pyproject.toml", "setup.py", "setup.cfg", *PYTHON_LOCKS,
                             "uv.lock", "poetry.lock", "Pipfile.lock", "pdm.lock"})
    if not python and not lockfile:
        tracked = git(["ls-files", "-z", "--", directory], root).decode("utf-8").split("\0")
        python = any(name.endswith(".py") and (not node or PurePosixPath(name).parent.as_posix() == directory)
                     for name in tracked)
    if lockfile:
        node = PurePosixPath(lockfile).name == "package-lock.json"
        python = not node
    if node and python:
        raise ValueError("Ambiguous Python and Node project. Set --working-directory or select a lockfile explicitly.")
    if not node and not python:
        raise ValueError("Unsupported project: no Python or Node project detected. Select its working directory.")
    if node and "package.json" not in present:
        raise ValueError("Node projects require package.json in the working directory.")
    if node and args.requirements:
        raise ValueError("Node projects require an npm lockfile instead of --requirements.")
    if mode == "docker" and not (lockfile or args.requirements):
        supported = ("package-lock.json",) if node else PYTHON_LOCKS
        candidates = (present & set(UNSUPPORTED_LOCKS)) | (present & set(supported))
        if {"requirements.lock", "requirements.txt"} <= candidates:
            candidates.remove("requirements.txt")
        if len(candidates) > 1:
            raise ValueError(f"Ambiguous dependency lockfiles: {', '.join(sorted(candidates))}. Select --lockfile.")
        if candidates & set(UNSUPPORTED_LOCKS):
            raise ValueError(f"Unsupported dependency lockfile: {next(iter(candidates))}. Use npm or hashed pip locks.")
        if candidates:
            lockfile = (PurePosixPath(directory) / next(iter(candidates))).as_posix()
        elif node:
            raise ValueError("Node projects require npm package-lock.json for automatic setup.")
    downloads = args.allow_dependency_downloads
    if downloads is None:
        downloads = config.get("dependency_downloads", True)
    return (
        directory, mode, "Node" if node else "Python", lockfile,
        args.runner_image or config.get("runner_image"),
        args.test_command or config.get("test_command"),
        downloads,
    )
