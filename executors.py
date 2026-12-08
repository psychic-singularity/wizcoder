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


MODULE_NOT_FOUND_RE = re.compile(
    r"(?:ModuleNotFoundError|ImportError):\s+No module named ['\"]([^'\"]+)['\"]"
)

# Common import names that differ from pip package names
# shortcut: static top mismatches, upgrade to pypi search or importlib metadata if long-tail packages fail
IMPORT_TO_PIP = {
    "bs4": "beautifulsoup4",
    "cv2": "opencv-python",
    "sklearn": "scikit-learn",
    "yaml": "pyyaml",
    "PIL": "pillow",
    "dotenv": "python-dotenv",
    "dateutil": "python-dateutil",
    "google.generativeai": "google-generativeai",
}


def extract_missing_package(logs: str) -> str | None:
    """Extracts pip package name from ModuleNotFoundError or ImportError traceback."""
    match = MODULE_NOT_FOUND_RE.search(logs)
    if not match:
        return None
    full_mod = match.group(1).strip()
    if full_mod in IMPORT_TO_PIP:
        return IMPORT_TO_PIP[full_mod]
    raw_mod = full_mod.split(".")[0]
    if not raw_mod or raw_mod in ("solution", "test_solution"):
        return None
    return IMPORT_TO_PIP.get(raw_mod, raw_mod)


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

            all_pkgs = set(p.strip() for p in requirements.splitlines() if p.strip())
            if all_pkgs:
                subprocess.run(
                    [sys.executable, "-m", "pip", "install", "-q"] + list(all_pkgs),
                    cwd=temp_dir, capture_output=True, timeout=60,
                )

            attempted_installs = set()
            max_retries = 3

            for _ in range(max_retries + 1):
                try:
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
                    break
                except Exception as e:
                    output = f"Execution error: {str(e)}"
                    is_passed = False
                    break

                if is_passed:
                    break

                missing_pkg = extract_missing_package(output)
                if not missing_pkg or missing_pkg in attempted_installs:
                    break

                attempted_installs.add(missing_pkg)
                print(f"[AUTO-INSTALL] Detected missing dependency '{missing_pkg}'. Installing via pip...", flush=True)
                install_res = subprocess.run(
                    [sys.executable, "-m", "pip", "install", "-q", missing_pkg],
                    cwd=temp_dir, capture_output=True, text=True, timeout=60,
                )
                if install_res.returncode == 0:
                    all_pkgs.add(missing_pkg)
                else:
                    err = install_res.stderr.strip() or install_res.stdout.strip()
                    output += f"\n[AUTO-INSTALL FAILED] Failed to install '{missing_pkg}': {err}"
                    break

            return {
                "is_passed": is_passed,
                "execution_logs": output.strip(),
                "requirements": "\n".join(sorted(all_pkgs)),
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

            mount_path = os.path.abspath(temp_dir)
            all_pkgs = set(p.strip() for p in requirements.splitlines() if p.strip())

            if all_pkgs:
                install_cmd = ["docker", "run", "--rm",
                               "-v", f"{mount_path}:/app", "-w", "/app",
                               self.image,
                               "pip", "install", "-q"] + list(all_pkgs)
                subprocess.run(install_cmd, capture_output=True, timeout=60)

            cmd = [
                "docker",
                "run",
                "--rm",
            ]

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

            attempted_installs = set()
            max_retries = 3

            for _ in range(max_retries + 1):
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
                    break
                except Exception as e:
                    output = f"Docker sandbox execution error: {str(e)}"
                    is_passed = False
                    break

                if is_passed:
                    break

                missing_pkg = extract_missing_package(output)
                if not missing_pkg or missing_pkg in attempted_installs:
                    break

                attempted_installs.add(missing_pkg)
                print(f"[AUTO-INSTALL] Docker: Detected missing dependency '{missing_pkg}'. Installing via pip...", flush=True)
                install_cmd = [
                    "docker", "run", "--rm",
                    "-v", f"{mount_path}:/app", "-w", "/app",
                    self.image,
                    "pip", "install", "-q", missing_pkg,
                ]
                install_res = subprocess.run(install_cmd, capture_output=True, text=True, timeout=60)
                if install_res.returncode == 0:
                    all_pkgs.add(missing_pkg)
                else:
                    err = install_res.stderr.strip() or install_res.stdout.strip()
                    output += f"\n[AUTO-INSTALL FAILED] Docker failed to install '{missing_pkg}': {err}"
                    break

            return {
                "is_passed": is_passed,
                "execution_logs": output.strip(),
                "requirements": "\n".join(sorted(all_pkgs)),
            }


if __name__ == "__main__":
    # Assert self-checks for regex parser
    assert extract_missing_package("E   ModuleNotFoundError: No module named 'bs4'") == "beautifulsoup4"
    assert extract_missing_package("ImportError: No module named 'cv2'") == "opencv-python"
    assert extract_missing_package("ModuleNotFoundError: No module named 'sklearn.metrics'") == "scikit-learn"
    assert extract_missing_package("ModuleNotFoundError: No module named 'google.generativeai'") == "google-generativeai"
    assert extract_missing_package("ModuleNotFoundError: No module named 'solution'") is None
    assert extract_missing_package("AssertionError: assert 1 == 2") is None
    print("[PASS] extract_missing_package self-checks passed.")
