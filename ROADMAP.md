# WizCoder roadmap

WizCoder supports two workflows. Generation takes a task and produces a Python solution. Repository mode works across files in an existing Git checkout and verifies proposed edits with the project's tests.

| Phase | Deliverables | Acceptance |
| --- | --- | --- |
| 1. Runner and verification | Docker default, explicit host and network settings, isolated dependencies, passing-test requirement, fixed acceptance tests, atomic output, failure exit status | Fake-model repair, Docker dependency smoke, and CLI regression tests |
| 2. Repository mode | LangGraph tool loop, tracked-file workspace, read/search/edit tools and sandboxed project tests, patch preview and explicit apply | A fake model changes two files, tests them together, and exports the resulting patch |
| 3. Sessions and terminal | Durable session history, resume, multi-turn TUI, /sessions, /rewind, /compact | Reopening a session restores its conversation and draft edits. Rewind restores the draft at a previous turn |
| 4. Context and delegation | Bounded context with compaction, permission checks, bounded read-only subagents | Large histories compact, a delegated inspection returns findings, and workers cannot mutate files |
| 5. Packaging and delivery | Run artifacts, optional browser image, setup docs and CI | CI tests the CLI and Docker runner with fixed fixtures. The browser smoke uses a local page |

Each phase should be independently reviewable and committed after its checks pass. Model output and repository contents are untrusted inputs. The operator controls execution, network access, and publishing changes to the original checkout.

## CLI follow-up

- **Model-aware compaction.** Repository sessions budget estimated tokens against the active model window, including space for the next response. The explicit window override is available for both repo and tui.
- **Reproducible offline verification.** Hashed Python locks and npm package locks prepare cached Docker images in a separate build. Only dependency manifests are sent to the builder. Tests use the cached image offline by default, and saved test status is tied to the selected runner settings.

See the README for supported lockfile formats, network flags, and smoke checks.
