import os
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from xml.etree import ElementTree

from packaging.requirements import Requirement

from artifacts import collect_artifacts, docker_artifact, local_artifact, validate_artifact_paths


def run_command(args, *, cwd=None, env=None, timeout=60):
    # Keep the tail of output for diagnostics without buffering the full log in RAM.
    with tempfile.TemporaryFile() as log:
        completed = subprocess.run(
            args, cwd=cwd, env=env, stdout=log, stderr=subprocess.STDOUT,
            timeout=timeout, check=False,
        )
        log.seek(max(0, log.tell() - 16_384))
        return completed.returncode, log.read().decode("utf-8", errors="replace").strip()


def result(status, logs, **details):
    return {"status": status, "is_passed": status == "passed", "execution_logs": logs, **details}


def test_result(code, logs, report):
    try:
        if report.is_symlink() or report.stat().st_size > 4_000_000:
            return result("runner_error", "Test report exceeded the size limit.")
        root = ElementTree.parse(report).getroot()
        suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
        counts = {key: sum(int(suite.get(key, "0")) for suite in suites)
                  for key in ("tests", "failures", "errors", "skipped")}
    except (OSError, ElementTree.ParseError, ValueError):
        return result("runner_error" if code == 0 else "test_failure", logs or "Pytest produced no test report.")
    passed = counts["tests"] - counts["failures"] - counts["errors"] - counts["skipped"]
    if code == 0 and passed > 0 and counts["failures"] == counts["errors"] == 0:
        return result("passed", logs, counts=counts)
    if code == 0:
        logs += "\nVerification requires at least one passing test."
    return result("test_failure", logs, counts=counts)


def requirements_list(requirements):
    packages = []
    for line in requirements.splitlines():
        if line.strip():
            requirement = Requirement(line)
            if requirement.url:
                raise ValueError("Dependencies must use package names and version specifiers.")
            packages.append(str(requirement))
    return packages


class BaseExecutor:
    def execute(self, code, test_code, requirements="", *, artifact_paths=()):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "project"
            root.mkdir(mode=0o755)
            root.chmod(0o755)
            (root / "solution.py").write_text(code, encoding="utf-8")
            (root / "test_solution.py").write_text(test_code, encoding="utf-8")
            return self.run_tests(root, ("test_solution.py",), requirements, artifact_paths=artifact_paths)


class LocalSubprocessExecutor(BaseExecutor):
    """Explicitly trusted use with dependencies already installed by the operator."""

    def __init__(self, timeout=20):
        self.timeout = timeout

    def run_tests(self, root, paths=(), requirements="", *, artifact_paths=()):
        del requirements  # Host dependencies are managed by the operator.
        names = validate_artifact_paths(artifact_paths)
        with tempfile.TemporaryDirectory() as folder:
            report = Path(folder) / "report.xml"
            env = {key: val for key, val in os.environ.items() if key.upper() in {
                "PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "HOME",
                "USERPROFILE", "LANG", "LC_ALL",
            }}
            try:
                code, logs = run_command(
                    [sys.executable, "-m", "pytest", f"--junitxml={report}", "--", *paths],
                    cwd=root, env=env, timeout=self.timeout,
                )
                return collect_artifacts(test_result(code, logs, report), names,
                                         lambda name: local_artifact(root, name))
            except subprocess.TimeoutExpired:
                return result("timeout", f"Host tests timed out after {self.timeout} seconds.")
            except OSError as exc:
                return result("runner_error", str(exc))


