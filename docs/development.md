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

Then it makes one local git commit for the feature.

## Rules for all agents

- Follow [architecture.md](architecture.md) and [design.md](design.md). If a spec conflicts with them, stop and report it.
- Python 3.12 with uv. Types everywhere. Small functions. No comments that only repeat the code.
- Backend messages are in English and carry codes. The UI texts live in the web app.
- Never use real money, API keys or private endpoints.
- Do not push, publish or install anything outside the project.
