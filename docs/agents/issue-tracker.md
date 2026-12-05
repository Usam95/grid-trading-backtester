# Issue tracker: Local Markdown

Issues and specs for this workspace live as Markdown files in `.scratch/`.

## Conventions

- One effort per directory: `.scratch/<effort-slug>/`.
- A conventional spec is `.scratch/<effort-slug>/spec.md`.
- Implementation issues are numbered files under `.scratch/<effort-slug>/issues/`.
- Triage state is recorded as a `Status:` line near the top of each issue.
- Comments and conversation history append under `## Comments`.

## Global ticket number allocation

Ticket numbers are globally unique across the `backtester` and
`backtester-azure-infra` repositories; they are not repository-local counters.
Before allocating a number in either repository, inspect both repositories'
issue maps and issue files, all active local and remote branch tips, linked
worktrees, and explicit reserved or proposed numbers in maps and handoffs.
Treat an unmerged, claimed, proposed, or otherwise active number as occupied.
Allocate the next integer above the highest occupied or reserved number found
across both repositories; do not infer availability from one checkout or from a
missing file on the current branch. Coordinate with active agents to prevent
concurrent allocations. If either repository or its active refs cannot be
inspected, do not allocate; report the inventory blocker first.

Reserve the selected number in the issue filename and map in the same change.
Update titles, dependency edges, links, branch-name examples, and implementation
handoffs together. A renumbering supersedes the earlier allocation; document
that supersession so old commits are not mistaken for active tickets.

## Publishing and fetching

To publish, create the appropriate file under `.scratch/<effort-slug>/`. To fetch, read the referenced path or numbered issue.

## Wayfinding operations

- **Map:** `.scratch/<effort>/map.md`.
- **Child:** `.scratch/<effort>/issues/NN-<slug>.md` with `Type:` and `Status:` metadata.
- **Blocking:** `Blocked by: NN, NN`; a ticket is unblocked when every listed ticket is resolved.
- **Frontier:** open, unblocked, unclaimed children in numeric order.
- **Claim:** change `Status: open` to `Status: claimed` before work.
- **Resolve:** append `## Answer`, set `Status: resolved`, and add a gist/link under the map's `## Decisions so far`.

## Current branch and worktree policy

`main` is the canonical baseline and representative branch. The former
`codex/regime-aware-research-studio-migration` integration branch is closed and
must not be used as a base or merge target.

For a ticket, create one dedicated `codex/ticket-NN-*` feature branch and
worktree from the current `main` tip after all blockers are resolved. Keep
implementation off `main`; merge the reviewed, verified feature branch back to
`main`. Ensure the selected issue Markdown is available in that worktree when
it is untracked at the main tip, and preserve unrelated user changes.
