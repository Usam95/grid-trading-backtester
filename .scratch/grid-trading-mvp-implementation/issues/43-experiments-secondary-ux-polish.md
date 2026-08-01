# 43 — Experiments secondary UX polish (F4, F5, F6, F8, F10)

**What to build:** Resolve the five remaining secondary (non-blocking) UX findings from the Experiments audit (`analysis/ui/experiments-workflow-analysis.html`) that were left open after Ticket 42 fixed the critical symbol-desynchronization defects (F1, F2, F3) and Ticket 41 fixed F7/F9: triplicated archive/dataset metadata (F4), a non-reactive workflow stepper (F5), a misleading "PENDING" badge (F6), locale-dependent numeric inputs (F8), and raw unformatted SHA-256 hashes inline in the UI (F10).

**Blocked by:** none (Ticket 42 already resolved; this ticket only touches presentational/UX code in `App.tsx`/`styles.css`, no shared state model changes).

**Status:** resolved

## Background

Ticket 42 fixed the three critical symbol-synchronization bugs found in the Experiments UX audit. The audit (`analysis/ui/experiments-workflow-analysis.html`) also documented five lower-severity, non-blocking findings that were deferred:

- **F4 — Triplicated archive/dataset metadata.** "Archive availability", "Active partitions", and "Stored locally" facts were repeated verbatim across three separate cards/panels (the "Selected market/What will run/Available locally" card, the "Why this verified range is selectable" panel, and a third `symbol-detail-grid setup-detail-grid` block inside `ProductionSetupGuidance`), with only the "Catalog snapshot" timestamp being unique to the third block.
- **F5 — Non-reactive workflow stepper.** The step-1 "Set up" item in the `WorkflowSteps` progress indicator always read the generic "Choose data and strategy inputs", even while production mode was actually blocked because no locally synchronized symbol/verified range had been selected yet — giving no visual signal that the operator's current state is blocked.
- **F6 — Misleading "PENDING" badge.** The archive status badge in the page header fell back to a bare `"PENDING"` string when the panel hadn't loaded yet, which reads exactly like a job-status word (`PENDING`/`RUNNING`/`COMPLETED` are all job statuses used elsewhere in the same UI), causing confusion between "the archive snapshot hasn't loaded" and "a job is pending".
- **F8 — Locale-dependent decimal separators.** The shared `NumberField` component used a native `<input type="number">`, which several browsers/OS locales render and parse using a comma decimal separator, silently breaking or confusing entry of grid bounds/prices for operators on non-US locales.
- **F10 — Raw SHA-256 hashes inline.** Full 64-character identity hashes (catalog identity, dataset id, manifest identity, backtest fingerprint, archive id) were rendered as raw unformatted `<code>` text inline in two provenance/evidence panels, with no truncation or copy affordance, making the panels hard to scan and the values hard to copy accurately.

Full write-up and code references: `analysis/ui/experiments-workflow-analysis.html` (findings F4, F5, F6, F8, F10).

## Acceptance criteria

- [x] The duplicated third metadata block inside `ProductionSetupGuidance` (`symbol-detail-grid setup-detail-grid`, repeating "Archive availability" / "Active partitions" / "Stored locally") is removed; its one unique fact ("Catalog snapshot" timestamp) is preserved by folding it into the existing "Why this verified range is selectable" panel instead of being deleted outright.
- [x] `ProductionSetupGuidance`'s props/signature no longer carry the now-unused `selected`/`catalogRetrievedAt` values once the duplicate block is removed.
- [x] The `WorkflowSteps` "Set up" step visually and textually indicates a blocked state (distinct styling plus explicit copy) when production mode has no locally synchronized symbol and/or no verified range selected yet, instead of always showing the generic "Choose data and strategy inputs" copy.
- [x] The archive status badge never renders a bare `"PENDING"` word; it is unambiguously scoped as an archive-specific status (e.g. `"Archive READY"` / `"Archive status loading…"`), distinguishable at a glance from job-status badges elsewhere in the UI.
- [x] The shared `NumberField` component accepts and correctly parses decimal input regardless of OS/browser locale (in particular, comma-as-decimal input must not silently corrupt or reject the value), while always displaying and emitting a dot-formatted numeric value to calling code — with no change to the numeric value contract (`onChange` still receives a `number`).
- [x] Long identity/hash values in the "Show technical provenance" and "Show archive maintenance and technical evidence" panels are visually truncated (not wrapped across multiple lines) while remaining fully present in the DOM (queryable/selectable/accessible by their full value), and each provides an explicit one-click "Copy" affordance that copies the untruncated value.
- [x] No regression to any existing Experiments frontend/browser test; in particular the existing assertion that the Data-workspace handoff panel's dataset id is discoverable by its full hash text must continue to pass unchanged.
- [x] New/updated frontend unit tests cover each of the five fixes (workflow-stepper blocked state, archive badge wording, comma-tolerant numeric input, identity-value truncation + copy-to-clipboard).
- [x] `frontend-typed` typecheck, unit tests, production build, and Playwright browser tests all pass with no regressions.
- [x] `analysis/ui/experiments-workflow-analysis.html` is updated to mark F4, F5, F6, F8, and F10 as resolved (matching the existing "Resolved — Ticket 42" annotation style used for F1/F2/F3/F7/F9), including an update to the priority-matrix status column.

