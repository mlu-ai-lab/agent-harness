# Domain Docs

How the engineering skills should consume this repo's domain documentation when exploring the codebase.

## Before exploring, read these

- **The glossary**: `GLOSSARY.md` at the repo root lists its sections; each term is its own file under `docs/glossary/<section>/<term>.md` (ADR 0123). `just glossary` prints every term at once; `grep -ril <word> docs/glossary` finds one.
- **`docs/adr/`**: read ADRs that touch the area you're about to work in. In multi-context repos, also check `src/<context>/docs/adr/` for context-scoped decisions.

If any of these files don't exist, **proceed silently**. Don't flag their absence; don't suggest creating them upfront. The `/domain-modeling` skill (reached via `/grill-with-docs` and `/improve-codebase-architecture`) creates them lazily when terms or decisions actually get resolved.

## File structure

Single context, with the glossary split one file per term, so two branches that add different terms never conflict:

```
/
├── GLOSSARY.md                        ← intro, how to add a term, the sections in order
├── docs/glossary/
│   ├── effects-and-identity/
│   │   ├── run-id.md                  ← "**Run id**:" then its lines, no blank line
│   │   └── thread.md
│   └── durability/
└── docs/adr/
```

To add a term, write `docs/glossary/<section>/<term>.md`, named after the term in lower case with each run of other characters as one `-`; never add terms to `GLOSSARY.md` itself. A new section is a new folder and a line in `GLOSSARY.md`. `just glossary check` (in `just check`) enforces this.

## Use the glossary's vocabulary

When your output names a domain concept (in an issue title, a refactor proposal, a hypothesis, a test name), use the term as defined in the glossary. Don't drift to synonyms the glossary explicitly avoids.

If the concept you need isn't in the glossary yet, that's a signal: either you're inventing language the project doesn't use (reconsider) or there's a real gap (note it for `/domain-modeling`).

## Flag ADR conflicts

If your output contradicts an existing ADR, surface it explicitly rather than silently overriding:

> _Contradicts ADR-0007 (event-sourced orders), but worth reopening because…_
