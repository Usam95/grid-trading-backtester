# 54A — Add conditional configuration disclosure

**What to build:** Make Research Studio configuration fields react to the
backend-owned semantic choices that control whether those fields are active.

**Blocked by:** 54 — Deliver guided regime-aware configuration.

**Status:** resolved

## Required behaviour

- Add typed backend catalogue activation rules rather than duplicating strategy
  dependencies in React.
- Cover the currently proven engine dependencies: rolling versus ATR range
  inputs, ATR-only rung spacing, and martingale-only sizing controls.
- Guided mode hides inactive fields but reports how many were hidden and why.
- Advanced mode keeps the complete catalogue visible, disables inactive
  controls, and explains the controlling choice beside each field.
- Preserve draft values when presentation changes, but normalize inactive
  fields to canonical defaults for effective configuration identity.
- Backend review remains authoritative and reports every active and ignored
  path. Inactive fields must not affect configuration identity or later search
  eligibility.
- Dynamic disclosure uses native disabled controls, preserves focus on the
  controlling field, and announces the changed field count through a stable
  polite status region.

## Acceptance criteria

- [x] Rolling shows range lookback and makes range ATR multiplier inactive; ATR
  does the inverse.
- [x] ATR spacing activates spacing ATR multiplier; arithmetic/geometric spacing
  makes it inactive.
- [x] Martingale sizing activates its factor and maximum-step controls; other
  sizing modes make them inactive.
- [x] Guided hides inactive fields with an explicit summary; Advanced displays
  them disabled with a field-specific reason.
- [x] Inactive values cannot change effective identity and are returned in
  `ignored_fields`; active/search-eligible values remain in `active_fields`.
- [x] Focus, accessible descriptions, keyboard operation, and responsive layout
  remain correct.
- [x] Focused backend, frontend, typecheck, build, and browser tests pass.

## Non-goals

- Do not implement parameter search or benchmark execution.
- Do not make the browser authoritative for configuration validity or identity.
- Do not hide general ATR classifier controls merely because range derivation is
  rolling; the classifier still uses them.

## Required branch, commit, merge, and next ticket

- Integration base: `codex/regime-aware-research-studio-migration`, with Ticket 54 merged
- Feature branch: `codex/ticket-54a-conditional-configuration-disclosure`
- Required commit message: `feat(studio): disclose active configuration fields`

After focused verification and review, merge with `--no-ff` into the integration
branch. Ticket 55 remains the next main migration ticket.

## Answer

Added a typed `active_when` catalogue contract with backend validation that every
controller exists, precedes its dependent field, uses a supported predicate, and
provides an operator-facing inactive reason. The catalogue now declares the
proven engine dependencies for rolling/ATR range inputs, ATR rung spacing, and
martingale-only sizing controls.

Guided mode hides inactive controls and announces the count through a stable
polite status region. Advanced preserves the complete 60-field catalogue, shows
inactive controls as native disabled inputs, links each control to its reason,
and labels it ineligible for search while inactive. Switching a controller keeps
the current draft values in browser state and does not move focus.

Backend review applies the same rules, restores every inactive field to its
canonical default before validation/identity, and reports it in `ignored_fields`
rather than `active_fields`. Dormant spacing and martingale values therefore no
longer create false configuration identities. ATR-range warm-up no longer counts
the inactive rolling lookback; classifier ATR inputs remain active.

Evidence: Ticket 54/54A backend regression tests `9 passed`; Ruff passed;
Research Studio V2 typecheck passed; Vitest `39 passed`; production build passed;
and the focused real-backend Guided/save/reload/Advanced/narrow Playwright flow
passed. Existing Pydantic schema-shadow, FastAPI lifecycle, Starlette TestClient,
and local PowerShell profile warnings remain unchanged.
