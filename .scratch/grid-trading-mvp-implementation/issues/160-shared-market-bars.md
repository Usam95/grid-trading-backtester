# 160 — Share immutable market bars across artifacts

Type: performance
Status: resolved
Label: ready-for-agent
Blocked by: None

## What to build

If repeated multi-trial measurements show duplicated verified bars materially increase artifact storage, versioned artifacts store OHLCV once and per-trial equity/anchors separately while old readers remain valid.

## Acceptance criteria

- [x] If artifact size warrants it, versioned artifacts store verified OHLCV once and per-trial equity/anchors separately while old readers remain valid.
- [x] Shared market chunks are keyed by verified immutable content; per-trial equity and anchors retain exact identity.
- [x] Old and new artifact readers expand the same exact bars and normalized evidence; schema/manifest changes are versioned.
- [x] Before changing artifact representation, measure duplicate verified-bar bytes across multiple trials using the same fixed input and compare total retained bytes with a bounded shared-chunk prototype.
- [x] Add focused behavior or route tests for the changed seam and record exact results; do not infer economic qualification from fixture tests.

## Measurement gate

Ticket 136 measured exact-bar bytes and artifact sections for one high-activity
trial, but it did not measure cross-trial duplication or retained storage across
a Search family. Before implementation, write
`analysis-reports/ticket-160-shared-bars-size-evaluation.md` from a bounded set
of trials sharing the same verified immutable range. Report duplicate OHLCV
bytes, per-trial and family storage, encoding/hash cost, and the result of a
shared-chunk prototype. Verify exact bar expansion and normalized evidence
identity before recommending the representation change. If family-level savings
are not material, defer. Ticket 136's tracker status is not a dependency for
this diagnostic step.

## Boundaries

Findings: P1. Read both validation reports and the repository context/ADRs before implementation. Work only this ticket in its own feature worktree from current main after blockers resolve. Production Search capacity remains fail-closed; diagnostic Ticket 136 is separate.

## Completion

The main agent reviews the diff and focused verification, records limitations and an evidence-backed Answer, then integrates according to repository policy. Use only the repository-approved author/committer identity.

## Answer

Ticket 160 adds the versioned `shared-market-bars/v1` storage representation for new trial artifacts. Content keys bind dataset identity, canonical range identity, chunk coordinates, and the OHLCV digest. Shared OHLCV chunks are stored once; equity and event anchors remain per artifact. Exact-range and performance readers validate identities, digests, manifest coverage, and contiguity before expanding data. Existing v1 inline artifacts remain readable.

The bounded measurement in `analysis-reports/ticket-160-shared-bars-size-evaluation.md` used the checksum-verified BTCEUR dataset `093cb74b8567f0530d782c5de791778ec8f2783fb8e2567402355e15eb98721d`, canonical range identity `0dae451062e9076774d740defda83953e602f8713df23198f03431b9eba51eb7`, 1,440 one-minute bars, and 16 canonical engine replays at grid levels 4–19. It found 2,990,130 duplicated logical OHLCV bytes across the 15 repeated copies. The bounded artifact prototype retained 1,494,424 inline payload bytes versus 961,065 shared bytes (35.6899% lower); SQLite files fell from 2,154,496 to 1,667,072 bytes (22.6236% lower). Per-trial expansions were exact for 16/16 artifacts, and result and artifact IDs were unchanged. Encoding plus hashing was slower in the shared path (3.148698s median inline, 4.563058s shared), so the change has no measured speed benefit.

The report explicitly limits total-size conclusions: `_completed_trial()` supplies fixture-derived parameters, configuration identities, and some summary sections that do not describe the 16 replays. The totals are a bounded format prototype, not representative production Search artifact-family totals. The measurements do not establish economic robustness, profitability, capacity, strict replay readiness, or trading authority.

Focused verification: `pytest gridlab-studio/tests/test_ticket160_shared_market_bars.py -q` passed (3 tests); Ruff passed on the changed Python files; the final evaluator completed its exact-bar readback and identity checks; and `git diff --check` passed.
