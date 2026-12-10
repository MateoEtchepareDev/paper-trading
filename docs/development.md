# Development loop

How the app is built, feature by feature, until [status.md](status.md) is all done.

## Roles

| Role | Who | Does | Does not |
|------|-----|------|----------|
| Lead | Claude (main session, Opus) | Writes each spec, splits the work, reviews the code against the spec, decides when a feature is done, updates the docs. | Write most of the code. |
| Builder | Haiku agent | Writes the code and the unit tests for one task in the spec. | Change files outside its task, or change the spec. |
| Tester | A different Haiku agent | Checks every acceptance criterion: writes extra tests, runs the checks, tries edge cases, reports failures with exact output. | Edit source code (only tests). |

The tester never tests code it wrote, so mistakes are not hidden.

## One loop per feature

```
1. Spec      Lead writes docs/specs/Fnn-name.md
2. Build     Builder agents implement the tasks (in parallel when files do not overlap)
3. Test      Tester agent checks every acceptance criterion
4. Fix       Failures go back to a builder, at most 3 rounds, then the lead fixes them
5. Review    Lead reads the diff against the spec and the architecture rules
6. Done      Lead updates status.md and the spec, commits, runs graphify update
```

### 1. Spec

Each spec in `docs/specs/` has:

- **Goal:** one or two sentences, with the requirements it covers (R1 to R22).
- **Scope:** what is in and what is left for later.
- **Files:** the files it creates or changes, following [design.md](design.md#4-files).
- **Interfaces:** function signatures, models, MCP tools and REST routes, with types.
- **Tasks:** small pieces, each one for a single builder.
- **Acceptance criteria:** numbered, each one testable (AC1, AC2...).
- **Test plan:** which tests prove each criterion, and the commands to run them.

### 2. Build

The builder gets the spec, the task, the architecture rules and the files it may touch. It must deliver code with tests and run `uv run pytest`, `uv run ruff check` and `uv run pyright` before reporting.

### 3. Test

The tester gets the spec and the acceptance criteria, but not the builder's report. For each criterion it reports pass or fail, the test that proves it and the command output.

### 4. Quality gates

A feature is done only when:

- Every acceptance criterion passes.
- `pytest`, `ruff check` and `pyright` are clean (and `npm test`, `npm run lint` and `tsc` for web features).
- The dependency rule holds: `domain` imports nothing from `application` or `adapters`.
- No network in unit tests. Tests that need Binance or Yahoo are marked `network` and run separately.
- The lead has reviewed the diff.

### 5. Done

The lead fills in the spec's **Result** section and the feature's row in [status.md](status.md):

- **Finished:** the date.
- **How to test it:** the commands a person can run.
- **How it was tested:** the tests added, the results (counts, and which criteria passed) and any manual checks.
- **Known limits:** what is left for later.

Then it makes one git commit for the feature (or phase) on `main` and pushes it to `origin`, the private repo github.com/MateoEtchepareDev/paper-trading.

## Cost policy

Use only enough agents to test properly:

- One builder and one tester per feature by default. More builders only when tasks are large and touch separate files.
- Small features that depend on each other can share one loop.
- Builders and testers use Haiku. The lead does the specs and reviews.
- Fix rounds stop at 3. After that the lead fixes the code directly.

## LLM tests (local model)

The end-to-end tests where an LLM drives the app through MCP use the team's local model, not Claude:

- Ollama at `http://10.1.1.52:11434`, model `qwen3.5:27b` (RTX 3090, 16k context, tool calling works).
- The test harness (`backend/tests/llm/`) lists the MCP tools, passes them to Ollama's `/api/chat` as tools, runs the tool calls against the app and loops until the model answers.
- The server is shared with the ebook project's hunts: run LLM tests one at a time, do not load other models on it, and never touch that project's n8n or containers.
- LLM tests are marked `llm` and are not part of the normal test run. Settings: `PT_TEST_LLM_URL`, `PT_TEST_LLM_MODEL`.
- The 16k context is a good stress test of principle 4: tool results must stay short.

## Resuming in a new session

Nothing depends on a chat session. To continue, read in this order:

1. [status.md](status.md): which feature is next and what is in progress.
2. The spec of the feature in progress in `docs/specs/`, and its **Progress** section.
3. `git log --oneline`: one commit per finished feature, and work-in-progress commits.

The lead writes progress into the spec after every step (spec written, build done, test results, fix round), so a new session can pick up mid-feature.

## Rules for all agents

- Follow [architecture.md](architecture.md) and [design.md](design.md). If a spec conflicts with them, stop and report it.
- Python 3.12 with uv. Types everywhere. Small functions. No comments that only repeat the code.
- Backend messages are in English and carry codes. The UI texts live in the web app.
- Never use real money, API keys or private endpoints.
- Do not push, publish or install anything outside the project.
- Report a gate as passing only if you ran it after your last edit, including test files you added. `npm run typecheck` also checks `web/e2e`, and `npm run build` fails on type errors, so a failed build leaves e2e running against an old `web/dist`.
- Everything you start (servers, sandboxes, browsers) is stopped by its own teardown. Never kill processes by id.
