# 91 — Add persistent V2 durable-job visibility

**Type:** implementation / frontend / backend / operator-studio

**What to build:** Replace the static Research Studio V2 job indicator with a backend-owned, persistent summary of the current project's durable research work. Users must be able to leave a workspace, navigate elsewhere, refresh, and still discover and reattach to benchmark/search jobs without the browser becoming a second job store.

**Blocked by:** None — the shared durable research-job lifecycle is already available.

**Status:** ready-for-agent

## Why this ticket exists

The V2 header always displays `No active jobs`, while benchmark and search destinations can now start durable work and expose per-workspace job rows. This is honest about the absence of a header contract but no longer faithful to the implemented product: work can be running while the persistent shell says otherwise.

The V2 product contract requires the durable-jobs affordance to remain visible while navigating and to show running, queued, cancelling, failed, and completed work with reattachment links. The existing `SqliteStudioRunStore` and job-family seams remain authoritative.

## Required behaviour

- The persistent header or an immediately adjacent disclosure loads a compact backend-owned summary for the active project.
- Running, queued, resumable, cancelling, failed, and completed states are distinguishable without relying on colour.
- Each item links to the owning project and the correct Research, Results, or benchmark/search detail context for reattachment.
- Status refresh is bounded and does not load heavy result bodies, duplicate job persistence, or recalculate progress in the browser.
- Project isolation is preserved: work from another project is never displayed as the active project's work.
- Offline, stale, reconnecting, and empty states explain what is known and provide a safe retry/reattach action.

## Acceptance criteria

- [ ] Starting a durable benchmark or search job causes the persistent V2 affordance to show the backend lifecycle state without requiring the user to remain on the originating destination.
- [ ] Navigating to Data, Results, Candidates, and the project landing context preserves discoverability of the active job and provides a working reattachment link.
- [ ] Refresh and reopen restore the same job identity and current backend state; no browser-memory-only job record is used.
- [ ] Terminal completed, failed, cancelled, and interrupted work remains discoverable with the backend reason and an appropriate next action.
- [ ] The summary is bounded to lifecycle/progress/identity facts and never embeds full trial or result artifacts.
- [ ] Two projects with overlapping job identifiers remain isolated in the header and linked destination.
- [ ] Keyboard, screen-reader, 390 px layout, offline, and reduced-motion behavior are covered by focused frontend and browser tests.
- [ ] The ticket Answer identifies the reused backend job seam and proves that no second job store was introduced.

## Non-goals

- Do not add trading controls, Paper/Testnet/live authority, or runtime commands.
- Do not redesign the global V2 shell or change the authority-context language.
- Do not replace the detailed job views in Research or Benchmarks; the header is a compact cross-navigation summary.

## Verification and handoff

Verify the lifecycle through real backend responses for at least one benchmark and one parameter-search job. Include refresh/reopen and project-isolation cases. Keep heavy result payloads out of the polling assertion and record any backend timing budget used by the summary.
