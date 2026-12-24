# 180 — Record replay inputs for Paper and Testnet

**Type:** runtime / capture

**Blocked by:** 179

**Status:** claimed

**Local milestone:** resolved for the Ticket 182 dependency. Azure pilot acceptance remains mandatory.

## Objective and acceptance

Use the existing public connector and authoritative runtime journals. Add bounded capture around both runtimes. The December 17 campaign retained orders and outcomes but disabled trade streams. A market recorder must cover the entire window, including periods with no orders.

- [ ] Capture each selected symbol from warmup through terminal reconciliation. Retain individual public trades and reconciled aggregate trades with source IDs, maker side, ranges and REST cursor proof. Preserve best bid/offer, depth snapshots and ordered diffs with bridge checks, candle updates, corrections and closed candles. Retain raw inputs as well as normalized values, including clock samples and applicable rule changes. Validate Testnet endpoint support and report any unavailable required source as incomplete.
- [ ] Retain trigger order, timers, safety gates and decisions, policy changes, adaptation state, grid plan epochs, order intents, send/ack/cancel times, accepted terms, partial fills, fees by asset, paired rung sell links, terminal disposal, allocation postings, balances and reconciliation outcomes. Preserve redacted private execution facts and order correlations without credentials, signatures or reusable authorization material.
- [ ] Bind reconnects, duplicates, resets, missing sequences, backlog and dropped frames to the affected grid, source and interval. Detect divergent overlaps and maintain proven continuity across backfill. Never count an unproven interval as complete. Keep evidence capture separate from dispatch authority and bound queues, memory, disk and request weights across symbols.
- [ ] Test fan-out with interleaved symbols, changing rules, a partial fill, cancellation, a quiet feed, restart and a deliberate gap. Verify event values against source fixtures, prove no cross-symbol leakage, and measure capture lag under bursts. Verify recording failure is visible and follows the declared safe-stop policy.

## Implementation record

The [offline writer benchmark](../../../analysis-reports/ticket180-capture-burst.md)
verified exact recovery with one, two and five concurrent gzip writers on
the 06a1831e recorder. Five writers processed 2,560 replicated observations
at 9,252 records/s. The p99 completion time was 95.306 ms for this burst.
This measures local compression and sealing only.

### Integration checkpoint on the fe7dc481 baseline

Integrated the existing capture worktree's source changes with the newer
Paper FIFO and Testnet safeguards. The original worktree and recordings
remain untouched. Hourly v2 adds linked, checksum-verified gzip parts,
codec version and an incomplete manifest after each sealed part. Private
recorder faults latch STOP while settlement can continue. Public verification
reconstructs normalized observations from source frames and checks trade
and depth continuity.

The four Ticket 180 test modules plus selected Ticket 108 launch and Ticket
164 private-stream tests passed 24 cases with
`-k "ticket180 or campaign_private_stream or paper_cli or paper_launch_without"`.
Offline verification of the preserved production and corrected Testnet
captures reported incomplete coverage for both, including missing closed
candles. No exchange orders were sent. The 64 MiB capture budget remains
a short diagnostic limit. Independent public workers still need alignment
with actual decision inputs. Sustained recording, full continuity and Azure
measurements remain open.

### Azure pilot capture requirements

- [ ] Record all replay inputs above losslessly in immutable segments organized by UTC hour, origin, run and symbol. Use gzip as the initial codec and record its version. Preserve exact source bytes, decimal strings, durable order, timing, provenance and explicit gaps. Rotate at a safe journal boundary and record actual time and sequence bounds. Use linked parts if the byte budget requires a split within an hour.
- [ ] Keep warmup, opening snapshots, epoch and timer state, and depth snapshot bridges available for each replayable interval. Preserve distinct REST and WebSocket observations where reconciliation requires both. Store duplicate payload bytes once only when validated references reconstruct the exact bytes and preserve every observation's timing, provenance and order.
- [ ] Measure the Azure pilot separately for Paper and Testnet, per symbol and hour. Record raw and compressed bytes, event counts, completeness and downtime, peak hourly size, and local staging and backlog disk peaks. Distinguish shared journals, snapshots and backups from symbol data. Report projections for 30-day Hot retention under Ticket 182 using observed coverage.

### Public-feed recording checkpoint

Run `python -m gridlab.runtime.paired_capture PATH --origin
production_public --symbol BTCUSDT --seconds 45` or select `testnet`.
Use an unused output path. Run the same command with just the path for
offline verification. This public-only recorder attaches no credentials and
starts no campaign. It bounds byte count and request cadence, records
monotonic ordering using Ticket 179 payload wrappers, and leaves incomplete
captures readable after a failure. Verification checks generation, symbol,
source hashes, terminal boundary, and exact REST/WebSocket aggregate overlap.
Use `--manifest PATH` to bind a capture to a Ticket 179 experiment, run and
grid, and pass the same manifest to offline verification.

