import ast
import os
import re
import sys

# Ensure UTF-8 output encoding on Windows consoles
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

from executors import LocalSubprocessExecutor, DockerSandboxExecutor
from langgraph.graph import StateGraph, END
from dotenv import load_dotenv
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_groq import ChatGroq
try:
    from langchain_ollama import ChatOllama
except ImportError:
    ChatOllama = None
from pydantic import BaseModel, Field

from state import GraphState

load_dotenv()

OPENROUTER_DEFAULT_MODEL = "particle-ai/particle-1:free"

MAX_ITERATIONS = int(os.getenv("WIZCODER_MAX_ITERATIONS", "3"))


class CodeGenerationOutput(BaseModel):
    """Pydantic schema enforcing structured code and unit test output from the LLM."""
    reasoning: str = Field(description="Step-by-step explanation of the solution or bug fix.")
    code: str = Field(description="Complete Python implementation code (functions, classes). NEVER put pytest test functions or 'import pytest' in this field. DO NOT wrap with markdown backticks (```).")
    test_code: str = Field(description="Complete pytest assertion functions testing the implementation. Must contain test functions (def test_...()). DO NOT import your_script_file; symbols from code are already in scope. DO NOT wrap with markdown backticks (```).")
    requirements: str = Field(default="", description="Pip package names needed by the code, one per line. Omit standard library modules.")
    needs_network: bool = Field(default=False, description="True if the code needs internet access (e.g. web scraping, API calls).")


def _clean_code_fences(code: str) -> str:
    """Strips markdown code fences (```python ... ```) if included by the LLM."""
    if not code:
        return ""
    cleaned = code.strip()
    match = re.match(r"^```(?:[a-zA-Z0-9_-]+)?\r?\n(.*?)\r?\n```$", cleaned, re.DOTALL)
    if match:
        return match.group(1).strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        return "\n".join(lines).strip()
    return cleaned


def get_llm():
    """
    Initializes the LLM based on the LLM_PROVIDER environment variable.

    Supported providers:
        - "groq"   → Groq cloud (Qwen 3.8 27B or Llama 3.3). Needs GROQ_API_KEY.
        - "gemini" → Google Gemini. Needs GEMINI_API_KEY or GOOGLE_API_KEY.
        - "ollama" → Local Ollama server. Needs Ollama running locally. No API key needed.

    Configure via .env:
        LLM_PROVIDER=groq          # or "gemini", "openrouter", or "ollama"
        GROQ_MODEL=qwen/qwen3.8-27b
        GEMINI_MODEL=gemini-3.5-flash-lite
        OPENROUTER_MODEL=particle-ai/particle-1:free
        OLLAMA_MODEL=qwen2.5-coder:14b
        OLLAMA_BASE_URL=http://localhost:11434
    """
    provider = os.getenv("LLM_PROVIDER", "groq").lower()

    if provider == "groq":
        api_key = os.getenv("GROQ_API_KEY")
        if not api_key:
            raise ValueError("Missing GROQ_API_KEY in environment or .env file.")
        model_name = os.getenv("GROQ_MODEL", "qwen/qwen3.8-27b")
        return ChatGroq(
            model=model_name,
            api_key=api_key,
            temperature=0.1,
            max_retries=3,
            max_tokens=8192,
        )
    elif provider == "gemini":
        api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
        if not api_key:
            raise ValueError("Missing GEMINI_API_KEY or GOOGLE_API_KEY in environment or .env file.")
        model_name = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
        return ChatGoogleGenerativeAI(
            model=model_name,
            google_api_key=api_key,
            temperature=0.1,
            max_retries=3,
        )
    elif provider == "openrouter":
        api_key = os.getenv("OPENROUTER_API_KEY", "").strip()
        if not api_key:
            raise ValueError("Missing OPENROUTER_API_KEY in environment or .env file.")

        from langchain_openrouter import ChatOpenRouter

        model_name = os.getenv("OPENROUTER_MODEL", "").strip() or OPENROUTER_DEFAULT_MODEL
        return ChatOpenRouter(
            model=model_name,
            api_key=api_key,
            temperature=0.1,
            max_tokens=8192,
            timeout=120_000,
            max_retries=1,
            openrouter_provider={"require_parameters": True},
            profile={"max_input_tokens": 1_048_576} if model_name == OPENROUTER_DEFAULT_MODEL else None,
        )
    elif provider == "ollama":
        if ChatOllama is None:
            raise ImportError("langchain-ollama is not installed. Run: pip install langchain-ollama")
        model_name = os.getenv("OLLAMA_MODEL", "qwen2.5-coder:14b")
        base_url = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")
        return ChatOllama(
            model=model_name,
            base_url=base_url,
            temperature=0.1,
            num_predict=8192,
        )
    else:
        raise ValueError(f"Unknown LLM_PROVIDER '{provider}'. Supported: 'groq', 'gemini', 'openrouter', 'ollama'.")


