import json
import os
from unittest.mock import Mock, patch

import pytest

from dependencies import dependency_inputs, prepare_image, python_lock
from executors import DockerSandboxExecutor
from main import main
from repo_agent import Action
from workspace import git

SIX_HASH = "4721f391ed90541fddacab5acf947aa0d3dc7d27b2e1e8eda2be8970586c3274"
NPM_HASH = "sha512-41Cifkg6e8TylSpdtTpeLVMqvSBEVzTttHvERD741+pnZ8ANv0004MRL43QKPDlK9cGvNp6NZWZUBlbGXYxxng=="


@pytest.mark.parametrize("line", ["six>=1", "--index-url https://example.invalid", "six @ https://example.invalid/a.whl"])
def test_python_lock_requires_pins_and_hashes(line):
    with pytest.raises(ValueError):
        python_lock(f"{line} --hash=sha256:{SIX_HASH}".encode())


def test_python_lock_handles_pip_tools_grammar():
    content = f"# generated\nsix==1.17.0 \\\n    --hash=sha256:{SIX_HASH}\n    # via fixture\n"
    assert python_lock(content.encode()) == f"six==1.17.0 --hash=sha256:{SIX_HASH}\n".encode()


def node_fixture(path, *, resolved="https://registry.npmjs.org/is-number/-/is-number-7.0.0.tgz"):
    root = {"name": "wizcoder-fixture", "version": "1.0.0", "dependencies": {"is-number": "7.0.0"}}
    (path / "package.json").write_text(json.dumps({
        **root, "scripts": {"test": "node --test check.cjs", "preinstall": "exit 77"},
    }), encoding="utf-8")
    (path / "package-lock.json").write_text(json.dumps({
        "name": root["name"], "version": root["version"], "lockfileVersion": 3, "requires": True,
        "packages": {
            "": root,
            "node_modules/is-number": {"version": "7.0.0", "resolved": resolved, "integrity": NPM_HASH},
        },
    }), encoding="utf-8")
    (path / "number.cjs").write_bytes(b"module.exports = 0;\n")
    (path / "check.cjs").write_text("""
const assert = require('node:assert/strict');
const os = require('node:os');
assert.equal(require('is-number')(5), true);
assert.equal(require('./number.cjs'), 5);
assert.deepEqual(Object.keys(os.networkInterfaces()), ['lo']);
""", encoding="utf-8")


def test_node_lock_rejects_non_registry_entries(tmp_path):
    node_fixture(tmp_path, resolved="file:../outside")
    with pytest.raises(ValueError, match="public registry"):
        dependency_inputs(tmp_path, "package-lock.json", [])


def test_cache_miss_cannot_build_without_download_permission(tmp_path):
    (tmp_path / "requirements.lock").write_text(f"six==1.17.0 --hash=sha256:{SIX_HASH}", encoding="utf-8")
    inputs = dependency_inputs(tmp_path, "requirements.lock", [])
    calls = []

    def command(args, **kwargs):
        calls.append(args)
        return (0, "sha256:fixture") if "--format" in args else (1, "")

    with pytest.raises(ValueError, match="--allow-dependency-downloads"):
        prepare_image(command, "runner", inputs, allow_downloads=False)
    assert not any("build" in call for call in calls)


@pytest.mark.skipif(not os.getenv("WIZCODER_DOCKER_NETWORK_TEST"), reason="Docker registry access required")
def test_python_lock_builds_once_and_runs_offline(tmp_path):
    project = tmp_path / "project"
    project.mkdir(mode=0o755)
    (project / "requirements.lock").write_text(f"six==1.17.0 --hash=sha256:{SIX_HASH}", encoding="utf-8")
    (project / "test_dep.py").write_text("""
import socket
import six


def test_dependency_and_network():
    assert six.__version__ == '1.17.0'
    assert {name for _, name in socket.if_nameindex()} == {'lo'}
""", encoding="utf-8")
    options = {"image": os.environ["WIZCODER_DOCKER_TEST"], "lockfile": "requirements.lock"}
    online_setup = DockerSandboxExecutor(**options, allow_dependency_downloads=True)
    outcome = online_setup.run_tests(project)
    assert outcome["is_passed"], outcome["execution_logs"]
    offline = DockerSandboxExecutor(**options)
    outcome = offline.run_tests(project)
    assert outcome["is_passed"], outcome["execution_logs"]


