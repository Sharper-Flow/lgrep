# lgrep product vision

Purpose, goals, and non-goals for `lgrep`. An agent reads this before it settles a direction question that no law or decision answers. It is guidance, not Product law.

## Purpose

`lgrep` is a code-intelligence server for AI coding agents. It speaks the Model Context Protocol, so an agent can search a codebase by meaning when it does not know a name, and by symbol when it does. Without it, an agent explores a repository with `glob`, `grep`, and random file reads, and repeats that work in every session ([README](../../README.md)).

## Who it serves

- **Primary:** AI coding agents, such as OpenCode, that work in local Git repositories on one workstation.
- **Also:** the people who operate those agents. They install lgrep, set its limits, and read what it reports about its own state.
- **Outside the boundary:** anyone who needs a hosted or multi-tenant service. A shared local daemon can serve multiple sessions. Indexes stay on the machine; semantic search sends queries and chunks for embedding to the Voyage API, and remote symbol indexing uses the GitHub API ([README](../../README.md)).

## Goals

The examples below are observed measures, not future performance commitments.

| Goal | Measure on record |
|---|---|
| Answer from indexes that persist between sessions, so exploration is not repeated | Semantic and symbol indexes on disk per repository ([README](../../README.md)) |
| Keep one shared daemon fast and bounded under many concurrent sessions | Abandoned jobs end and free their worker; queries do not wait behind builds ([#3](https://github.com/Sharper-Flow/lgrep/pull/3), [#28](https://github.com/Sharper-Flow/lgrep/pull/28)) |
| Keep memory flat in a long-lived daemon | Idle RSS stayed at 697–792 MiB in a 10-cycle probe ([#48](https://github.com/Sharper-Flow/lgrep/pull/48)) |
| Keep cache size bounded | One LanceDB cache fell from 9.3 GiB to 1.7 GiB after table-version cleanup ([#50](https://github.com/Sharper-Flow/lgrep/pull/50)) |
| Report honestly what a result covers | Callers should be able to distinguish complete from partial results, including literal search at the result cap. Remote symbol job status reports observed truncation causes as an existing example ([operations](../../docs/operations.md#explicit-symbol-index-jobs)). |
| Delete nothing through MCP unless the server operator grants it | Destructive tools are listed only under `LGREP_ALLOW_DESTRUCTIVE_MCP` ([CHANGELOG 4.0.0](../../CHANGELOG.md)) |

## Non-goals

- **Hosted or multi-tenant service.** lgrep is local-first and keeps indexes on the machine ([README](../../README.md)).
- **Replacing the host's search for every query.** lgrep provides local literal search as well as semantic and symbol lookup; the host's search remains useful for exact text, regex, and fallback cases ([tool routing instructions](../../instructions/lgrep-tools.md)).
- **Agent orchestration.** lgrep answers tool calls. It does not plan, sequence, or coordinate work.
- **Free-form chat or code generation.** lgrep retrieves code and symbols; it does not write them.
- **Weakening a safety limit to obtain a passing result.**
