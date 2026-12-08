import os
from pathlib import Path
from unittest.mock import patch

import pytest

import agent
import main
from executors import DockerSandboxExecutor, LocalSubprocessExecutor, requirements_list

CODE = "def add(a, b):\n    return a + b\n"
TESTS = "from __future__ import annotations\nfrom solution import add\n\ndef test_add():\n    assert add(2, 3) == 5\n"


class Model:
    def __init__(self, solutions):
        self.solutions = iter(solutions)

    def with_structured_output(self, schema):
        return self

    def stream(self, messages):
        code, tests, *packages = next(self.solutions)
        yield agent.CodeGenerationOutput(
            reasoning="fixture", code=code, test_code=tests, requirements=packages[0] if packages else "",
        )


def test_local_future_import_and_skipped_only():
    runner = LocalSubprocessExecutor()
    assert runner.execute(CODE, TESTS)["is_passed"]
    skipped = "import pytest\n\n@pytest.mark.skip\ndef test_skipped():\n    pass\n"
    outcome = runner.execute(CODE, skipped)
    assert not outcome["is_passed"]
    assert outcome["counts"]["skipped"] == 1


def test_cli_preserves_last_good_file(tmp_path):
    target = tmp_path / "output.py"
    target.write_text("previous", encoding="utf-8")
    wrong = CODE.replace("a + b", "0")
    changed = TESTS.replace("== 5", "== 0")
    fixture = Model([(wrong, TESTS), (wrong, changed)])
    with patch.object(agent, "get_llm", return_value=fixture), patch.dict(os.environ, {"WIZCODER_MAX_ITERATIONS": "2"}):
        assert main.main(["--executor", "local", "--output", str(target), "write add"]) == 1
    assert target.read_text(encoding="utf-8") == "previous"


def test_valid_repair_keeps_acceptance_tests(tmp_path):
    target = tmp_path / "output.py"
    fixture = Model([(CODE.replace("a + b", "0"), TESTS), (CODE, "")])
    with patch.object(agent, "get_llm", return_value=fixture):
        assert main.main(["--executor", "local", "--output", str(target), "write add"]) == 0
    assert "return a + b" in target.read_text(encoding="utf-8")


def test_invalid_python_skips_execution():
    fixture = Model([("def broken(:", TESTS)])
    with patch.object(agent, "get_llm", return_value=fixture), patch.object(agent, "executor_for") as executor:
        outcome = agent.build_graph().invoke({
            "task": "fixture", "is_passed": False, "iteration": 0, "max_iterations": 1,
        })
    assert outcome["status"] == "invalid_python"
    executor.assert_not_called()


def test_requirements_reject_direct_references_and_pip_options():
    for line in ("example @ https://example.invalid/wheel", "--index-url=local"):
        with pytest.raises(ValueError):
            requirements_list(line)
    assert requirements_list("typing-extensions==4.12.2") == ["typing-extensions==4.12.2"]


@pytest.mark.skipif(not os.getenv("WIZCODER_DOCKER_TEST"), reason="enable when a runner image is available")
def test_docker_runner():
    runner = DockerSandboxExecutor(image=os.environ["WIZCODER_DOCKER_TEST"])
    outcome = runner.execute(CODE, TESTS)
    assert outcome["is_passed"], outcome["execution_logs"]
    assert outcome["counts"]["tests"] == 1


@pytest.mark.skipif(not os.getenv("WIZCODER_DOCKER_NETWORK_TEST"), reason="requires package downloads")
def test_docker_dependency_lives_in_test_container():
    runner = DockerSandboxExecutor(image=os.environ["WIZCODER_DOCKER_TEST"], allow_dependency_downloads=True)
    outcome = runner.execute(
        "from six import integer_types\n",
        "from solution import integer_types\n\ndef test_six():\n    assert isinstance(1, integer_types)\n",
        "six==1.17.0",
    )
    assert outcome["is_passed"], outcome["execution_logs"]



def test_bundle_exports_artifacts(tmp_path):
    target = tmp_path / "result.py"
    destination = tmp_path / "bundle"
    code = "from pathlib import Path\n\ndef produce():\n    Path('value.txt').write_text('fixture')\n"
    fixture = Model([(code, "from solution import produce\n\ndef test_produce():\n    produce()\n")])
    with patch.object(agent, "get_llm", return_value=fixture):
        assert main.main(["--executor", "local", "--output", str(target), "--bundle", str(destination),
                          "--artifact", "value.txt", "make value file"]) == 0
    assert (destination / "artifacts/value.txt").read_bytes() == b"fixture"
    assert (destination / "status.json").is_file()
    assert (destination / "test_solution.py").is_file()


@pytest.mark.skipif(not os.getenv("WIZCODER_DOCKER_TEST"), reason="runner image required")
def test_docker_artifact_copy():
    runner = DockerSandboxExecutor(image=os.environ["WIZCODER_DOCKER_TEST"])
    checks = "from pathlib import Path\n\ndef test_artifact():\n    Path('value.txt').write_bytes(b'fixture')\n"
    outcome = runner.execute("# fixture", checks, artifact_paths=["value.txt"])
    assert outcome["is_passed"], outcome["execution_logs"]
    assert outcome["artifacts"]["value.txt"] == b"fixture"



def test_local_runner_reports_missing_dependency_before_running_tests():
    outcome = LocalSubprocessExecutor().execute(
        "raise AssertionError('Must not execute')", TESTS, "wizcoder-test-package-missing==1.0",
    )
    assert outcome["status"] == "dependency_error"
    assert "wizcoder-test-package-missing==1.0" in outcome["execution_logs"]



@pytest.mark.skipif(not os.getenv("WIZCODER_DOCKER_NETWORK_TEST"), reason="requires PyPI downloads")
def test_generation_installs_a_missing_dependency_without_flags(tmp_path, monkeypatch):
    monkeypatch.setenv("WIZCODER_MAX_ITERATIONS", "2")
    code = "import humanize\n\ndef format_number(n):\n    return humanize.intcomma(n)\n"
    tests = """import socket
from solution import format_number


def test_format_number():
    assert format_number(10000) == '10,000'
    assert {name for _, name in socket.if_nameindex()} == {'lo'}
"""
    fixture = Model([(code, tests), (code, "", "humanize==4.11.0")])
    path = tmp_path / "answer.py"
    with patch.object(agent, "get_llm", return_value=fixture):
        assert main.main(["--executor", "docker", "--runner-image", os.environ["WIZCODER_DOCKER_TEST"],
                          "--output", str(path), "Format a number with humanize"]) == 0
    assert path.exists()
