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
