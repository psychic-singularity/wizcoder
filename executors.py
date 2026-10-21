import os
import re
import subprocess
import sys
import tempfile
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Dict


class BaseExecutor(ABC):
    """Abstract base executor interface for running code against test assertions."""

    @abstractmethod
    def execute(self, code: str, test_code: str, requirements: str = "") -> Dict[str, Any]:
        """
        Executes code and test_code.

        Args:
            code: The Python implementation code.
            test_code: The pytest test suite code.
            requirements: Pip package names to install before running, one per line.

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

    # Replace any hallucinated imports like `from your_script_file import ...`
    cleaned_test_code = re.sub(
        r'from\s+(?:your_script_file|your_script|script)\s+import',
        'from solution import',
        test_code
    )

    solution_file.write_text(code, encoding="utf-8")
    test_file.write_text(test_header + cleaned_test_code, encoding="utf-8")


class LocalSubprocessExecutor(BaseExecutor):
    """Phase 1 Implementation: Executes code using subprocess on the local host."""

    def __init__(self, timeout: int = 20, needs_network: bool = False):
        self.timeout = timeout if not needs_network else max(timeout, 60)
        self.needs_network = needs_network

    def execute(self, code: str, test_code: str, requirements: str = "") -> Dict[str, Any]:
        with tempfile.TemporaryDirectory() as temp_dir:
            _prepare_workspace(temp_dir, code, test_code)

            # Install any required packages
            pkgs = [p.strip() for p in requirements.splitlines() if p.strip()]
            if pkgs:
                subprocess.run(
                    [sys.executable, "-m", "pip", "install", "-q"] + pkgs,
                    cwd=temp_dir, capture_output=True, timeout=60,
                )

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

    def __init__(self, image: str = "wizcoder-runner:latest", timeout: int = 20, needs_network: bool = False):
        self.image = image
        self.timeout = timeout if not needs_network else max(timeout, 30)
        self.needs_network = needs_network

    def execute(self, code: str, test_code: str, requirements: str = "") -> Dict[str, Any]:
        with tempfile.TemporaryDirectory() as temp_dir:
            _prepare_workspace(temp_dir, code, test_code)

            # Convert local temp directory to absolute normalized path for docker volume mount
            mount_path = os.path.abspath(temp_dir)
            pkgs = [p.strip() for p in requirements.splitlines() if p.strip()]

            # Install requirements inside container if needed (requires network)
            if pkgs:
                install_cmd = ["docker", "run", "--rm",
                               "-v", f"{mount_path}:/app", "-w", "/app",
                               self.image,
                               "pip", "install", "-q"] + pkgs
                subprocess.run(install_cmd, capture_output=True, timeout=60)

            cmd = [
                "docker",
                "run",
                "--rm",
            ]

            # Allow network access for web scraping / Selenium tasks
            if not self.needs_network:
                cmd += ["--network", "none"]

            cmd += [
                "--memory", "512m" if self.needs_network else "256m",
                "--cpus", "1.0",
                "-v", f"{mount_path}:/app",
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
