# Contributing

Thanks for your interest in `zcj-dev/sentra`! SENTRA is a hand-written edge AI agent runtime: ReAct engine + three-tier memory + task planning and reflection, runs on edge CPU with auditable execution traces. Contributions are welcome.

## How to contribute

1. **Fork** this repository to your own GitHub account.
2. Create a new branch from `main`: `git checkout -b your-change`.
3. Make your changes, then commit with a clear message (see [Commit style](#commit-style)).
4. Push the branch and open a Pull Request against `zcj-dev/sentra:main`.
5. Keep the PR focused on one topic; large refactors should be split into smaller PRs.

## What is welcome

- Fixing typos, broken links, or outdated info in `README.md` / `README.en.md`
- Improving the ReAct engine, sidecar layer (timeout / correction / trace / degradation), memory, or planner
- Adding new built-in tools or improving RAG retrieval
- Improving tests (the suite must stay fully offline — no Ollama, no API key)
- Improving `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `SECURITY.md`, or `.github/` templates

## What to avoid

- Do **not** commit real secrets, API keys, or credentials. Use `.env.example` placeholders only.
- Do **not** add heavy framework dependencies (LangChain, etc.) without discussion — this project stays zero-framework.
- Do **not** modify commit history belonging to other contributors without consent.

## Commit style

Use conventional commits where practical:

```
feat: add something new
fix: fix something broken
docs: documentation only changes
style: formatting
refactor: refactoring code
test: adding missing tests
chore: build process, auxiliary tools
```

Example: `feat(sentra): add adaptive timeout tiers`

## Code of conduct

This project follows the [Contributor Covenant Code of Conduct](./CODE_OF_CONDUCT.md). By participating, you agree to uphold it.

## License

By contributing to `zcj-dev/sentra`, you agree that your contributions will be licensed under the [MIT License](./LICENSE).

## Questions?

Open an [issue](https://github.com/zcj-dev/sentra/issues) or email `jzc181068@gmail.com`.
