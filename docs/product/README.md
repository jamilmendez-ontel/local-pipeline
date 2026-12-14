# Local Pipeline · Product documentation

The current, whole-system picture of the Ontel data pipeline (Swift, Gmail, Google and OnPoint into OntelDB).
Operating detail and feature history stay in the root [README](../../README.md), `docs/specs/` and `docs/superpowers/`.

| # | Document | Answers | Main reader |
|---|---|---|---|
| 01 | [Product requirements](./01-prd.md) | What, for whom, why, how measured | Management |
| 02 | [Technical requirements](./02-technical-requirements.md) | Architecture, integrations, runbook, decisions, gaps | Developers, IT |
| 03 | [Pipeline flow](./03-app-flow.md) | Every workflow, schedule, chain and email | Everyone |
| 04 | [Design guide](./04-design-guide.md) | Run emails, reports, naming, writing rules | Developers |
| 05 | [Backend schema](./05-backend-schema.md) | Schemas, tables, functions, security, migration ledger | Developers |
| 06 | [Roadmap and open items](./06-roadmap.md) | Shipped, in flight, decisions, backlog | Management |

This repo has no screens, so 03 lists workflows instead of pages and 04 covers emails and reports instead of UI.

## Keeping these current
1. Same PR: a change to a workflow, schedule, recipient, env var, integration, schema or decision updates the matching doc.
2. `node scripts/check-product-docs.mjs` (also in CI) fails when a migration or a workflow file is missing from the docs.
3. The pre-merge review confirms the docs moved with the code.
4. Bump "Last reviewed" when you re-read a doc against the code.
5. This repository is public: no member names, no personal data, no secret values.