def _validate_python(source: str, label: str) -> str | None:
    """Try to parse source as Python; return an error string if it fails, else None."""
    try:
        ast.parse(source)
        return None
    except SyntaxError as e:
        return f"[{label}] SyntaxError at line {e.lineno}: {e.msg}"


def generate_or_fix_code(state: GraphState) -> dict:
    """
    Node 1: Generates initial code + tests, or analyzes execution_logs to fix errors.

    Args:
        state: The current GraphState containing task, iteration, and logs.

    Returns:
        Dict with updated 'code' and 'test_code'.
    """
    task = state["task"]
    iteration = state.get("iteration", 0)
    current_code = state.get("code", "")
    current_tests = state.get("test_code", "")
    execution_logs = state.get("execution_logs", "")

    print("\n" + "=" * 65, flush=True)
    if iteration == 0:
        print(f" [ITERATION {iteration + 1}/{MAX_ITERATIONS}] Generating solution from requirements...", flush=True)
    else:
        print(f" [ITERATION {iteration + 1}/{MAX_ITERATIONS}] Self-correction: Analyzing test failures & fixing code...", flush=True)
    print("=" * 65, flush=True)

    llm = get_llm()
    structured_llm = llm.with_structured_output(CodeGenerationOutput)

    if iteration == 0:
        # First iteration: Initial generation from user requirement
        system_prompt = (
            "You are an expert Python developer and test engineer. "
            "Write a clean, self-contained Python solution and comprehensive pytest test functions "
            "for the requested task. Do not include markdown code block syntax inside the json values. "
            "In the requirements field, list any pip packages your code needs (one per line). Omit standard library modules.\n\n"
            "For web scraping tasks, prefer Selenium with headless Chrome over requests+BeautifulSoup "
            "because many modern sites render content via JavaScript. "
            "Standard modern Selenium setup boilerplate (Selenium 4.6+ manages drivers natively):\n"
            "  from selenium import webdriver\n"
            "  from selenium.webdriver.chrome.options import Options\n"
            "  options = Options()\n"
            "  options.add_argument('--headless')\n"
            "  options.add_argument('--no-sandbox')\n"
            "  options.add_argument('--disable-dev-shm-usage')\n"
            "  options.add_argument('user-agent=Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36')\n"
            "  driver = webdriver.Chrome(options=options)\n"
            "Always call driver.quit() in a finally block. "
            "Use WebDriverWait for dynamic content. "
            "Do NOT use webdriver_manager or ChromeDriverManager; Selenium manages drivers automatically. "
            "When using Selenium, list 'selenium' in requirements and set needs_network to true."
        )
        user_prompt = f"Task: {task}"
    else:
        # Subsequent iterations: Debug and fix based on pytest error logs
        system_prompt = (
            "You are an expert Python debugging engineer. "
            "The previous code or tests failed with errors during execution. "
            "Analyze the failure logs, identify the root cause, and produce fixed implementation code "
            "and/or corrected pytest assertions.\n\n"
            "If the code uses Selenium, ensure:\n"
            "- Use native `driver = webdriver.Chrome(options=options)` (do NOT use webdriver_manager)\n"
            "- Chrome runs with --headless, --no-sandbox, --disable-dev-shm-usage and a realistic user-agent\n"
            "- driver.quit() is always called in a finally block\n"
            "- WebDriverWait is used instead of time.sleep() for dynamic content\n"
            "- needs_network is set to true\n"
            "- 'selenium' is listed in requirements"
        )
        user_prompt = (
            f"Original Task: {task}\n\n"
            f"--- Current Code ---\n{current_code}\n\n"
            f"--- Current Tests ---\n{current_tests}\n\n"
            f"--- Pytest Execution Logs & Failure Traceback ---\n{execution_logs}\n\n"
            "Please fix the code or tests so that all pytest assertions pass cleanly."
        )

    messages = [
        SystemMessage(content=system_prompt),
        HumanMessage(content=user_prompt),
    ]

    response = None
    try:
        prev_r = ""
        prev_c = ""
        prev_t = ""
        p_r = False
        p_c = False
        p_t = False

        for chunk in structured_llm.stream(messages):
            response = chunk
            r = getattr(chunk, "reasoning", "") or ""
            c = getattr(chunk, "code", "") or ""
            t = getattr(chunk, "test_code", "") or ""

            if r and len(r) > len(prev_r):
                if not p_r:
                    print("\n[REASONING]:\n", end="", flush=True)
                    p_r = True
                print(r[len(prev_r):], end="", flush=True)
                prev_r = r

            if c and len(c) > len(prev_c):
                if not p_c:
                    print("\n\n[GENERATED CODE]:\n", end="", flush=True)
                    p_c = True
                print(c[len(prev_c):], end="", flush=True)
                prev_c = c

            if t and len(t) > len(prev_t):
                if not p_t:
                    print("\n\n[GENERATED TESTS]:\n", end="", flush=True)
                    p_t = True
                print(t[len(prev_t):], end="", flush=True)
                prev_t = t

        print("\n", flush=True)
    except Exception:
        # Fallback to direct invoke if streaming is unsupported
        response = structured_llm.invoke(messages)
        if getattr(response, "reasoning", ""):
            print(f"\n[REASONING]:\n{response.reasoning}\n", flush=True)
        if getattr(response, "code", ""):
            print(f"\n[GENERATED CODE]:\n{response.code}\n", flush=True)
        if getattr(response, "test_code", ""):
            print(f"\n[GENERATED TESTS]:\n{response.test_code}\n", flush=True)

    if response is None:
        response = structured_llm.invoke(messages)

    raw_code = getattr(response, "code", "") or ""
    raw_tests = getattr(response, "test_code", "") or ""

    # Clean markdown code fences (```python ... ```) if included by the LLM
    code = _clean_code_fences(raw_code)
    test_code = _clean_code_fences(raw_tests)

    # Inversion safety: If the LLM put test functions in 'code' and implementation in 'test_code', swap them back
    if ("def test_" in code or "import pytest" in code) and "def test_" not in test_code:
        code, test_code = test_code, code

    # Validate that generated code and tests are syntactically complete Python.
    # Truncated LLM output (e.g. hitting token limits) produces SyntaxErrors that
    # waste self-correction iterations if not caught early.
    code_error = _validate_python(code, "code")
    test_error = _validate_python(test_code, "test_code")
    validation_errors = [e for e in (code_error, test_error) if e]

    if validation_errors:
        error_msg = "\n".join(validation_errors)
        print(f"[WARN] LLM output syntax invalid/truncated; injecting into execution logs for self-correction.\n{error_msg}\n", flush=True)
        return {
            "code": code,
            "test_code": test_code,
            "requirements": response.requirements,
            "needs_network": response.needs_network,
            "execution_logs": f"SYNTAX VALIDATION FAILED (invalid Python or truncated):\n{error_msg}",
            "is_passed": False,
        }

    return {
        "code": code,
        "test_code": test_code,
        "requirements": response.requirements,
        "needs_network": response.needs_network,
    }


