## Project state

- Development follows the loop in `docs/development.md`. Start every session by reading `docs/status.md`, then the spec in progress in `docs/specs/`.
- Design docs: `docs/requirements.md`, `docs/architecture.md`, `docs/design.md`, `docs/exchange-parity.md`, `docs/agent-mode.md`.
- Git: branch `main`, one commit per finished feature (or phase checkpoint), then push `main` to `origin` (the private repo github.com/MateoEtchepareDev/paper-trading). Claude commits and pushes without asking (user decision, 2026-12-10).

## graphify

This project has a knowledge graph at graphify-out/ with god nodes, community structure, and cross-file relationships.

Rules:
- For codebase questions, first run `graphify query "<question>"` when graphify-out/graph.json exists. Use `graphify path "<A>" "<B>"` for relationships and `graphify explain "<concept>"` for focused concepts. These return a scoped subgraph, usually much smaller than GRAPH_REPORT.md or raw grep output.
- If graphify-out/wiki/index.md exists, use it for broad navigation instead of raw source browsing.
- Read graphify-out/GRAPH_REPORT.md only for broad architecture review or when query/path/explain do not surface enough context.
- After modifying code, run `graphify update .` to keep the graph current (AST-only, no API cost).
