# WizCoder

WizCoder generates and verifies standalone Python solutions or works across files in an existing Git checkout. Both workflows use LangGraph and support Ollama, Groq, Gemini, and OpenRouter.

## Setup

Use Python 3.11 or later, Git, and Docker. Install the CLI dependencies in a virtual environment.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
```

The example config uses local Ollama. Start Ollama and pull the configured model, or set `LLM_PROVIDER=groq` and `GROQ_API_KEY`, or `LLM_PROVIDER=gemini` and `GEMINI_API_KEY`. The corresponding `*_MODEL` setting overrides the model. For Ollama, set OLLAMA_REQUEST_TIMEOUT or OLLAMA_NUM_PREDICT to tune generation on your machine. The provider receives the prompt and any file content or test logs that the agent reads.

### OpenRouter

Install the pinned dependencies with `python -m pip install -r requirements.txt`. Create an API key and set these values in `.env`. [OpenRouter API keys](https://openrouter.ai/settings/keys)

```dotenv
LLM_PROVIDER=openrouter
OPENROUTER_API_KEY=your-key
# Optional. The value below is the default.
OPENROUTER_MODEL=particle-ai/particle-1:free
```

Particle-1 Free is the default because it is tuned for coding agents and OpenRouter lists it with structured output, tool calling, a 1,048,576-token context, and zero input and output pricing. The CLI sends a structured tool request and requires a route that supports it. Free endpoints have usage limits and availability can change. Set `OPENROUTER_MODEL` to another tool-capable model if needed, such as `openrouter/free` to use OpenRouter’s free model router. A paid model ID uses that model’s published pricing. [Particle-1 Free](https://openrouter.ai/particle-ai/particle-1%3Afree) · [Free model router](https://openrouter.ai/openrouter/free)

OpenRouter works with standalone generation, `repo`, and `tui`. Model API requests run from the CLI host. Docker’s network flags control the test workload separately.


WizCoder builds missing bundled runner images on the first Docker generation run. Docker must be running.

## Terminal dashboard

Run `python main.py` in an interactive terminal, or launch it explicitly with `python main.py tui`. Use the arrow keys and Enter to choose a workflow. Use Tab to move between fields and buttons.

- **Generate Python** runs a task and saves the passing solution to the selected output file.
- **Work in a repo** opens or resumes a draft. Choose **Diff** to review the changes and **Apply** to confirm a verified patch.
- **Saved sessions** opens a previous draft by repository and session ID.
- **Settings** selects the provider, model, runner image, and network permissions. API keys come from your environment or `.env`.

Use `Ctrl+Enter` to run, `F2` for settings, and `F3` for saved sessions. You can also use the **Run task** button. The output panel shows model and test output while a task is running. Start with `python main.py tui --classic` if you prefer the line-oriented console and session slash commands.

For a browser task that produces a chart, use **Docker · Auto**. WizCoder selects its browser image when the generated solution declares Selenium. Enable **Allow network access during pytest** if the test visits a live site. Enter a filename such as `prices.png` in **Artifact file** and ask for that file in the task. WizCoder saves it under `runs/<run-id>/artifacts/` and prints the bundle path.

## Generate one solution

```powershell
python main.py 'Write a function that returns the sum of two numbers'
python main.py --tests acceptance.py --output result.py 'Implement the function in the acceptance tests'
python main.py --bundle runs/plot --artifact plot.png 'Generate a function that writes plot.png and test it'
```

Tests import the implementation from `solution`. WizCoder keeps the first valid acceptance tests fixed across retries, or uses your `--tests` file. For Docker generation, WizCoder installs needed Python wheels automatically in a separate dependency image. When an import fails, the next repair attempt can add the missing distribution. The dependency image is cached and tests run offline by default. Use `--offline-dependencies` to restrict setup to already installed or cached packages. A passing run publishes `output.py` by default. A failing run exits nonzero. An explicitly requested bundle includes the final source, tests, requirements, logs, status and up to five named files produced by passing tests.

## Work across a repository

```powershell
python main.py repo --project path/to/project --patch proposed.patch 'Fix the rounding bug across the price and tax modules'
python main.py repo --project path/to/project --save-session 'Inspect the test suite and fix the first failure'
python main.py repo --session SESSION_ID --apply 'Run the project tests and finish the fix'
python main.py tui --project path/to/project
python main.py tui --session SESSION_ID
```

Repository mode copies tracked files from your current checkout into a draft, including unstaged edits to those files. It excludes untracked files, `.git`, dotenv files other than `.env.example`, symbolic links, and junctions. WizCoder can search and edit UTF-8 text, add files, delegate bounded read-only inspection, and run project tests. It prints or exports a patch. `--apply` or `/apply` checks the verified patch against the checkout before applying it.

The classic console accepts `/diff`, `/apply`, `/sessions`, `/rewind [turn]`, `/compact`, and `/quit`. Rewind restores the draft and conversation at a prior turn. The original checkout changes only when you explicitly apply a verified draft. Sessions and baseline snapshots are saved under `~/.wizcoder/sessions` by default. Automatic context compaction uses a local token estimate, keeps a short recap of user requests, and reserves space for system instructions, the action schema, and the next response. The budget uses the configured Ollama context or the provider's advertised input limit, with an 8,192-token fallback. Use repo or tui with --context-window to override it. Ollama uses the same window for inference, and OLLAMA_NUM_CTX sets its default.

## Runner options

- Docker is the default. Tests run as a non-root user against a disposable copy with networking disabled.
- Docker generation enables dependency downloads by default. Repo mode requires `--allow-dependency-downloads` for setup downloads. Use `--allow-network` only when the pytest run itself needs network access. Custom verification commands and the shell tool run offline.
- `--allow-shell` lets the model run Bash on disposable offline Docker copies. Shell writes disappear with the copy. `--test-command` sets an operator-chosen offline verification command for repos that use a test runner other than pytest. Use a custom runner image that contains the required tools and dependencies.
- `--executor local` runs trusted Python code with host permissions and the dependencies from your active environment.

### Locked project dependencies

Select a lockfile from the tracked draft. The first use of a given lockfile and base image needs explicit permission to download packages. WizCoder builds a separate image from the manifests alone and reuses it for later attempts. The checkout, its secrets, and its untracked files stay outside the dependency build context. Test containers start offline unless Docker pytest networking is explicitly enabled.

```powershell
python main.py repo --project path/to/python-project --lockfile requirements.lock --allow-dependency-downloads 'Fix the failing test'
docker build -f Dockerfile.node -t wizcoder-node:latest .
python main.py repo --project path/to/node-project --lockfile package-lock.json --allow-dependency-downloads 'Fix the failing test'
```

- **Python.** Supply a pip-style lockfile with exact versions, SHA-256 hashes, and all transitive dependencies. The runner accepts wheels. Pip-tools continuation lines and comments are supported. For a simple list of package names and version specifiers, use `--requirements`. Use a custom image for source builds or project-specific system libraries.
- **Node.** Supply a tracked `package.json` and v2 or v3 `package-lock.json` in the same directory. The runner uses public npm registry packages with integrity hashes and disables install scripts. It runs `npm test` in that directory by default. Use `--test-command` to override it. Use a custom image for private packages, workspaces, or packages that require install scripts.

After the first setup, omit `--allow-dependency-downloads` to use the cached image without downloads. A changed manifest or base image needs a new preparation step. Use `docker image ls wizcoder-deps` to list the cached images. On resume, pass the same lockfile and runner options. Changing the runner settings invalidates verification for the saved draft.

### Browser runner

```powershell
python main.py --allow-network 'Write and test a Selenium script for my public demo page'
```

WizCoder builds its bundled browser image on first use if it is missing. It includes Chromium, a matching ChromeDriver, Selenium, and Matplotlib. The smoke test reads a local data page and exports a chart with network access disabled. The Docker runner reuses compatible preinstalled packages for ordinary requirements.

## Checks

```powershell
python -m pytest -q
$env:WIZCODER_DOCKER_TEST = 'wizcoder-runner:latest'
$env:WIZCODER_DOCKER_NETWORK_TEST = '1'
$env:WIZCODER_BROWSER_TEST = 'wizcoder-browser:latest'
$env:WIZCODER_NODE_TEST = 'wizcoder-node:latest'
python -m pytest -q
```

See [ROADMAP.md](ROADMAP.md) for the implementation phases.
