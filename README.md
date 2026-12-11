# WizCoder

WizCoder is a coding agent for existing Git repositories. It also generates and verifies standalone Python solutions. Both workflows use LangGraph and support Ollama, Groq, Gemini, and OpenRouter.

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


WizCoder builds missing bundled runner images on first use when dependency downloads are enabled. Docker must be running.

## Terminal dashboard

Run `python main.py` in an interactive terminal, or launch it explicitly with `python main.py tui`. The dashboard opens in **Work in a repo**. Use the arrow keys and Enter to switch workflows. Use Tab to move between fields and buttons.

- **Work in a repo** opens or resumes a draft. Choose **Diff** to review the changes and **Apply** to confirm a verified patch.
- **Generate Python** runs a task and saves the passing solution to the selected output file.
- **Saved sessions** opens a previous draft by repository and session ID.
- **Settings** selects the provider, model, runner image, and network permissions. API keys come from your environment or `.env`.

Use `Ctrl+Enter` to run, `F2` for settings, and `F3` for saved sessions. You can also use the **Run task** button. The output panel shows the test command, scope, result, and output as checks complete. **Diff** displays the patch and the saved check results. Start with `python main.py tui --classic` if you prefer the line-oriented console and session slash commands.

For a browser task that produces a chart, use **Docker · Auto**. WizCoder selects its browser image when the generated solution declares Selenium. Enable **Allow network access during tests** if the test visits a live site. Enter a filename such as `prices.png` in **Artifact file** and ask for that file in the task. WizCoder saves it under `runs/<run-id>/artifacts/` and prints the bundle path.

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

Repository mode copies tracked files from your current checkout into a draft, including unstaged edits to those files. For a new draft, use repeatable `--include-untracked path/to/file` options or the dashboard’s **Include untracked files** field to include selected files. In the dashboard, separate paths with semicolons. Selections persist with the session. Ignored files, `.git`, dotenv files other than `.env.example`, symbolic links, and junctions are excluded. WizCoder can search and edit UTF-8 text, read inclusive line ranges, add, rename, or delete files in the draft, delegate bounded read-only inspection, and run project tests. It prints or exports a patch. `--apply` or `/apply` checks the verified patch against the checkout before applying it.

The classic console accepts `/diff`, `/apply`, `/sessions`, `/rewind [turn]`, `/compact`, and `/quit`. Rewind restores the draft and conversation at a prior turn. The original checkout changes only when you explicitly apply a verified draft. Sessions and baseline snapshots are saved under `~/.wizcoder/sessions` by default. Automatic context compaction uses a local token estimate, keeps a short recap of user requests, and reserves space for system instructions, the action schema, and the next response. The budget uses the configured Ollama context or the provider's advertised input limit, with an 8,192-token fallback. Use repo or tui with --context-window to override it. Ollama uses the same window for inference, and OLLAMA_NUM_CTX sets its default.

### Focused checks and verification

Ask WizCoder to run a targeted test while repairing a bug. The agent can select project-relative test files or pytest node IDs. For Node, focused checks use `node --test`, which requires tests compatible with Node’s built-in runner. Use the configured project command for Jest, Vitest, or another framework. Passing a focused check leaves the draft’s verification status unchanged. To mark an edited draft verified, the entire configured project check must pass after the latest edit.

## Project setup

WizCoder detects Python or Node in the Git root and selects its bundled Docker runner automatically. For a nested project, set `--working-directory` relative to the Git root. Track the manifests and lockfile so the draft contains them. The dashboard's output shows the resolved settings and any setup errors.

| Project | Automatic setup | Default check |
| --- | --- | --- |
| Python | `requirements.lock` or a hashed `requirements.txt`. When both exist, WizCoder uses `requirements.lock`. | `python -m pytest` |
| Node | `package.json` with a v2 or v3 `package-lock.json` in the same directory. | `npm test` |

Python locks must pin every dependency with `==` and SHA-256 wheel hashes. Pip-tools continuation lines and comments are supported. Without a manifest lock, projects with only built-in dependencies can use the bundled runner. For a name-and-version list, pass `--requirements path/to/list.txt`. For source builds or system libraries, prebuild a suitable runner and select it with `--runner-image`. The Node runner supports public npm registry packages with integrity hashes and skips dependency install scripts. npm workspaces, private registry packages, pnpm, Yarn, Bun, Poetry and uv locks require a different setup. Mixed projects and conflicting locks require an explicit working directory or lockfile.

An optional `wizcoder.toml` in the Git checkout root can set any of these values. Explicit CLI options take precedence. Verification uses the checkout’s configuration until you apply any changes to that file.

```toml
working_directory = "services/api"
executor = "docker"
lockfile = "services/api/requirements.lock"
dependency_downloads = true
test_command = "python -m pytest -q"
# runner_image = "my-python-runner:latest"
```

- Dependency downloads are enabled by default. WizCoder builds a separate image using only dependency manifests and caches it by the base image ID and manifest contents. Use `--offline-dependencies` to require a prebuilt or cached image, or `--allow-dependency-downloads` to override a project setting.
- Tests run in a disposable copy as a non-root user with Docker networking disabled. `--allow-network` enables networking for project checks. The optional `--allow-shell` tool stays offline and its writes disappear after the command.
- Use `--test-command` to override the project check. Its exit status determines success. The default Python check requires at least one passing test. `--executor local` explicitly runs trusted Python code on the host using its installed dependencies.
- Changing the effective runner settings invalidates a saved verification. Use `docker image ls wizcoder-deps` to inspect cached images.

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
$env:WIZCODER_REPO_DOCKER_TEST = '1'
python -m pytest -q
```

The repository Docker checks use deterministic model actions and fresh locked fixtures. With Docker and model credentials configured, set `WIZCODER_REPO_LIVE_TEST=1` to run the Python fixture with the configured provider.

See [ROADMAP.md](ROADMAP.md) for the implementation phases.
