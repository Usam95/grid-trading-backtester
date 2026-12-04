# 114 — Prevent historically exposed ranges from qualifying as unseen holdouts

## Ticket 118 calendar supersession

Ticket 118's 10-month reserved interval is still historically exposed. This
calendar change does not make it unseen, authorize its evaluation, or weaken
the exposure snapshot gate. Preserve the exact exposure classification and
fail-closed behavior specified here for new freezes and restarts.

**Type:** research integrity / holdout provenance / promotion eligibility

**System topic:** Historical data-exposure lineage and novelty checks for a
promotion holdout.

**What to build:** Prevent a range already used by historical research from
being designated or represented as an unseen promotion holdout. Bind the
decision to immutable exposure metadata and fail closed when historical
lineage is incomplete. Do not select or declare a replacement interval in this
ticket.

**Blocked by:** 101, 103 (both resolved).

**Blocks:** Promotion claims that rely on an unseen holdout.

**Status:** resolved

The operator approved implementation on 2026-12-03. This approval does not
authorize a qualification run or designate any future holdout.

## Evidence and existing controls

The investigation records that Tickets 49–51 consumed the complete
`[2021-07-01, 2026-07-01)` interval. Its nominal final twelve months were
therefore historically exposed and cannot serve as an unseen promotion
holdout.

Ticket 101 establishes the development/holdout boundary for new Ticket 16–18
evidence and explicitly requires historical artifacts and dependent Ticket 20
decisions to be requalified. It preserves those old artifacts, but does not
maintain a durable, cross-artifact exposure ledger or prevent an already-used
range from being declared unseen by later work.

Ticket 103 atomically consumes a holdout for one candidate family and protects
that claim from concurrent substitution. Its single-use boundary does not
reconcile pre-existing historical artifacts or exposures across different
candidate families and freezes. Together, Tickets 101 and 103 do not prevent
historically exposed data from being presented as an unseen holdout.

This finding uses interval and artifact metadata only. No holdout values were
read for this proposal.

### Ticket 112 metadata-only follow-up

Ticket 112's bounded Search records report `holdout_exposed=false`, and no
holdout replay was launched. A separate legacy `evidence_and_audit` response
was recorded as archive-wide and included summaries outside the requested
range. Available records cannot establish whether those summaries included
the locked holdout, so holdout integrity for that response remains unverified.
The Search-job flag does not attest the separate audit response.

The Ticket 112 source diff changes engine, exchange-quantization, and grid
strategy code plus focused tests and capacity reports. It does not change
`gridlab-studio/backend`, research-data access, or holdout-isolation code; this
finding is not a Ticket 112-introduced holdout-isolation regression. No
holdout values were accessed and the potentially exposing request was not
repeated. Track this metadata uncertainty under Ticket 114 without starting
implementation or requalification under this proposal.

## Required implementation

- Define a backend-owned exposure record using immutable source and derived
  dataset lineage, symbol, interval, data-resolution/derivation policy, exposure
  kind, and the consuming artifact, job, candidate, or freeze identity.
- Preserve exact half-open time ranges and detect overlap through source
  lineage, including derived-dataset aliases; a new identity hash alone must not
  make previously exposed source data appear unseen.
- Inventory historical artifact and decision metadata, including the known
  Tickets 49–51 full-window use. Classify incomplete or unverifiable history as
  `unknown` or `exposed`, never as `unseen` by default.
- Before any new promotion holdout is frozen or evaluated, consult an immutable
  exposure snapshot. Refuse overlapping or unknown ranges before any evaluation
  callback can run, and bind the snapshot identity and outcome into the freeze
  and resulting evidence.
- Extend the existing Ticket 103 durable boundary where applicable. Do not add
  a competing registry or let a browser, caller-supplied flag, or new dataset
  hash decide that a range is unseen.
- Keep historical artifacts intact. Keep requalification of prior evidence as
  a separately authorized activity; this ticket must not manufacture a
  qualification result.
- Require a separate human-reviewed source and calendar decision before any
  future interval is declared unseen. Do not pick or silently substitute a
  historical interval here.

## Acceptance criteria

- [x] A deterministic metadata-only regression proves an overlapping historical
      source range remains exposed when represented through a newly derived
      dataset identity.
- [x] Exact half-open boundary and symbol/resolution cases distinguish true
      overlap from adjacent non-overlapping ranges.
- [x] Missing, legacy, or conflicting lineage is `unknown`/`exposed` and cannot
      pass an unseen-holdout gate.
- [x] Existing artifact and decision metadata is inventoried without reading
      holdout values; the known Tickets 49–51 exposure is not silently cleared.
- [x] The holdout-freeze path checks and binds the exposure snapshot before any
      runner starts, while retaining Ticket 103's atomic single-family
      consumption and recovery behavior.
- [x] Concurrent claims and restart/reopen behavior cannot bypass or stale the
      exposure check.
- [x] Tests use synthetic metadata and prove no runner is invoked on exposed or
      unknown ranges. No real holdout values are accessed.
- [x] No calendar, future holdout interval, or qualification outcome is chosen
      by the implementation agent.

## Non-goals

- Do not read, evaluate, expose, or tune against locked-holdout values.
- Do not relabel the historically exposed final twelve months as unseen.
- Do not pick another interval or start a full-scale requalification run.
- Do not rewrite or delete historical artifacts.
- Do not implement Tickets 112 or 113, or change online-runtime/trading
  authority.

## Branch, commit, and completion

- Integration base: `codex/regime-aware-research-studio-migration`
- Proposed feature branch if approved:
  `codex/ticket-114-historical-holdout-exposure-guard`
- Keep implementation unstarted until a human approves this proposal and its
  data-exposure taxonomy.

## Answer

Implemented an immutable backend exposure snapshot and bound it to new holdout
freezes. The initial inventory marks the Tickets 49–51 full-window research
range exposed and the separate Ticket 112 archive-wide audit range unknown.
Source lineage and exact half-open range are checked when the freeze is made
and again in the existing SQLite transaction before a runner starts. A claimed
intent cannot be resumed by another live evaluator. Failed intents retain
explicit restart recovery; a process that dies while still `CLAIMED` now needs
a separate stopped-worker recovery procedure before retry.

Verification: 67 focused Ticket 114, Ticket 103, and Ticket 20 tests passed;
Ruff and `git diff --check` passed. Tests use synthetic metadata and runners.
No replacement interval or qualification outcome was selected.
