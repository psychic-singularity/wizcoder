# WizCoder — Project Context Document

See [README.md](README.md) for the current terminal dashboard, runners, and setup. The notes below describe the earlier standalone workflow.

## What Is WizCoder?

WizCoder is an **autonomous, self-correcting AI coding agent** built with **LangGraph** (graph-based orchestration) and **multi-provider LLM support** (Groq, Google Gemini, OpenRouter, and local Ollama). Given a natural-language programming task, it:

1. **Streams reasoning, code, and pytest unit tests** live to the terminal using structured Pydantic schemas.
2. **Executes code against tests** in an isolated sandbox (host subprocess or Docker container).
3. **Diagnoses failures:** If tests fail or syntax errors occur, feeds execution tracebacks back to the LLM to self-correct.
4. **Loops autonomously** up to a configurable maximum number of iterations (`WIZCODER_MAX_ITERATIONS`, default 3) until all assertions pass cleanly.
5. **Saves verified code** to `output.py`.

**Tech Stack:** Python 3.11+, LangGraph, LangChain, Groq, Google Gemini API, Ollama (local), Pydantic v2, pytest, Selenium 4.x, Docker.

---

## Architecture Overview

```
User Task (CLI argument or interactive prompt)
        │
        ▼
┌──────────────────────────┐
│  generate_or_fix_code    │  ◄── Node 1 (LLM Call + Live Token Streaming)
│  (agent.py)              │      • Iteration 0: Initial implementation + unit tests
│                          │      • Iteration 1+: Self-correction using pytest failure tracebacks
│                          │      • Real-time token streaming ([REASONING], [CODE], [TESTS])
│                          │      • Markdown fence stripping & AST syntax validation
└───────────┬──────────────┘
            │  returns: { code, test_code, requirements, needs_network }
            ▼
┌──────────────────────────┐
│       execute_code       │  ◄── Node 2 (Execution Layer)
│       (agent.py)         │      • Runs pytest via LocalSubprocess or Docker Sandbox
│                          │      • Dynamic dependency installation (`pip install`)
│                          │      • Network-aware timeouts for Selenium / web tasks
│                          │      • Live execution progress & traceback reporting
└───────────┬──────────────┘
            │  returns: { execution_logs, is_passed, iteration }
            ▼
┌──────────────────────────┐
│     should_continue      │  ◄── Conditional Router
│       (agent.py)         │      • If is_passed == True → END (Save to output.py)
│                          │      • If iteration >= MAX_ITERATIONS → END
│                          │      • Else → loop back to Node 1
└──────────────────────────┘
```

The entire workflow is wired as a **LangGraph StateGraph** using `GraphState` as shared state.

---

## Current File Structure

```
wizcoder/
├── .env                  # Active provider keys, model selection, and executor mode
├── .gitignore            # Git ignore rules
├── Dockerfile            # Python 3.11 image for isolated containerized execution
├── requirements.txt      # Project dependencies
├── state.py              # GraphState TypedDict definition
├── executors.py          # BaseExecutor, LocalSubprocessExecutor, DockerSandboxExecutor
├── agent.py              # LangGraph nodes, LLM provider factory, streaming & AST checks
├── main.py               # CLI entry point with live streaming and execution reporting
├── output.py             # Final generated and verified Python code
├── scatterplot.png       # Generated artifacts (e.g. from data visualization tasks)
├── .venv/                # Virtual environment
└── .agents/              # Agent skills & customizations
```

---

## Implemented Components (File-by-File)

### 1. `state.py` — Graph State Definition

Defines `GraphState`, the central `TypedDict` passing between graph nodes:

| Field | Type | Purpose |
| :--- | :--- | :--- |
| `task` | `str` | User's natural-language programming prompt |
| `code` | `str` | Python implementation code |
| `test_code` | `str` | Pytest test suite code |
| `requirements` | `str` | Pip dependencies needed by the code (newline-separated) |
| `needs_network` | `bool` | True if code requires network access (e.g., Selenium scraping) |
| `execution_logs` | `str` | Standard output, stderr, and failure tracebacks from pytest |
| `is_passed` | `bool` | True when all tests pass (exit code 0) |
| `iteration` | `int` | Current loop counter |

---

### 2. `agent.py` — LLM Factory, Streaming, & Graph Definition

- **Multi-Provider LLM Engine (`get_llm()`):**
  - **Groq (`LLM_PROVIDER=groq`):** Ultra-fast cloud inference (~250+ tok/s). Supports models like `openai/gpt-oss-120b` and `qwen/qwen3.8-27b` with `max_tokens=8192`.
  - **Ollama (`LLM_PROVIDER=ollama`):** 100% offline local inference on CPU/GPU via `langchain-ollama`. Defaults to `qwen2.5-coder:14b` with `num_predict=8192`.
  - **Google Gemini (`LLM_PROVIDER=gemini`):** Google AI Studio models (e.g. `gemini-3.5-flash-lite`).