@pytest.mark.skipif(not os.getenv("WIZCODER_NODE_TEST"), reason="Node runner and registry access required")
def test_node_lock_skips_install_scripts_and_runs_offline(tmp_path):
    project = tmp_path / "project"
    project.mkdir(mode=0o755)
    node_fixture(project)
    git(["init", "-q"], project)
    git(["add", "."], project)
    image = os.environ["WIZCODER_NODE_TEST"]
    model = Mock(spec=["with_structured_output"])
    model.with_structured_output.return_value.invoke.side_effect = [
        Action(action="replace_text", path="number.cjs", old="= 0", text="= 5"),
        Action(action="run_tests"),
        Action(action="reply", text="Corrected the number."),
    ]
    with patch("repo_cli.get_llm", return_value=model):
        assert main([
            "repo", "--project", str(project), "--runner-image", image, "--lockfile", "package-lock.json",
            "--allow-dependency-downloads", "--apply", "fix the number",
        ]) == 0
    assert (project / "number.cjs").read_text(encoding="utf-8").strip() == "module.exports = 5;"
    verified = DockerSandboxExecutor(image=image, lockfile="package-lock.json").run_test_command(project, "npm test")
    assert verified["is_passed"], verified["execution_logs"]



def test_cold_browser_runner_build_uses_only_bundled_recipes():
    from pathlib import Path

    from dependencies import BROWSER_RUNNER, PYTHON_RUNNER, ensure_builtin_runner

    built = []

    def command(args, **kwargs):
        if args[1:3] == ["image", "inspect"]:
            return 1, "Missing test image"
        context = Path(args[-1])
        assert sorted(path.name for path in context.iterdir()) == ["Dockerfile"]
        built.append((args[3], (context / "Dockerfile").read_text()))
        return 0, ""

    ensure_builtin_runner(command, BROWSER_RUNNER)
    assert [image for image, _ in built] == [PYTHON_RUNNER, BROWSER_RUNNER]
    assert "chromium-driver" in built[1][1]

@pytest.mark.parametrize("language", ["python", "node"])
def test_automatic_project_setup_and_applicable_patch(language, tmp_path, monkeypatch):
    """Use the real CLI and Docker command construction with a deterministic engine."""
    exercise_project(language, tmp_path, monkeypatch=monkeypatch)


@pytest.mark.skipif(not os.getenv("WIZCODER_REPO_DOCKER_TEST"), reason="Docker engine and registry access required")
@pytest.mark.parametrize("language", ["python", "node"])
def test_automatic_project_setup_real_docker(language, tmp_path):
    exercise_project(language, tmp_path)


