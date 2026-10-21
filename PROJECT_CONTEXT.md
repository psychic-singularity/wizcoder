# WizCoder — Project Context Document

## What Is WizCoder?

WizCoder is a **self-correcting AI coding agent** built with **LangGraph** (graph-based orchestration) and **Google Gemini** (LLM). Given a natural-language programming task, it:

1. Generates Python code **and** pytest tests using Gemini's structured output.
2. Executes the code against the tests in an isolated environment (local subprocess or Docker sandbox).
3. If tests fail, feeds the failure tracebacks back to the LLM to self-correct.
4. Loops up to a configurable max number of iterations until tests pass or the limit is hit.

**Tech stack:** Python, LangChain, LangGraph, Google Gemini API, Pydantic, pytest, Docker.

---

## Architecture Overview

```
User Task (plain English)
        │
        ▼
┌──────────────────────┐
│  generate_or_fix_code │  ◄── Node 1 (LLM call)
│  (agent.py)           │      Generates code + tests on iter 0
│                       │      Fixes code using error logs on iter 1+
└──────────┬───────────┘
           │  returns: { code, test_code }
           ▼
┌──────────────────────┐
│    execute_code       │  ◄── Node 2 (Sandbox execution)
│    (agent.py)         │      Runs code via LocalSubprocess or Docker
└──────────┬───────────┘
           │  returns: { execution_logs, is_passed, iteration }
           ▼
┌──────────────────────┐
│   should_continue     │  ◄── Conditional Router (NOT YET BUILT)
│                       │      if is_passed → END
│                       │      if iteration >= max → END
│                       │      else → loop back to Node 1
└──────────────────────┘
```

The whole thing is wired together as a **LangGraph StateGraph** using `GraphState` as shared state.

---

## Current File Structure

```
wizcoder/
├── .env                  # API keys and config
├── .gitignore
├── Dockerfile            # Lightweight Python 3.11 image for sandboxed execution
├── state.py              # GraphState TypedDict definition
├── executors.py          # BaseExecutor, LocalSubprocessExecutor, DockerSandboxExecutor
├── agent.py              # LLM nodes (generate_or_fix_code, execute_code)
├── skills-lock.json      # Antigravity skill lock file
├── .venv/                # Python virtual environment
├── __pycache__/
└── .agents/              # Antigravity agent skills
```

---

## What Has Been Built (File-by-File)

### 1. `state.py` — Graph State Definition

Defines `GraphState`, a `TypedDict` that flows through every node in the graph:

| Field            | Type   | Purpose                                          |
|------------------|--------|--------------------------------------------------|
| `task`           | `str`  | The user's natural-language problem description   |
| `code`           | `str`  | Generated Python implementation                   |
| `test_code`      | `str`  | Generated pytest test suite                       |
| `execution_logs` | `str`  | stdout/stderr/tracebacks from test execution      |
| `is_passed`      | `bool` | Whether all tests passed (exit code 0)            |
| `iteration`      | `int`  | Current loop counter (used to cap retries)        |

### 2. `executors.py` — Code Execution Layer

- **`BaseExecutor`** — Abstract base class defining the `.execute(code, test_code) -> dict` contract.
- **`_prepare_workspace()`** — Helper that writes `solution.py` and `test_solution.py` into a temp directory, with an auto-import header so tests can access solution symbols.
- **`LocalSubprocessExecutor`** — Runs pytest via `subprocess.run()` in a temp directory on the host machine. Configurable timeout (default 15s). Used for development/quick iteration.
- **`DockerSandboxExecutor`** — Runs pytest inside a Docker container with strict isolation:
  - `--network none` (no internet access)
  - `--memory 256m` (memory cap)
  - `--cpus 1.0` (CPU limit)
  - Volume-mounts the temp directory into the container
  - Uses the `wizcoder-runner:latest` image
  - Configurable timeout (default 20s)

### 3. `Dockerfile` — Sandbox Container Image

```dockerfile
FROM python:3.11-slim
WORKDIR /app
RUN pip install --no-cache-dir pytest
```

Minimal image. Just Python 3.11 + pytest. Build with: `docker build -t wizcoder-runner:latest .`

### 4. `agent.py` — LLM Nodes