- **Structured Output Schema (`CodeGenerationOutput`):**
  Pydantic model enforcing strict separation between `reasoning`, `code`, `test_code`, `requirements`, and `needs_network`.
- **Live Terminal Token Streaming:**
  Streams reasoning, implementation code, and test assertions in real-time as tokens arrive using `structured_llm.stream()` with Windows UTF-8 safety.
- **Robustness & Inversion Protections:**
  - `_clean_code_fences()`: Automatically strips markdown backticks (````python ... ````) from output fields before execution.
  - **Field Inversion Guard:** Detects if the model mistakenly puts `def test_...` into the `code` field and automatically swaps them back.
  - `_validate_python()`: AST pre-validation that catches truncated output or unclosed brackets before running the executor.
- **Graph Compilation (`build_graph()`):**
  Compiles `StateGraph` with conditional routing via `should_continue()` and `MAX_ITERATIONS`.

---

### 3. `executors.py` — Execution & Sandbox Layer

- **`BaseExecutor`**: Abstract base class defining `.execute(code, test_code, requirements)`.
- **`_prepare_workspace()`**:
  - Writes `solution.py` and `test_solution.py` into an isolated temporary directory.
  - Automatically injects test harness header (`from solution import *`).
  - Automatically redirects any hallucinated imports (e.g. `from your_script_file import ...` → `from solution import ...`).
- **`LocalSubprocessExecutor`**:
  - Executes code and pytest locally using host Python.
  - Auto-installs missing dependencies specified in `requirements`.
  - Dynamically extends timeout to 60s when `needs_network=True` (for browser startup and page loads).
- **`DockerSandboxExecutor`**:
  - Executes inside an isolated container with memory caps (`512m`/`256m`) and CPU quotas (`1.0`).
  - Network isolation toggling: `--network none` for security, or enabled when `needs_network=True`.

---

### 4. `main.py` — CLI Interface

- Accepts tasks via command-line arguments: `py main.py "your task"` or interactive prompt.
- Reconfigures Windows standard streams for clean UTF-8 encoding.
- Invokes compiled graph, displaying live iteration banners, real-time code streaming, and execution progress.
- Writes the final code to `output.py` upon completion.

---

### 5. `.env` — Environment Configuration

```env
# LLM Provider: "groq", "gemini", or "ollama"
LLM_PROVIDER=ollama

# Groq Cloud Settings
GROQ_API_KEY=your_groq_api_key
GROQ_MODEL=openai/gpt-oss-120b

# Ollama Local Settings
OLLAMA_MODEL=qwen2.5-coder:14b
OLLAMA_BASE_URL=http://localhost:11434

# Gemini Settings
GEMINI_API_KEY=your_gemini_api_key
GEMINI_MODEL=gemini-3.5-flash-lite

# Execution Backend: "local" or "docker"
WIZCODER_EXECUTOR=local
WIZCODER_MAX_ITERATIONS=3
```

---

## Selenium & Web Scraping Integration

WizCoder includes full support for web automation tasks:
- **Native Selenium Manager:** Instructs models to use native `webdriver.Chrome(options=options)` (Selenium 4.6+), eliminating lockfile deadlocks caused by obsolete `webdriver-manager`.
- **Headless Chrome Boilerplate:** Pre-configured with `--headless`, `--no-sandbox`, `--disable-dev-shm-usage`, and realistic User-Agents.
- **Dynamic Timeouts:** Grants scrapers up to 60 seconds per test run to prevent premature test timeouts.

---

## How to Run

### 1. Prerequisites & Virtual Environment

```powershell
# Activate virtual environment
.\.venv\Scripts\Activate.ps1

# Install dependencies
pip install -r requirements.txt
```

### 2. Choose LLM Provider in `.env`

- **For Free Fast Cloud Inference (Recommended):** Set `LLM_PROVIDER=groq` and `GROQ_MODEL=openai/gpt-oss-120b` (or `qwen/qwen3.8-27b`).
- **For Offline Local Inference:** Set `LLM_PROVIDER=ollama`, ensure Ollama is running (`ollama serve`), and pull the coder model (`ollama pull qwen2.5-coder:14b`).

Set `LLM_PROVIDER=openrouter` and `OPENROUTER_API_KEY` to use OpenRouter. The default is `particle-ai/particle-1:free`. Set `OPENROUTER_MODEL` to select a different tool-capable model.

### 3. Run a Task

```powershell
py main.py "Write a function that scrapes Flipkart shampoo prices and plots a scatter plot"
```
Or run interactively:
```powershell
py main.py
```
Output will stream live in your terminal, and the final solution will be saved to `output.py`.
