# 162 — Version artifact encoding after measured benefit

Type: performance
Status: resolved
Label: ready-for-agent
Blocked by: 160

## What to build

If compression/hash cost remains material, version changed bytes and preserve old reads and all trust-boundary integrity checks.

## Acceptance criteria

- [x] If compression/hash cost remains material, version changed bytes and preserve old reads and all trust-boundary integrity checks.
- [x] The current artifact byte/hash cost is measured after shared-bar work before changing encoding.
- [x] Old and new artifacts remain readable and corrupt payloads still fail at every required trust boundary.
- [x] Before changing encoding, report post-Ticket-160 byte sizes and separate compression, hashing, storage, and read/verification costs for the current format and a bounded alternative.
- [x] Add focused behavior or route tests for the changed seam and record exact results; do not infer economic qualification from fixture tests.

## Measurement gate

Ticket 136 measured compression time and one-trial artifact bytes, but did not
isolate hashing cost or measure the format after shared-bar storage. After
Ticket 160, write
`analysis-reports/ticket-162-artifact-encoding-evaluation.md` comparing the
current encoding with a bounded alternative on the same shared-bar artifacts.
Separate encode/compress/hash/decode/verification time and bytes, and verify
old/new reads plus corruption rejection at each required trust boundary. Change
the versioned encoding only if the post-sharing measurement shows a material
remaining cost or storage reduction.

## Boundaries

Findings: P9. Read both validation reports and the repository context/ADRs before implementation. Work only this ticket in its own feature worktree from current main after blockers resolve. Production Search capacity remains fail-closed; diagnostic Ticket 136 is separate.

## Completion

The main agent reviews the diff and focused verification, records limitations and an evidence-backed Answer, then integrates according to repository policy. Use only the repository-approved author/committer identity.

## Answer

Ticket 162 measures current shared-market v2/gzip 9 against versioned
shared-market v3/gzip 1 after Ticket 160. The checksum-verified BTCEUR workload
used the same 1,440-bar range and 16 canonical engine replays for both formats.
Across three encoding passes of 176 payloads, median compression fell from
1.144042 s to 0.465097 s (59.35% lower). Across three independent temporary
SQLite stores per format, median job-save time fell from 4.753572 s to 3.656043
s (23.09% lower). Hashing and decode times were effectively unchanged.

The v3 tradeoff is larger storage: retained payload bytes increased from
961,065 to 1,179,757 (+22.76%); median SQLite file size increased from
1,667,072 B to 1,875,968 B (+12.53%). That file remained 12.93% smaller than
Ticket 160's inline baseline. Read/verification results were mixed and are not
claimed as an improvement. The full method, read timings, workload identities,
source hashes, and limitations are recorded in
`analysis-reports/ticket-162-artifact-encoding-evaluation.md`.

New shared artifacts use the v3 schema and `shared-market-bars/v2` storage
marker. Existing shared v2/gzip 9 artifacts and inline v1 artifacts remain
readable. Focused tests confirm v3 marker use, exact expansion, old-format
readability, and corruption rejection through both performance-artifact and
exact-range readers. Verification: the focused shared-market test module passed
(4 tests); Ruff passed on changed Python files. Existing Pydantic, Starlette,
and FastAPI deprecation warnings remain. These fixture-backed measurements do
not establish production Search capacity, economics, profitability, strict
replay readiness, or trading authority; fresh Search remains fail-closed.

