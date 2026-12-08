"""Bounded output exports from generation runs."""

import io
import json
import os
import subprocess
import tarfile
import tempfile
from pathlib import Path
from threading import Timer

from workspace import relative_path, safe_path

MAX_ARTIFACT = 8_000_000


def validate_artifact_paths(paths):
    normalized = tuple(relative_path(path).as_posix() for path in paths)
    if len(normalized) > 5 or len(set(normalized)) != len(normalized):
        raise ValueError("Choose up to five distinct artifact paths.")
    return normalized


def local_artifact(root, name):
    path = safe_path(root, name)
    if not path.is_file() or path.stat().st_size > MAX_ARTIFACT:
        raise ValueError("Expected a file no larger than 8 MB.")
    with path.open("rb") as stream:
        return stream.read(MAX_ARTIFACT + 1)


def docker_artifact(container, name):
    with subprocess.Popen(["docker", "cp", f"{container}:/home/runner/project/{name}", "-"],
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
        timer = Timer(10, process.kill)
        timer.start()
        try:
            data = process.stdout.read(MAX_ARTIFACT + 65_536)
            if len(data) >= MAX_ARTIFACT + 65_536:
                process.kill()
                raise ValueError("Artifact exceeds the size limit.")
            if process.wait(timeout=2):
                raise ValueError("Docker could not read the artifact.")
        finally:
            timer.cancel()
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as archive:
        member = archive.next()
        if member is None or not member.isfile() or member.size > MAX_ARTIFACT:
            raise ValueError("Expected a regular file no larger than 8 MB.")
        return archive.extractfile(member).read()


def collect_artifacts(outcome, names, read):
    if not outcome["is_passed"] or not names:
        return outcome
    artifacts = {}
    for name in names:
        try:
            artifacts[name] = read(name)
            if len(artifacts[name]) > MAX_ARTIFACT:
                raise ValueError("Artifact exceeds the size limit.")
        except (OSError, subprocess.TimeoutExpired, tarfile.TarError, ValueError) as exc:
            return {
                **outcome, "status": "artifact_error", "is_passed": False,
                "execution_logs": f"{outcome['execution_logs']}\nArtifact {name}: {exc}",
            }
    return {**outcome, "artifacts": artifacts}


def export_bundle(destination, state):
    destination = Path(destination).absolute()
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        raise ValueError(f"Bundle destination already exists: {destination}")
    with tempfile.TemporaryDirectory(dir=destination.parent) as folder:
        staging = Path(folder) / "bundle"
        staging.mkdir()
        for name, text in (
            ("solution.py", state["code"]), ("test_solution.py", state["test_code"]),
            ("requirements.txt", state["requirements"]), ("execution.log", state["execution_logs"]),
            ("status.json", json.dumps({
                "status": state["status"], "iteration": state["iteration"],
                "counts": state.get("counts", {}),
            }, indent=2) + "\n"),
        ):
            (staging / name).write_text(text, encoding="utf-8")
        for name, data in state.get("artifacts", {}).items():
            path = safe_path(staging / "artifacts", name)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        os.rename(staging, destination)