The initial capture surfaced a parser defect. Testnet REST records carried
the production endpoint in provenance even though the transport queried
Testnet. The poller now binds the environment to REST parsing, and both
record construction and verification reject cross-origin provenance.

- Production public BTCUSDT retained 5,926 WebSocket records and 227
  reconciled aggregates with 219 exact overlaps. No closed candle was
  retained during that window, and the feed reported quiet periods.
- The corrected Testnet BTCUSDT retry retained 29 WebSocket records and
  verified aggregate IDs 1523228 and 1523229 against both sources with
  Testnet REST provenance. Quiet trades and a stale depth-derived BBO
  ended the generation before a closed candle was retained.
- Raw files remain local in the Ticket 180 worktree at
  `.scratch/ticket180-production_public.jsonl` and
  `.scratch/ticket180-testnet-provenance.jsonl`. The first Testnet file
  predates the provenance fix and is unsuitable for replay. Both corrected
  verification reports mark their public windows incomplete.

Still required for acceptance: integrate capture with both authoritative
runtime paths from warmup through terminal reconciliation, capture clock/rule changes and the full
runtime event and private outcome families, and qualify concurrent
multi-symbol budgets, continuity, burst handling and safe stop.

Append the tested revision, commands, observed results, limitations and evidence links before resolution. See the [implementation order](../map.md#concurrent-azure-engineering-paper-and-testnet-collection).

### Campaign integration checkpoint

The Paper launcher and Testnet campaign `run` command now accept
`--capture-directory`. Use a new directory outside the campaign directory.
Public workers start before Paper's warmup fetch or Testnet's campaign I/O
construction. Testnet keeps its existing strategy feed and uses separate
public capture connections for raw and aggregate trades. Each symbol has
its own bounded file and coverage report. Testnet exports typed settlement
facts after campaign closeout. Paper exports its durable ingress and
transition journal after recording recovery evidence. Both exports verify
that the payload matches its original stored JSON.

The read-only two-symbol probe used BTCUSDT and ETHUSDT on both public
origins. It verified four Testnet BTCUSDT and 194 production ETHUSDT
aggregate overlaps. Testnet ETHUSDT and production BTCUSDT exposed missing
or stale coverage. None of the four windows qualified as complete. The raw
files and per-symbol reports are local under
`.scratch/ticket180-multi-testnet-195140` and
`.scratch/ticket180-multi-production_public-195140`.

The archive export verified one actual Testnet settlement and 18 recorded
Paper ingress rows. Local evidence is in
`.scratch/ticket180-settlement-195140.jsonl` and
`.scratch/ticket180-paper-ingress-195140.jsonl`. No new orders were used.

Acceptance still needs live campaign verification from warmup through
terminal reconciliation, a complete window for each selected symbol,
manifest binding and initial state, full private control and balance
coverage, coordinated request budgets and durable stop behavior when a
recorder fails. Worker failure currently produces an incomplete coverage
report. It does not request a trading stop in commit `a9351f96`.

### Private events and recorder failure controls

The Testnet capture now writes typed account snapshots, stream order updates,
execution reports, balance deltas, and private stream gap and overlap markers.
It retains exact economic strings, timestamps, account and order identities,
and source hashes without archiving signed request bodies. The private
journal is bounded and flushed during capture, then synchronized at close.
The existing closeout export separately verifies durable settlement outcomes.

An unexpectedly ended public worker or a failed private write sets a shared
failure latch. The Testnet preflight, route activation and placement guard
persist an account STOP and refuse dispatch. The active watchdog and private
poller also persist account STOP through the existing admission store.
Paper signals its stop event and uses the launcher’s existing frozen
recovery path. This preserves existing Testnet cancellation and reconciliation
authority. An injected closed-file failure produced a STOP visible from a
separate SQLite connection. The archived real Testnet execution matched
its original typed settlement payload through the new private recorder.
Interleaved BTC and ETH private stream fixtures verified symbol isolation
and exact balance delta evidence.

Full paired acceptance remains blocked by the single-symbol Paper launcher.
Ticket 181 must provide multi-symbol Paper before an end-to-end paired
campaign can qualify this recorder. Recorded tests and the prior public
probe do not establish live warmup-to-reconciliation coverage. Full REST
overlap bodies, cross-source continuity across restart, and integrated
failure-to-terminal reconciliation still need evidence. No new orders
were submitted for this checkpoint.

### Lossless hourly compression checkpoint

Campaign capture writes public records per symbol, private observations,
and exported Paper ingress and Testnet settlements in UTC-hour gzip parts.
The standalone recorder enables the same format with `--hourly` and verifies
either format from its output path. Each segment manifest records byte counts,
record positions, UTC boundaries and compressed and decompressed SHA-256
checksums. Parts split only between records. Capture retains the current
campaign byte budgets. Azure publishing and expiry remain under Ticket 182.

Seven focused tests passed. A forced hour and size rollover preserved exact
JSONL bytes, including CRLF, decimal strings, escape sequences and gap records.
Tests detected corrupted compressed data and a failed writer retained its
verified prefix with incomplete status. Saved production and Testnet public
captures and archived Paper ingress and Testnet settlement exports recovered
byte for byte. The public verifier returned identical coverage reports for
the raw and compressed versions. The production sample was 14,709,840 bytes
raw and 1,359,034 bytes compressed across two parts.

The original SQLite files were unavailable at their previous paths. A
temporary SQLite fixture populated from retained payloads reproduced all
18 Paper ingress and one Testnet settlement export rows byte for byte.
This proves lossless recovery of captured inputs. Full paired campaign
coverage and Azure storage measurements remain outstanding.

### Hourly verification checkpoint on 36d6cc08

The public campaign cap defaults to 64 MiB total. An explicit budget up
to 64 GiB can be divided across symbols for hourly recording. The private
and short-stream caps remain unchanged. Hourly validation uses temporary
SQLite indexes capped at 8 GiB with an 8 MiB cache. Reports retain the
exact match count and at most 10,000 example IDs with a truncation flag.
The cap is a technical maximum, not a measured operating budget.

The paired, hourly and campaign capture modules passed 21 tests. After
the additional nonfinite JSON check the paired module passed 13 tests.
Ruff and diff checks passed. Offline validation of the local
`.scratch/t181-catchup-five` sample matched 108 BNB, 736 BTC, 364 ETH,
76 SOL and 33 XRP aggregate IDs. BTC and ETH have incomplete manifests.
Quiet incidents exclude complete coverage on each remaining symbol.
No authenticated Testnet order was submitted.

### Answer — Original worktree audit and Testnet strategy inputs

Compared the working files under `.tools/worktrees/ticket-180-paired-capture`
at 6eb331c2, including six tracked modifications and the two untracked
hourly Python files, with main at de834891. All original capture functions,
methods and tests are represented. The v2 writer extends the original v1
format. The three commits after 5f22d4a5 do not have identical patch IDs
on main. The integration incorporated their behavior with later safeguards.
The original checkout still holds five JSONL files (including 18 Paper
ingress rows and one settlement) and two multi-symbol capture directories.
They remain historical, incomplete evidence.

When Testnet campaign capture is enabled, the hourly strategy-inputs
journal records poll order before quote admission, REST windows before
overlap decisions, clock observations and exact public rule responses.
Startup and refresh use existing receipts. Only successful public GET
responses on the two allowlisted routes are eligible. The aggregate
public byte cap splits equally between this journal and parallel public
recorders. A write failure latches the existing campaign failure signal.

The campaign capture, venue, application and recorder isolation modules
passed 73 cases before adding the safety receipt hooks. Afterward the
capture module passed 14 cases and three targeted clock, rule and startup
tests passed. These sets overlap. Tests used offline inputs. They preserve
the delivery order of a newer quote followed by a delayed older quote
while the newer one remains selected. Cross-grid data, a signed route,
duplicate JSON keys, mismatched bodies and byte exhaustion fail closed.
Pytest emitted collection warnings for imported Testnet classes.
Paired warmup through reconciliation, sustained capacity and Azure
measurements remain unverified.

### Answer — opening records and source verification (partial)

Paper records its actual warmup, clock samples and opening inputs before
worker dispatch. Testnet writes a separate strategy-coverage.json after
sealing the consumed stream. Both the parallel public source and consumed
strategy stream must be checked. Missing observations remain incomplete.
Public capture retains full aggregate REST pages and binds observations
to the cursor, source row and generation. An older recording without these
pages cannot establish this proof. Verification indexes use temporary disk.

The Ticket 180 modules plus Ticket 181 manifest and stream and Ticket 108
Binance public tests passed 213 cases. Ruff passed on the changed Python
files. Separate 12-second WSL BTCUSDT probes matched 560 production and
six Testnet WebSocket aggregates against REST, recording 12 and 32 pages
respectively. Both missed KLINE and Testnet also reported quiet aggregate
intervals. These were unauthenticated checks with no orders. Neither proves
continuous coverage, terminal reconciliation or pilot capacity.

### Answer — per-grid STOP, opening evidence and terminal journals (partial)

The Paper producer now stops every grant on recording error before queued
events drain. Startup and seal failures signal all workers. After account
STOP and successful reconciliation, Paper exports each ordered ingress
journal and pins the run, generation, stopped grant, balances and SQLite
table digests. Testnet records the preview inputs before confirmation and
verifies the settlement export against its shared journal. A journal
watermark does not certify market coverage. Neither path grants authority.

All Ticket 180 modules plus Ticket 181 manifest and workers, Testnet
campaign venue and application, and Ticket 169 campaign runner passed
141 tests with eight warnings. Ruff passed for the changed Python files.
The recorded two-grid Testnet case recovered exactly one execution after
partial fill, duplicate overlap, cancellation and STOP. No signed request
was made. The five stored Paper journals yielded 2,890 matching exported
rows and all five stopped-grant checks passed.

On Windows 11 / Python 3.12.10, running the capture_burst_probe module
with --symbols 5 --records-per-symbol 256 verified 1,280 synthetic records
in 0.3603 seconds including drain and seal. Buffered-write latency in ms
was 78.06 median, 124.62 p95 and 139.02 maximum. The 2,673,383 raw bytes
produced 254,359 gzip bytes and 257,444 bytes with manifests. These local
measurements cannot qualify the Azure budget. Full paired runtime continuity
and pilot measurements remain open. Terminal export and watermark limits
are diagnostic bounds, not a sustained collection envelope.

### Answer — local handoff on fcc58c25

The owner approved separate local and pilot milestones for 180 and 182.
The local interface is available for bundle engineering. The rebuilt Linux
archive recovered five journals twice at 500 USDT. In the WSL public probe
BTC and ETH operated at quote ages 479 and 601 ms. BTC scoped STOP left
ETH operating. Account STOP sealed both. Offline verification matched
10 and 30 ingress records and both terminal watermarks. BTC had 15,561
public observations with no findings. ETH had 6,699 and a quiet aggregate
interval. Keep this exclusion. The Testnet opening and settlement checks
used fixtures. Paired live coverage, authenticated qualification, Azure
measurements, cost and retention checks remain mandatory before final
acceptance. This milestone grants no order or provisioning authority.

### Answer — earlier Azure public-capture budget correction (about 75-second run)

This checkpoint concerns an earlier Azure BTCUSDT Paper run. It stopped after
about 75 seconds because the Paper
worker called the hourly writer without its larger stream budget, so it fell
back to the 64 MiB short-capture default. The worker now passes the existing
64 GiB hourly ceiling; `HourlyCapture` still seals independent 64 MiB parts at
record boundaries and preserves its incomplete manifest on interruption. A
focused worker regression proves this argument reaches the recorder. The
Ticket 180 capture regression module and the new worker test passed (15 cases);
Ruff and `git diff --check` passed. This is a local correction only. Azure
retest and the remaining coverage, continuity, storage, and retention evidence
are still required for pilot acceptance. This earlier public-capture issue
does not identify the later `pilot-btc-04` run's premature termination reason;
its terminal export failed separately during closeout, as recorded below.

### Answer — stale depth admission and dispatch recovery

Paper no longer terminates the campaign when a depth-derived BBO ages past the
three-second freshness gate before durable admission. It drops that normalized
decision input, preserves the raw source frame through the campaign recorder,
and records a market-freshness pause. The dispatch guard checks both the latest
reconciled aggregate trade and depth event/receive times. Dispatch resumes only
after both are current; the per-grid coverage report retains pause and recovery
details. The three-second gate remains unchanged.

`pytest gridlab/tests/test_ticket108_binance_runner.py
gridlab/tests/test_ticket180_campaign_capture.py
gridlab/tests/test_ticket180_paper_opening_capture.py -q` passed, including a
regression proving a delayed BBO is excluded, cannot authorize dispatch, and
recovers when fresh trade and depth inputs arrive. Ruff on the changed Python
files and `git diff --check` passed. Azure retest remains required; no pilot
acceptance or full-coverage claim is made here.

### Answer — bounded terminal journal export correction

The December 24 BTCUSDT Paper run ended before its requested hour. During
closeout, terminal journal export also failed because it reused the 64 MiB
short-capture limit. The export now has an 8 GiB per-campaign ceiling; normal
diagnostic exports retain 64 MiB. The ceiling stays below one third of the
pilot VM's 30 GB OS disk and remains finite. Hourly capture keeps its existing
64 MiB record-boundary segments. A focused regression verifies both successful
terminal export above the short-capture default and an over-budget export's
incomplete manifest. The failure itself is surfaced to the caller.

`pytest gridlab/tests/test_ticket180_campaign_capture.py
gridlab/tests/test_ticket108_binance_runner.py -q` passed 42 tests. Ruff and
`git diff --check` passed. This fixes terminal evidence export only; the
earlier runtime termination reason remains unconfirmed and requires a new
Azure run with captured outcome evidence. Ticket 180's Azure continuity,
coverage and capacity acceptance remains open.
