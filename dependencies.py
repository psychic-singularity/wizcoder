"""Prepare reusable, lockfile-specific Docker images without mounting project source."""

import hashlib
import json
import re
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from packaging.requirements import Requirement

from workspace import relative_path, safe_path

PYTHON_RUNNER = "wizcoder-runner:latest"
BROWSER_RUNNER = "wizcoder-browser:latest"
NODE_RUNNER = "wizcoder-node:latest"
BUILTIN_RUNNER_FILES = {
    PYTHON_RUNNER: "Dockerfile", BROWSER_RUNNER: "Dockerfile.browser", NODE_RUNNER: "Dockerfile.node",
}

IMAGE_HEADER = "ARG BASE_IMAGE\nFROM ${BASE_IMAGE}\nUSER root\n"
PYTHON_SETUP = (
    "COPY requirements.txt /tmp/wizcoder-requirements.txt\n"
    "RUN python -m pip --isolated install --no-cache-dir --only-binary=:all: "
    "--target /opt/wizcoder-python {options}-r /tmp/wizcoder-requirements.txt\n"
    "ENV PYTHONPATH=/opt/wizcoder-python\n"
)
NODE_SETUP = (
    "WORKDIR /opt/wizcoder-node\n"
    "COPY package.json package-lock.json ./\n"
    "RUN npm ci --ignore-scripts --no-audit --no-fund --registry=https://registry.npmjs.org/\n"
    "WORKDIR /home/runner\n"
)
IMAGE_FOOTER = "USER runner\n"
HASH = re.compile(r"--hash=sha256:[a-fA-F0-9]{64}")
MAX_MANIFEST_BYTES = 5_000_000


def manifest_bytes(root, path):
    path = safe_path(root, path)
    if not path.is_file() or path.stat().st_size > MAX_MANIFEST_BYTES:
        raise ValueError(f"Expected a manifest file under 5 MB: {path.name}")
    return path.read_bytes()


def python_lock(content):
    lines = re.sub(r"\\\r?\n", " ", content.decode("utf-8")).splitlines()
    packages = []
    for raw in lines:
        line = raw.partition("#")[0].strip()
        if not line:
            continue
        requirement_text, *hash_args = re.split(r"\s+(?=--hash=)", line)
        requirement = Requirement(requirement_text)
        specifiers = list(requirement.specifier)
        if (
            requirement.url or len(specifiers) != 1 or specifiers[0].operator != "=="
            or "*" in specifiers[0].version or not hash_args
            or not all(HASH.fullmatch(value.strip()) for value in hash_args)
        ):
            raise ValueError("Python lock entries need an exact == version and one or more --hash=sha256: values.")
        packages.append(" ".join((str(requirement), *(value.strip() for value in hash_args))))
    return ("\n".join(packages) + "\n").encode("utf-8")


def node_manifest(root, lock_path):
    manifest = manifest_bytes(root, lock_path.with_name("package.json").as_posix())
    lock = manifest_bytes(root, lock_path.as_posix())
    project, data = json.loads(manifest), json.loads(lock)
    if not isinstance(project, dict) or not isinstance(data, dict):
        raise ValueError("Expected npm package and lock objects.")
    entries = data.get("packages")
    if project.get("workspaces") or data.get("lockfileVersion") not in (2, 3) or not isinstance(entries, dict):
        raise ValueError("The npm runner requires a v2 or v3 package-lock without workspaces.")
    for name, package in entries.items():
        if not name:
            continue
        if not isinstance(package, dict):
            raise ValueError(f"Invalid npm lock entry: {name}")
        resolved = package.get("resolved")
        integrity = package.get("integrity")
        if not isinstance(resolved, str) or not isinstance(integrity, str):
            raise ValueError(f"npm lock entry is missing its registry URL or integrity hash: {name}")
        destination = urlsplit(resolved)
        relative_path(name)
        if (
            not name.startswith("node_modules/") or package.get("link")
            or destination.scheme != "https" or destination.netloc != "registry.npmjs.org"
            or not re.match(r"^sha(256|384|512)-[A-Za-z0-9+/]", integrity)
        ):
            raise ValueError(f"npm lock entry must have a public registry tarball and integrity hash: {name}")
    return {"package.json": manifest, "package-lock.json": lock}


def dependency_inputs(root, lockfile, packages):
    if not lockfile:
        if not packages:
            return None
        return PYTHON_SETUP.format(options=""), {"requirements.txt": ("\n".join(packages) + "\n").encode("utf-8")}
    path = relative_path(lockfile)
    if path.name == "package-lock.json":
        return NODE_SETUP, node_manifest(root, path)
    return PYTHON_SETUP.format(options="--require-hashes "), {
        "requirements.txt": python_lock(manifest_bytes(root, path.as_posix())),
    }


def ensure_builtin_runner(run_command, image):
    recipe = BUILTIN_RUNNER_FILES.get(image)
    if recipe is None:
        return
    status, detail = run_command(["docker", "image", "inspect", "--format", "{{.Id}}", image], timeout=15)
    if status == 0:
        return
    if "permission denied" in detail.lower():
        raise ValueError(f"Docker runner unavailable: {detail}")
    if image in {BROWSER_RUNNER, NODE_RUNNER}:
        ensure_builtin_runner(run_command, PYTHON_RUNNER)
    print(f"[SETUP] Building {image} for the first time...", flush=True)
    # Send only the project-owned runner recipe. No checkout or generated code is mounted.
    with tempfile.TemporaryDirectory() as folder:
        dockerfile = Path(folder) / "Dockerfile"
        dockerfile.write_bytes(Path(__file__).with_name(recipe).read_bytes())
        status, logs = run_command(["docker", "build", "--tag", image, folder], timeout=420)
    if status:
        raise ValueError(f"Could not build runner {image}: {logs}")


def prepare_image(run_command, base, inputs, *, allow_downloads):
    if inputs is None:
        return base
    setup, files = inputs
    status, base_id = run_command(["docker", "image", "inspect", "--format", "{{.Id}}", base], timeout=15)
    if status:
        raise ValueError(f"Runner image {base!r} is unavailable locally. Build or pull it first.\n{base_id}")
    dockerfile = IMAGE_HEADER + setup + IMAGE_FOOTER
    fingerprint = hashlib.sha256((base_id + "\n" + dockerfile).encode("utf-8"))
    for name, content in sorted(files.items()):
        fingerprint.update(name.encode("utf-8") + b"\0" + hashlib.sha256(content).digest())
    image = f"wizcoder-deps:{fingerprint.hexdigest()[:40]}"
    status, _ = run_command(["docker", "image", "inspect", image], timeout=15)
    if status == 0:
        return image
    if not allow_downloads:
        raise ValueError("Dependencies are not cached. Re-run with --allow-dependency-downloads to prepare them.")
    print("[SETUP] Installing dependencies in Docker...", flush=True)
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        (root / "Dockerfile").write_text(dockerfile, encoding="utf-8")
        for name, content in files.items():
            (root / name).write_bytes(content)
        status, logs = run_command([
            "docker", "build", "--network", "default", "--build-arg", f"BASE_IMAGE={base}",
            "--tag", image, str(root),
        ], timeout=240)
    if status:
        raise ValueError(f"Dependency setup failed:\n{logs}")
    return image