## Definition of done

- [x] The triplicated archive/dataset metadata block is gone; its unique fact is preserved elsewhere; no unused props remain on `ProductionSetupGuidance`.
- [x] The workflow stepper communicates a blocked "Set up" state distinctly from its normal in-progress state.
- [x] The archive badge can never be confused with a job-status badge.
- [x] Numeric grid/price inputs tolerate comma decimal input and always display/emit dot-formatted values.
- [x] Long identity hashes are visually compact with a working copy-to-clipboard control, without breaking any test that queries them by full value.
- [x] All verification (typecheck/unit/build/browser) passes; the analysis artifact reflects the resolved status of F4/F5/F6/F8/F10.

## Comments

Source analysis: `analysis/ui/experiments-workflow-analysis.html`. This ticket was created retroactively after implementation began directly (per the user's request to just "tackle F4–F10" without a ticket-first step); the ticket is filed alongside the completed work to keep the tracker consistent with the Ticket 42/15 convention of "one ticket per resolved body of work, with a full Answer section."

## Answer

Implemented all five fixes in `gridlab-studio/frontend-typed/src/App.tsx` / `styles.css`:

- **F4:** Removed the trailing `symbol-detail-grid setup-detail-grid` block from `ProductionSetupGuidance`; removed its now-unused `selected`/`catalogRetrievedAt` props (and the call site's now-unnecessary arguments); added a `<p><strong>Catalog snapshot:</strong> …</p>` line to the existing "Why this verified range is selectable" `ExpandableInfo` panel to preserve that one unique fact.
- **F5:** Added a `setupBlocked?: boolean` prop to `WorkflowSteps`; the call site passes `mode === "production" && (!selected || !selectedRange)`. When true, the step-1 `<li>` gets an `active blocked` class (new `.workflow-steps li.active.blocked` / `> span` CSS, red-tinted via `--danger`) and copy changes to "Blocked — choose a locally synchronized symbol and verified range before running".
- **F6:** Changed the archive badge from `panel?.status?.toUpperCase() ?? "PENDING"` to `panel ? \`Archive ${panel.status.toUpperCase()}\` : "Archive status loading…"`.
- **F8:** Rewrote `NumberField` to use a controlled `<input type="text" inputMode="decimal">` with local string state; a `commit()` function tolerates a comma as the decimal separator on input but always calls `onChange` with a dot-parsed `number`, and the displayed text resets to the canonical `String(value)` on blur. `min`/`max`/`step` props are retained for call-site API compatibility but no longer applied to the DOM node (native number-input validation UI is gone by design, since the field is no longer `type="number"`).
- **F10:** Added a new `IdentityValue({ value })` component rendering the value's **full, untruncated text** inside a `<code className="identity-hash" title={value}>` (new CSS applies `overflow: hidden; text-overflow: ellipsis; white-space: nowrap; max-width: 260px` — truncation is purely visual, not a DOM/text change) plus a "Copy"/"Copied" button using `navigator.clipboard.writeText`. Swapped in for the two flagged sites: "Show technical provenance" (catalog identity, dataset id, manifest identity, backtest fingerprint) and "Show archive maintenance and technical evidence" (catalog id, archive id, dataset id). Other pre-existing `<code>` usages (e.g. joined partition-identity lists, job-card identities) were deliberately left unchanged — out of scope per the finding's specific citations.

A first draft of `IdentityValue` manually sliced the string for display (`value.slice(0, 10) + "…" + value.slice(-6)`), which broke the existing test asserting the Data-workspace handoff dataset id is discoverable by its full hash text (`findByText(handoffBrowser.datasets[0].dataset_id)`). Fixed by switching to CSS-only visual truncation while keeping the full string as the actual DOM text content — this preserves full-text accessibility/searchability while still visually shortening the display.

Added five new regression tests to `App.test.tsx`: workflow-stepper blocked-state copy, archive badge wording (`Archive READY`, never bare `PENDING`), `NumberField` comma-tolerant input round-tripping to a dot-formatted display, and `IdentityValue` truncation (`.identity-hash` class present) plus copy-to-clipboard (mocking `navigator.clipboard.writeText`, asserting the button's text content flips to "Copied").

Verification: `pnpm run typecheck` ✅, `pnpm run test` (26/26, including the 5 new tests plus the pre-existing Ticket 15 reconnect test) ✅, `pnpm run build` ✅, `pnpm run test:browser` (10/10 executed specs, 1 pre-existing skip) ✅ — all via the vendored `.tools/node-v24.14.0-win-x64` + `.tools/pnpm-portable.cmd` toolchain, backend running on `127.0.0.1:8000` for the real-backend specs.

`analysis/ui/experiments-workflow-analysis.html` updated with "Resolved — Ticket 43" annotations against F4, F5, F6, F8, and F10, and the priority-matrix status column updated accordingly.
