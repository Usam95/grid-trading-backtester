# 91 — Add persistent V2 durable-job visibility

**Type:** implementation / frontend / backend / operator-studio

**What to build:** Replace the static Research Studio V2 job indicator with a backend-owned, persistent summary of the current project's durable research work. Users must be able to leave a workspace, navigate elsewhere, refresh, and still discover and reattach to benchmark/search jobs without the browser becoming a second job store.

**Blocked by:** None — the shared durable research-job lifecycle is already available.

**Status:** resolved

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

- [x] Starting a durable benchmark or search job causes the persistent V2 affordance to show the backend lifecycle state without requiring the user to remain on the originating destination.
- [x] Navigating to Data, Results, Candidates, and the project landing context preserves discoverability of the active job and provides a working reattachment link.
- [x] Refresh and reopen restore the same job identity and current backend state; no browser-memory-only job record is used.
- [x] Terminal completed, failed, cancelled, and interrupted work remains discoverable with the backend reason and an appropriate next action.
- [x] The summary is bounded to lifecycle/progress/identity facts and never embeds full trial or result artifacts.
- [x] Two projects with overlapping job identifiers remain isolated in the header and linked destination.
- [x] Keyboard, screen-reader, 390 px layout, offline, and reduced-motion behavior are covered by focused frontend and browser tests.
- [x] The ticket Answer identifies the reused backend job seam and proves that no second job store was introduced.

## Non-goals

- Do not add trading controls, Paper/Testnet/live authority, or runtime commands.
- Do not redesign the global V2 shell or change the authority-context language.
- Do not replace the detailed job views in Research or Benchmarks; the header is a compact cross-navigation summary.

## Verification and handoff

Verify the lifecycle through real backend responses for at least one benchmark and one parameter-search job. Include refresh/reopen and project-isolation cases. Keep heavy result payloads out of the polling assertion and record any backend timing budget used by the summary.

## Answer

Implemented persistent V2 durable-job visibility using the existing
`SqliteStudioRunStore` lifecycle boundaries.

- Added the project-scoped `GET /api/studio/research/projects/{project_id}/durable-jobs/summary` contract. Search rows come from `studio_research_search_job_lifecycle`; benchmark lifecycle and identity facts are extracted from the existing benchmark job table without materializing trial ledgers or result artifacts. Results are bounded to 20 records by default and report `total`/`truncated`.
- Added explicit `QUEUED`, `RUNNING`, `RESUMABLE`, `CANCELLING`, `FAILED`, `COMPLETED`, `CANCELLED`, and `INTERRUPTED` states, with backend reasons, progress, phase, checkpoint, elapsed/work facts, and benchmark artifact identity only.
- Replaced the static V2 header indicator with a native keyboard-accessible disclosure. It is project-scoped, polls every 3 seconds, retains the last backend response as stale/offline or reconnecting, exposes honest loading/error/unsupported/empty states, and links active/terminal work back to Research, Results, or benchmark detail. No browser job store, local persistence, or trading authority was added.
- Added research-stage/job deep links and focus/reattachment handling for benchmark and parameter-search views. Existing V2 authority language and research-only boundary are unchanged.
- Regenerated both frontend OpenAPI contracts and typed bindings. Existing user-owned `frontend-research-v2-dist` changes were preserved and excluded from this ticket.

Evidence:

| Command | Result | Evidence |
| --- | --- | --- |
| `$env:PYTHONPATH='gridlab\\src;gridlab-studio'; .\\.venv\\Scripts\\python.exe -m pytest gridlab-studio/tests/test_ticket91_durable_job_visibility.py -q` | 2 passed | Real `SqliteStudioRunStore` summary and FastAPI route; benchmark + parameter-search records, interrupted/failed reasons, bounded payload, overlapping identifiers, and project isolation |
| Focused OpenAPI contract assertion with `test_ticket91_durable_job_visibility.py` | 3 passed | Summary schema/route is present in the Studio contract |
| V2 `vitest run` | 12 files, 81 tests passed | Header lifecycle states, offline/reconnecting/empty behavior, links, client path, routing, backend-port ownership, and no browser storage |
| V2 `tsc -b --pretty false` | passed | Typed frontend contract and implementation |
| Playwright `research-v2-shell.spec.ts --grep "selects backend benchmark choices"` | 1 passed | Benchmark and parameter-search start, persistent summary refresh, reattachment, navigation across Data/Research/Results/Candidates/project landing, refresh/reopen, keyboard, 390 px overflow, and reduced-motion behavior |
| Playwright real-backend project navigation regression | 1 passed | Existing V2 real backend create/navigate/refresh/reopen flow remains green |
| `git diff --check` | passed | No whitespace errors |

The browser lifecycle case is fixture-backed for deterministic start timing;
the backend contract tests exercise real store/API responses for both job
families. A full legacy `test_studio_contract.py` run was not completed because
it includes unrelated long-running execution tests; its focused OpenAPI
assertion passed. No complete historical baseline gate was run.

Known warnings are pre-existing: Starlette/httpx TestClient deprecation,
FastAPI `on_event` deprecation, Pydantic `schema` field-shadow warnings, and
Node's `NO_COLOR`/`FORCE_COLOR` warning during browser tooling. Vite/Vitest/
Playwright required approved escalated execution on this Windows sandbox due to
child-process `spawn EPERM`.
