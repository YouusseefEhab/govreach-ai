# Contributing to MarketPilot AI

Start with the README and phase documents. Keep changes scoped to a feature or
fix, preserving existing API contracts and applied migration history.

1. Create a descriptive branch, for example `codex/campaign-ui`.
2. Implement a complete change and update relevant documentation.
3. Add meaningful tests for new workflows or failure handling.
4. Run backend tests, frontend unit tests and build/lint as applicable.
5. Open a pull request explaining the problem, behavior, and validation.

Use messages such as `feat(frontend): add campaign creation form`,
`fix(ai): handle provider timeouts`, or `docs: explain source review`.
Avoid combining unrelated changes or rewriting shared commit history.

Backend check, from `backend`: `.venv/Scripts/python.exe -m pytest -q`.
Frontend checks, from `frontend`: `node --test tests/*.test.mjs`,
`npm.cmd run lint`, and `npm.cmd run build` on Windows. Use the
[isolated PostgreSQL and browser procedure](README.md#disposable-postgresql-and-browser-tests)
for changes affecting persistence, authorization, or browser session behavior.
Automated tests use fake AI and mail, and live Gemini is disabled.

- Add an Alembic revision for schema changes; do not edit applied migrations.
- Preserve generation history and source snapshots.
- Editing resets content to draft; approval does not publish it.
- Commit only synthetic, reviewed evaluation examples; redact personal data.
- Never commit `.env`, tokens, private keys, database dumps, environments, or builds.

Agree on major architectural changes before implementation. Preserve the
current authentication, tenant authorization, and draft-review boundaries.
