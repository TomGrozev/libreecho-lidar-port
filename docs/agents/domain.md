# Domain Docs

How the engineering skills should use this repo's domain documentation while exploring the
codebase.

## Before you explore, read these

- **`GLOSSARY.md`** at the repo root, which defines the boot-chain, hardware and LibreEcho terms
  the plan and notes use.
- **[docs/status.md](../status.md)** for what works and what does not, and
  **[docs/plan.md](../plan.md)** for the phases and gates.

## File structure

The repository layout is tabled in [AGENTS.md](../../AGENTS.md), under "What lives where".
This repo is single-context: `GLOSSARY.md` at the root, the top-level guides, `docs/`,
`lab-notes/` (generated, never edit by hand), `tools/` and the git-ignored `private/` and
`work/` trees.

## Use the glossary's vocabulary

When your output names a domain concept (in an issue title, a refactor proposal, a hypothesis, a
test name), use the term as defined in `GLOSSARY.md`. Don't drift to synonyms the glossary
explicitly avoids.

If the concept you need isn't in the glossary yet, that's a signal: either you're inventing
language the project doesn't use (reconsider) or there's a real gap (note it for
`/domain-modeling`).