def execute_code(state: GraphState) -> dict:
    """
    Node 2: Runs the generated code against the test suite using the configured executor.

    Picks LocalSubprocessExecutor by default, or DockerSandboxExecutor
    when WIZCODER_EXECUTOR=docker.

    Args:
        state: The current GraphState containing code and test_code.

    Returns:
        Dict with updated 'execution_logs', 'is_passed', and incremented 'iteration'.
    """
    executor_type = os.getenv("WIZCODER_EXECUTOR", "local").lower()
    needs_network = state.get("needs_network", False)

    if executor_type == "docker":
        executor = DockerSandboxExecutor(needs_network=needs_network)
    else:
        executor = LocalSubprocessExecutor(needs_network=needs_network)

    print(f"\n[EXECUTING] Running pytest ({executor_type} executor)...", flush=True)
    result = executor.execute(state["code"], state["test_code"], state.get("requirements", ""))

    # Normalize carriage returns so Windows terminal cursor doesn't jump backwards and overwrite lines
    clean_logs = result["execution_logs"].replace("\r\n", "\n").replace("\r", "\n")

    if result["is_passed"]:
        print(">>> [PASS] All test assertions passed successfully! <<<\n", flush=True)
    else:
        print(">>> [FAIL] Tests failed! Execution traceback: <<<\n", flush=True)
        print(clean_logs, flush=True)
        print("-" * 65 + "\n", flush=True)

    return {
        "execution_logs": clean_logs,
        "is_passed": result["is_passed"],
        "iteration": state.get("iteration", 0) + 1,
        "requirements": result.get("requirements", state.get("requirements", "")),
    }


def should_continue(state: GraphState) -> str:
    """Conditional router: loop back to generate or end the graph."""
    if state["is_passed"] or state["iteration"] >= MAX_ITERATIONS:
        return "end"
    return "generate"


def build_graph():
    """Assemble and compile the LangGraph StateGraph."""
    graph = StateGraph(GraphState)
    graph.add_node("generate", generate_or_fix_code)
    graph.add_node("execute", execute_code)
    graph.add_edge("generate", "execute")
    graph.add_conditional_edges("execute", should_continue, {
        "generate": "generate",
        "end": END,
    })
    graph.set_entry_point("generate")
    return graph.compile()