class DockerSandboxExecutor(BaseExecutor):
    def __init__(self, image="wizcoder-runner:latest", timeout=60, allow_network=False):
        self.image = image
        self.timeout = timeout
        self.allow_network = allow_network

    def run_tests(self, root, paths=(), requirements="", *, artifact_paths=()):
        try:
            packages = requirements_list(requirements)
            names = validate_artifact_paths(artifact_paths)
        except ValueError as exc:
            return result("dependency_error", str(exc))
        if packages and not self.allow_network:
            return result("dependency_error", "Dependency downloads require --allow-network or a prebuilt image.")
        report_path = "/home/runner/pytest-report.xml"
        script = (
            "import os, shutil, subprocess, sys\n"
            "count = int(sys.argv[1])\n"
            "if count:\n"
            "    status = subprocess.call([sys.executable, '-m', 'pip', '--isolated', 'install', "
            "'--only-binary=:all:', '--user', '--', *sys.argv[2:2 + count]])\n"
            "    if status:\n"
            "        sys.exit(93)\n"
            "shutil.copytree('/input', '/home/runner/project')\n"
            "os.chdir('/home/runner/project')\n"
            "os.execv(sys.executable, [sys.executable, '-m', 'pytest', "
            f"    '--junitxml={report_path}', '--', *sys.argv[2 + count:]])\n"
        )
        return self.run_container(root, ["python", "-c", script, str(len(packages)), *packages, *paths],
                                  report_path=report_path, allow_network=self.allow_network, artifact_paths=names)

    def run_shell(self, root, command):
        script = (
            "import os, shutil, sys\n"
            "shutil.copytree('/input', '/home/runner/project')\n"
            "os.chdir('/home/runner/project')\n"
            "os.execv('/bin/bash', ['/bin/bash', '--noprofile', '--norc', '-c', sys.argv[1]])\n"
        )
        return self.run_container(root, ["python", "-c", script, command])

    def run_container(self, root, command, *, report_path=None, allow_network=False, artifact_paths=()):
        name = f"wizcoder-{uuid.uuid4().hex}"
        mount = f"type=bind,source={Path(root).resolve()},target=/input,readonly"
        network = "bridge" if allow_network else "none"
        try:
            code, logs = run_command([
                "docker", "create", "--name", name, "--pull", "never", "--network", network,
                "--memory", "768m", "--cpus", "1", "--pids-limit", "256", "--init",
                "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                "--log-opt", "max-size=1m", "--log-opt", "max-file=1",
                "--mount", mount, "--user", "10001:10001", self.image, *command,
            ], timeout=15)
            if code:
                return result("runner_error", logs)
            code, logs = run_command(["docker", "start", "-a", name], timeout=self.timeout)
            status, exit_code = run_command(
                ["docker", "inspect", "--format", "{{.State.ExitCode}}", name], timeout=10,
            )
            if status or not exit_code.isdecimal():
                return result("runner_error", logs or exit_code)
            if not report_path:
                return result("passed" if code == int(exit_code) == 0 else "command_failure", logs)
            if int(exit_code) == 93:
                return result("dependency_error", logs)
            with tempfile.TemporaryDirectory() as folder:
                report = Path(folder) / "report.xml"
                copied, copy_logs = run_command(["docker", "cp", f"{name}:{report_path}", str(report)], timeout=10)
                if copied:
                    return result("runner_error", logs or copy_logs)
                return collect_artifacts(test_result(code or int(exit_code), logs, report),
                                         artifact_paths, lambda path: docker_artifact(name, path))
        except subprocess.TimeoutExpired:
            try:
                _, recent = run_command(["docker", "logs", "--tail", "40", name], timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                recent = ""
            return result("timeout", f"Docker run timed out after {self.timeout} seconds.\n{recent}".strip())
        except OSError as exc:
            return result("runner_error", str(exc))
        finally:
            try:
                run_command(["docker", "rm", "-f", name], timeout=10)
            except (OSError, subprocess.TimeoutExpired):
                pass


def executor_for(mode, *, allow_network=False, image="wizcoder-runner:latest"):
    if mode == "docker":
        return DockerSandboxExecutor(image=image, allow_network=allow_network)
    if mode == "local":
        return LocalSubprocessExecutor()
    raise ValueError(f"Unknown executor {mode!r}. Choose docker or local.")