def exercise_project(language, tmp_path, *, monkeypatch=None, live=False):
    from pathlib import Path
    from workspace import Workspace

    project = tmp_path / "project"
    project.mkdir()
    if language == "python":
        (project / "requirements.lock").write_text(
            f"six==1.17.0 --hash=sha256:{SIX_HASH}\n", encoding="utf-8",
        )
        (project / "number.py").write_text("from base import BASE\nNUMBER = BASE + 0\n", encoding="utf-8")
        (project / "base.py").write_text("BASE = 0\n", encoding="utf-8")
        (project / "test_number.py").write_text(
            "import socket\nimport six\nfrom base import BASE\nfrom number import NUMBER\n\n"
            "def test_number():\n    assert six.__version__ == '1.17.0'\n"
            "    assert {name for _, name in socket.if_nameindex()} == {'lo'}\n"
            "    assert BASE == 2\n    assert NUMBER == 5\n", encoding="utf-8",
        )
        files = ("base.py", "number.py")
    else:
        node_fixture(project)
        (project / "base.cjs").write_text("module.exports = 0;\n", encoding="utf-8")
        (project / "number.cjs").write_text("module.exports = require('./base.cjs') + 0;\n", encoding="utf-8")
        with (project / "check.cjs").open("a", encoding="utf-8") as stream:
            stream.write("assert.equal(require('./base.cjs'), 2);\n")
        files = ("base.cjs", "number.cjs")

    git(["init", "-q"], project)
    git(["add", "."], project)
    initial = [(project / name).read_bytes() for name in files]
    builds, checks = [], []
    images, containers = set(), {}
    if monkeypatch:
        def command(args, **kwargs):
            match args[1:3]:
                case ["image", "inspect"]:
                    image = args[-1]
                    return (0, f"fixture:{image}") if image in images else (1, "No such image")
                case ["build", *_]:
                    image = args[args.index("--tag") + 1]
                    context = Path(args[-1])
                    builds.append((image, set(path.name for path in context.iterdir())))
                    if image.startswith("wizcoder-deps:"):
                        assert args[args.index("--network") + 1] == "default"
                    images.add(image)
                case ["create", "--name"]:
                    assert args[args.index("--network") + 1] == "none"
                    assert any(arg.startswith("wizcoder-deps:") and arg in images for arg in args)
                    mount = args[args.index("--mount") + 1]
                    source, target = mount.removeprefix("type=bind,source=").split(",target=")
                    assert target == "/input,readonly"
                    staged = Path(source)
                    passed = "= 2" in (staged / files[0]).read_text() and "+ 3" in (staged / files[1]).read_text()
                    checks.append(passed)
                    containers[args[3]] = passed
                case ["start", "-a"]:
                    return (0, "passed") if containers[args[-1]] else (1, "seeded failure")
                case ["inspect", "--format"]:
                    return 0, "0" if containers[args[-1]] else "1"
                case ["cp", _]:
                    failures = 0 if containers[args[2].split(":", 1)[0]] else 1
                    Path(args[-1]).write_text(f'<testsuite tests="1" failures="{failures}"/>')
            return 0, ""

        monkeypatch.setattr("executors.run_command", command)

    model = Mock(spec=["with_structured_output"])
    model.with_structured_output.return_value.invoke.side_effect = [
        Action(action="run_tests"),
        Action(action="replace_text", path=files[0], old="= 0", text="= 2"),
        Action(action="replace_text", path=files[1], old="+ 0", text="+ 3"),
        Action(action="run_tests"),
        Action(action="reply", text="Fixed the base and offset."),
    ]
    proposed = tmp_path / "proposed.patch"
    args = ["repo", "--project", str(project), "--patch", str(proposed),
            "The exported number should be 5 using a base of 2. Fix the base and number modules and run the tests."]
    if live:
        status = main(args)
    else:
        with patch("repo_cli.get_llm", return_value=model):
            status = main(args)
    assert status == 0
    assert [(project / name).read_bytes() for name in files] == initial
    patch_data = proposed.read_bytes()
    assert all(name.encode() in patch_data for name in files)
    (tmp_path / "workspace").mkdir()
    Workspace(project, tmp_path / "workspace").apply(patch_data)
    if not live:
        assert "= 2" in (project / files[0]).read_text()
        assert "+ 3" in (project / files[1]).read_text()
    if monkeypatch:
        assert checks == [False, True]
        dependency_builds = [files for image, files in builds if image.startswith("wizcoder-deps:")]
        assert dependency_builds == [
            {"Dockerfile", "requirements.txt"} if language == "python"
            else {"Dockerfile", "package.json", "package-lock.json"}
        ]


@pytest.mark.skipif(not os.getenv("WIZCODER_REPO_LIVE_TEST"), reason="Live provider and Docker engine required")
def test_automatic_project_setup_live_model(tmp_path):
    exercise_project("python", tmp_path, live=True)

def test_project_config_and_cli_precedence(tmp_path):
    from main import add_runner_options
    from repo_cli import add_project_options, runner_settings
    import argparse

    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "requirements.lock").write_text(
        f"six==1.17.0 --hash=sha256:{SIX_HASH}\n", encoding="utf-8",
    )
    (tmp_path / "wizcoder.toml").write_text(
        'working_directory = "app"\nexecutor = "docker"\nrunner_image = "project:latest"\n'
        'dependency_downloads = false\ntest_command = "pytest -q"\n', encoding="utf-8",
    )
    parser = argparse.ArgumentParser()
    add_runner_options(parser, repo_mode=True)
    add_project_options(parser)
    executor, _, check, key = runner_settings(parser.parse_args([]), tmp_path)
    assert (executor.directory, executor.lockfile, executor.image, executor.allow_dependency_downloads, check) == (
        "app", "app/requirements.lock", "project:latest", False, "pytest -q",
    )
    executor, _, check, override = runner_settings(parser.parse_args([
        "--runner-image", "cli:latest", "--allow-dependency-downloads", "--test-command", "pytest -x",
    ]), tmp_path)
    assert (executor.image, executor.allow_dependency_downloads, check) == ("cli:latest", True, "pytest -x")
    assert key != override