- **`CodeGenerationOutput`** — Pydantic model enforcing structured output from Gemini:
  - `reasoning`: step-by-step explanation
  - `code`: the Python implementation
  - `test_code`: pytest test functions

- **`get_llm()`** — Initializes `ChatGoogleGenerativeAI` using `GEMINI_API_KEY` from `.env`. Model defaults to `gemini-3.5-flash-lite`, configurable via `GEMINI_MODEL` env var. Temperature set to 0.1 for deterministic output.

- **`generate_or_fix_code(state)`** — **Node 1**:
  - **Iteration 0**: Sends the user task to Gemini with a "generate code + tests" system prompt. Returns `{ code, test_code }`.
  - **Iteration 1+**: Sends the original task, current code, current tests, AND the pytest failure tracebacks to Gemini with a "debug and fix" system prompt. Returns corrected `{ code, test_code }`.

- **`execute_code(state)`** — **Node 2**:
  - Reads `WIZCODER_EXECUTOR` env var (`"local"` or `"docker"`, defaults to `"local"`).
  - Instantiates the appropriate executor and runs `code` against `test_code`.
  - Returns `{ execution_logs, is_passed, iteration + 1 }`.

### 5. `.env` — Environment Configuration

| Variable             | Value                    | Purpose                               |
|----------------------|--------------------------|---------------------------------------|
| `GEMINI_API_KEY`     | (set)                    | Google Gemini API key                  |
| `GEMINI_MODEL`       | `gemini-3.5-flash`       | Which Gemini model to use              |
| `WIZCODER_EXECUTOR`  | `docker`                 | Executor backend (`local` or `docker`) |

---

## What Still Needs To Be Done

### Step 1: Conditional Router — `should_continue` ⬜
A function that decides whether to loop back to `generate_or_fix_code` or end the graph.

```
Logic:
  - If is_passed == True → return "end" (tests passed, we're done)
  - If iteration >= MAX_ITERATIONS (e.g., 3) → return "end" (give up)
  - Else → return "generate" (loop back for another fix attempt)
```

This gets wired into LangGraph as a `conditional_edge` after `execute_code`.

### Step 2: LangGraph Compilation — `build_graph()` ⬜
Assemble the full `StateGraph`:

```python
from langgraph.graph import StateGraph, END

graph = StateGraph(GraphState)
graph.add_node("generate", generate_or_fix_code)
graph.add_node("execute", execute_code)
graph.add_edge("generate", "execute")
graph.add_conditional_edges("execute", should_continue, {
    "generate": "generate",
    "end": END,
})
graph.set_entry_point("generate")
app = graph.compile()
```

### Step 3: Entry Point / CLI — `main.py` ⬜
A runnable script that:
- Accepts a task string (via CLI arg or interactive prompt)
- Invokes the compiled graph with initial state
- Prints the final result (generated code, test status, iteration count)

Example usage: `python main.py "Write a function that checks if a string is a palindrome"`

### Step 4 (Optional): Enhancements ⬜
- **Logging / Pretty Output** — Rich console output showing each iteration's status
- **requirements.txt / pyproject.toml** — Pin dependencies for reproducibility
- **Error handling** — Graceful failure if Docker isn't running, API key is invalid, etc.
- **Web UI / API** — FastAPI or Streamlit frontend to submit tasks and view results
- **Multi-language support** — Extend beyond Python (JavaScript, etc.)

---

## Dependencies (to be formalized)

```
langchain-core
langchain-google-genai
langgraph
pydantic
python-dotenv
pytest
```

---

## How To Run (once complete)

```bash
# 1. Install dependencies
pip install langchain-core langchain-google-genai langgraph pydantic python-dotenv pytest

# 2. Set up .env with your Gemini API key

# 3. (Optional) Build Docker image for sandboxed execution
docker build -t wizcoder-runner:latest .

# 4. Run
python main.py "Write a function that returns the nth Fibonacci number"
```

---

## Git History

| Commit   | Message                                 |
|----------|-----------------------------------------|
| `7a77b80`| Initial structure for sandboxing done   |
| `33c2571`| Agent state written                     |

**Branch:** `main` — working tree clean, up to date with `origin/main`.
