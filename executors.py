import os
import subprocess
import sys
import tempfile
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Dict


class BaseExecutor(ABC):
    """Abstract base executor interface for running code against test assertions."""

    @abstractmethod
    def execute(self, code: str, test_code: str) -> Dict[str, Any]:
        """
        Executes code and test_code.

        Args:
            code: The Python implementation code.
            test_code: The pytest test suite code.

        Returns:
            Dict containing:
                - is_passed (bool): True if tests exit with code 0, False otherwise.
                - execution_logs (str): Standard output and error output from the runner.
        """
        pass


def _prepare_workspace(temp_dir: str, code: str, test_code: str) -> None:
    """Writes solution and test files into the workspace directory."""
    solution_file = Path(temp_dir) / "solution.py"
    test_file = Path(temp_dir) / "test_solution.py"

    # Make sure tests have convenient access to solution symbols
    test_header = "import sys, os\nsys.path.insert(0, os.path.abspath('.'))\nfrom solution import *\n\n"

    solution_file.write_text(code, encoding="utf-8")
    test_file.write_text(test_header + test_code, encoding="utf-8")


class LocalSubprocessExecutor(BaseExecutor):
    """Phase 1 Implementation: Executes code using subprocess on the local host."""

    def __init__(self, timeout: int = 15):
        self.timeout = timeout

    def execute(self, code: str, test_code: str) -> Dict[str, Any]:
        with tempfile.TemporaryDirectory() as temp_dir:
            _prepare_workspace(temp_dir, code, test_code)

            try:
                # Run pytest using the current python executable environment
                result = subprocess.run(
                    [sys.executable, "-m", "pytest", "-v", "test_solution.py"],
                    cwd=temp_dir,
                    capture_output=True,
                    text=True,
                    timeout=self.timeout,
                )
                output = (result.stdout or "") + ("\n" + result.stderr if result.stderr else "")
                is_passed = result.returncode == 0

            except subprocess.TimeoutExpired:
                output = f"Execution timed out after {self.timeout} seconds."
                is_passed = False
            except Exception as e:
                output = f"Execution error: {str(e)}"
                is_passed = False

            return {
                "is_passed": is_passed,
                "execution_logs": output.strip(),
            }


class DockerSandboxExecutor(BaseExecutor):
    """Phase 2 Implementation: Executes code inside an isolated Docker container."""

    def __init__(self, image: str = "wizcoder-runner:latest", timeout: int = 20):
        self.image = image
        self.timeout = timeout

    def execute(self, code: str, test_code: str) -> Dict[str, Any]:
        with tempfile.TemporaryDirectory() as temp_dir:
            _prepare_workspace(temp_dir, code, test_code)

            # Convert local temp directory to absolute normalized path for docker volume mount
            mount_path = os.path.abspath(temp_dir)

            cmd = [
                "docker",
                "run",
                "--rm",
                "--network", "none",            # Complete network isolation
                "--memory", "256m",             # Memory ceiling for safety
                "--cpus", "1.0",                # CPU limit
                "-v", f"{mount_path}:/app",     # Mount workspace to container
                "-w", "/app",
                self.image,
                "python", "-m", "pytest", "-v", "test_solution.py",
            ]

            try:
                result = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=self.timeout,
                )
                output = (result.stdout or "") + ("\n" + result.stderr if result.stderr else "")
                is_passed = result.returncode == 0

            except subprocess.TimeoutExpired:
                output = f"Docker execution timed out after {self.timeout} seconds."
                is_passed = False
            except Exception as e:
                output = f"Docker sandbox execution error: {str(e)}"
                is_passed = False

            return {
                "is_passed": is_passed,
                "execution_logs": output.strip(),
            }
