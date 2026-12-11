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

## General-purpose repository workflow

| Phase | Scope | Verification |
| --- | --- | --- |
| 1. Automatic project setup | Repo-first dashboard, Python and npm detection, optional project configuration, bundled runners and cached dependency images | Deterministic Python and Node bug reports cover automatic setup, offline test flags, two-file patches and explicit apply. Opt-in tests exercise a real Docker engine and a live provider. |
| 2. Complete repo editing | Draft-only rename and delete, line ranges, selected untracked files | Resume a draft with a selected untracked file, preview rename and deletion, then explicitly apply. Draft edits invalidate verification. |
| 3. Task-aware verification | Focused pytest or Node checks, configured project checks, session and dashboard results | A focused pass leaves a draft unverified. Resuming and passing the configured check allows explicit apply, and the dashboard displays the command, outcome, and patch. |

The Python runner supports hashed wheel locks. The Node runner supports npm v2 and v3 locks for public registry dependencies without workspaces. Use a project working directory to select a component of a larger checkout.

The acceptance milestone is complete. Deterministic fixtures and both real Docker fixtures passed. A live OpenRouter run passed at least once, while the free-model route remains an optional, provider-dependent smoke test.

## Next phase: repository hardening

The next phase should improve reliability around the workflow already in place before adding more package managers.

| Work item | Outcome | Acceptance check |
| --- | --- | --- |
| Provider failure handling | Preserve the draft and show actionable provider errors, including rate limits, unavailable models, and structured-output failures | Simulated provider failures leave the session resumable and do not modify the checkout |
| TUI setup and verification panel | Show project type, working directory, lockfile, runner image, dependency-cache state, command, scope, and result in one place | A fresh Python and Node session exposes the resolved settings before execution and the complete check history afterward |
| Patch safety | Add regression coverage for rename, delete, selected untracked files, config changes, and stale verification | Every draft mutation invalidates verification and `/apply` rejects stale settings |
| Runner configuration | Make `wizcoder.toml` validation and CLI precedence explicit in help and diagnostics | Conflicting project settings produce a clear error and CLI overrides are reflected in the verification key |
| Acceptance workflow | Add a documented manual smoke script for fresh locked Python and Node repositories | One command sequence prepares dependencies, repairs a seeded failure, runs offline checks, previews a patch, and applies it |

Do not add Poetry, uv, pnpm, or workspace support until this phase is complete. Those formats should each get their own lockfile validation and deterministic fixture rather than sharing assumptions with the current Python and npm runners.
