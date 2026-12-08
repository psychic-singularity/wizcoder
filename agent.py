import os
import re
import sys

# Ensure UTF-8 output encoding on Windows consoles
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

from executors import executor_for, generated_runner_image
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

def iteration_limit():
    count = int(os.getenv("WIZCODER_MAX_ITERATIONS", "3"))
    if not 1 <= count <= 50:
        raise ValueError("WIZCODER_MAX_ITERATIONS must be between 1 and 50.")
    return count


class CodeGenerationOutput(BaseModel):
    """Pydantic schema enforcing structured code and unit test output from the LLM."""
    reasoning: str = Field(description="Step-by-step explanation of the solution or bug fix.")
    code: str = Field(description="Complete Python implementation code (functions, classes). NEVER put pytest test functions or 'import pytest' in this field. DO NOT wrap with markdown backticks (```).")
    test_code: str = Field(description="Complete pytest assertion functions testing the implementation. Must contain test functions (def test_...()). Import the tested symbols from solution. DO NOT wrap with markdown backticks (```).")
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


def get_llm(*, repo_mode=False, context_window=None):
    """
    Initializes the LLM based on the LLM_PROVIDER environment variable.

    Supported providers:
        - "groq"   → Groq cloud (Qwen 3.8 27B or Llama 3.3). Needs GROQ_API_KEY.
        - "gemini" → Google Gemini. Needs GEMINI_API_KEY or GOOGLE_API_KEY.
        - "openrouter" -> OpenRouter (Particle-1 Free by default). Needs OPENROUTER_API_KEY.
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
            max_tokens=4096 if repo_mode else 8192,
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
        timeout = float(os.getenv("OLLAMA_REQUEST_TIMEOUT", "120"))
        window = context_window
        if window is None:
            size = os.getenv("OLLAMA_NUM_CTX")
            window = int(size) if size else 8192 if repo_mode else None
        if window is not None and window < 2048:
            raise ValueError("Ollama context window must be at least 2048 tokens.")
        output_limit = int(os.getenv("OLLAMA_NUM_PREDICT", "2048" if repo_mode else "8192"))
        if repo_mode:
            output_limit = min(output_limit, window // 2)
        if not 0 < timeout <= 3600 or not 1 <= output_limit <= 32768:
            raise ValueError("Ollama timeout must be between 0 and 3600 seconds and output limit between 1 and 32768.")
        return ChatOllama(
            model=model_name,
            base_url=base_url,
            temperature=0.1,
            num_ctx=window,
            num_predict=output_limit,
            client_kwargs={"timeout": timeout},
        )
    else:
        raise ValueError(f"Unknown LLM_PROVIDER '{provider}'. Supported: 'groq', 'gemini', 'openrouter', 'ollama'.")


def _validate_python(source: str, label: str) -> str | None:
    """Try to parse source as Python; return an error string if it fails, else None."""
    try:
        compile(source, label, "exec")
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
    max_iterations = state.get("max_iterations", 3)
    current_code = state.get("code", "")
    current_tests = state.get("test_code", "")
    execution_logs = state.get("execution_logs", "")

    print("\n" + "=" * 65, flush=True)
    if iteration == 0:
        print(f" [ITERATION {iteration + 1}/{max_iterations}] Generating solution from requirements...", flush=True)
    else:
        print(f" [ITERATION {iteration + 1}/{max_iterations}] Self-correction: Analyzing test failures & fixing code...", flush=True)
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
            "  driver = webdriver.Chrome(options=options)\n"
            "In the WizCoder browser image, use /usr/bin/chromium and Selenium Service('/usr/bin/chromedriver') "
            "when these bundled paths exist. Keep the native setup as a fallback elsewhere. "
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
            "while preserving all acceptance assertions. "
            "Return the complete list of required PyPI distributions in requirements. "
            "If an import is missing, identify its actual distribution name and update the list.\n\n"
            "If the code uses Selenium, ensure:\n"
            "- Use bundled /usr/bin/chromium and Service('/usr/bin/chromedriver') when available.\n"
            "- Use native `driver = webdriver.Chrome(options=options)` (do NOT use webdriver_manager)\n"
            "- Chrome runs with --headless, --no-sandbox, --disable-dev-shm-usage\n"
            "- driver.quit() is always called in a finally block\n"
            "- WebDriverWait is used instead of time.sleep() for dynamic content\n"
            "- needs_network is set to true\n"
            "- 'selenium' is listed in requirements"
        )
        user_prompt = (
            f"Original Task: {task}\n\n"
            f"--- Current Code ---\n{current_code}\n\n"
            f"--- Current Tests ---\n{current_tests}\n\n"
            f"--- Current Requirements ---\n{state.get('requirements', '')}\n\n"
            f"--- Pytest Execution Logs & Failure Traceback ---\n{execution_logs}\n\n"
            "Please fix the implementation so it passes the acceptance tests."
        )

    if state.get("artifact_paths"):
        user_prompt += "\nRequired output files created during the test run: " + ", ".join(state["artifact_paths"])
        user_prompt += ". If the task asks for live data, report retrieval failures and do not substitute sample data in these files."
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

    acceptance_tests = state.get("acceptance_tests") or ""
    if acceptance_tests:
        test_code = acceptance_tests

    code_error = _validate_python(code, "code") if code else "Implementation is empty."
    test_error = _validate_python(test_code, "tests") if test_code else "Tests are empty."
    validation_error = "\n".join(error for error in (code_error, test_error) if error)
    return {
        "code": code,
        "test_code": test_code,
        "acceptance_tests": acceptance_tests or (test_code if not test_error else ""),
        "requirements": response.requirements,
        "needs_network": response.needs_network,
        "validation_error": validation_error,
        "is_passed": False,
    }


def execute_code(state: GraphState) -> dict:
    iteration = state.get("iteration", 0) + 1
    validation_error = state.get("validation_error", "")
    if validation_error:
        print(f"[INVALID PYTHON] {validation_error}", flush=True)
        return {"status": "invalid_python", "execution_logs": validation_error, "iteration": iteration}
    executor_type = state.get("executor_mode") or os.getenv("WIZCODER_EXECUTOR", "docker")
    requirements = state.get("requirements", "")
    image = state.get("runner_image") or generated_runner_image(requirements)
    executor = executor_for(
        executor_type, allow_network=state.get("allow_network", False),
        allow_dependency_downloads=state.get("allow_dependency_downloads", True),
        image=image, build_runner=True,
    )
    runner = image if executor_type == "docker" else executor_type
    print(f"[EXECUTING] Running pytest ({runner})...", flush=True)
    outcome = executor.execute(
        state["code"], state["test_code"], requirements,
        artifact_paths=state.get("artifact_paths", ()),
    )
    print(f"[{outcome['status'].upper()}] {outcome['execution_logs']}", flush=True)
    return {**outcome, "iteration": iteration}


def should_continue(state: GraphState) -> str:
    """Conditional router: loop back to generate or end the graph."""
    can_install = state.get("allow_dependency_downloads", True) and state.get(
        "executor_mode", os.getenv("WIZCODER_EXECUTOR", "docker"),
    ) == "docker"
    if (
        state["is_passed"] or state["iteration"] >= state.get("max_iterations", 3)
        or state.get("status") in {"runner_error", "timeout"}
        or (state.get("status") == "dependency_error" and not can_install)
    ):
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

