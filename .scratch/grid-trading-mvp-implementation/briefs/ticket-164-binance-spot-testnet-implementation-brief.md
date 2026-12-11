# Implement Binance Spot Testnet integration
# Controller-led execution with specialist subagents

## 1. Mission and authority

Act as the controller for implementing the existing GridLab grid strategy
on Binance Spot Testnet.

Use the supplied paper-to-testnet-handoff.md as the implementation map.
Verify the relevant findings as you work. Do not restart a broad repository
audit or continue the abandoned live Paper acceptance project.

Carry the work through implementation, focused validation, integration,
and the bounded Testnet milestones below.

Do not stop after producing a plan, defining interfaces, completing one
subagent packet, or implementing the first adapter smoke test.

If an external prerequisite blocks live validation, complete all independent
implementation and local validation first, then report that precise blocker.

The target is functional exchange integration. No production trading,
profitability qualification, or Paper acceptance is authorized or implied.

### Controller and models

My preferred controller is GPT-6 Luna with High reasoning, as selected in
the Codex client.

Explicitly delegate independent implementation work to subagents using
the agent tools actually available.


Do not claim to change the running controller model through prompt text.
Do not invent unavailable model IDs or tool capabilities.

Keep at most three implementation subagents active concurrently.
Do not create a recursive tree of agents.

If subagents are unavailable, execute the same work packets sequentially
and state that limitation once.

The controller owns decisions, integration, validation, and completion.
A subagent saying "implemented" is not sufficient evidence of completion.

## 2. Source baseline and repository handling

Known recommended starting point:

Worktree:
C:\Users\W4TV5V8\PROJECTS\Codex\.codex-home\worktrees\ticket108-main-current\backtester

Branch:
codex/ticket-108-local-paper-main

Revision:
8f63c6aecdf29522578ea772313dffefae9b4edf

Handoff:
C:\Users\W4TV5V8\.copilot\session-state\c4326ed3-c74e-4b68-bfac-3de80f3384ee\files\paper-to-testnet-handoff.md

If that report path is unavailable, use the attached copy.

Read applicable repository instructions. Verify the starting revision,
worktree state, relevant paths, and Python import resolution.

I authorize creating a new Testnet issue ticket aligned wiht existing issues numbering and branch/worktree from the specified
feature revision. This is an explicit task-specific exception to any local
guideline requiring new tickets to branch from main.

Do not edit repository instructions to manufacture that exception.
Do not merge the 38 inherited Paper commits into main as a prerequisite.

Use the repository's ticket-number allocation and naming conventions.
Do not invent an unused ticket number.

Preserve:
- Existing modified and untracked files.
- The untracked Ticket 108 probe.
- All shakedown evidence.
- Copilot findings and instructions in the main worktree.
- Other feature, validation, research, and infrastructure worktrees.

The report found approximately 70 worktrees. Verify the selected baseline;
do not re-audit or clean all of them.

Create one implementation worktree. Additional agent worktrees are justified
only if the execution environment requires isolation. Otherwise use explicit
file ownership in the shared implementation checkout.

Only the controller performs shared Git staging, integration, and commits.
Do not stage unrelated user work.

Before Python validation, verify that imported gridlab code resolves to the
implementation checkout. Reuse an appropriate existing Python environment.

If the starting state has changed, compare the affected migration paths and
choose a preservation-safe continuation. Do not reset the source to make the
historical report appear current.

## 3. Scope and operating defaults

Use:
- Binance Spot Testnet only.
- Testnet market data, account state, order submission, and execution evidence.
- The existing grid strategy.
- The existing Testnet adapter and reusable runtime/accounting components.
- Separate Testnet database/run/account scope.
- Locally configured Testnet credentials.

Do not use:
- Production execution or production credential fallback.
- Production market data as the strategy's executable-price source.
- Margin, futures, leverage, withdrawals, or transfers.
- PaperSimulationEngine to create Testnet executions.
- Fabricated execution facts or synthetic regimes in an actual strategy session.
- A generic plugin-framework rewrite as an implementation prerequisite.

Retain the Paper simulator and useful tests for offline use.

### Initial validation bounds

These are configurable defaults for this task:

Symbol:
- BTCUSDT, subject to current Testnet symbol availability and filters.

Order-lifecycle smoke:
- At most one open bot-owned order at a time.
- At most two new order intents for the smoke.
- Maximum 25 USDT order notional per intent.
- Maximum 50 USDT cumulative submitted notional across the smoke.
- Reserve additional fee headroom within the configured account allocation.
- Derive the smallest practical valid quantity from current venue filters
  with modest headroom; do not hard-code a BTC quantity.

First order:
- A passive limit order using the current Testnet book.
- It may fill. Fill accounting must already work.

Optional second order:
- Only after the first order is fully reconciled.
- A marketable limit order within the same per-order bound.
- Enforce an explicit price bound, defaulting to no more than 0.5% beyond
  the current relevant Testnet best quote.
- Do not repeatedly submit orders to force a fill.

Bounded strategy session:
- 300 seconds of active operation after confirmed START.
- A separate bounded startup/readiness deadline, default 300 seconds.
- At most four open managed orders.
- At most eight new placement intents across the session and its restart.
- Maximum 25 USDT notional per order.
- Maximum 100 USDT of total strategy-managed capital/exposure, with the
  accounting definition recorded explicitly.
- Respect any stricter applicable existing risk policy.

Persist run limits/counters so restart does not reset the order or spending
budget.

Choose a supported strategy configuration within these limits.
If current venue minimums or a valid strategy configuration cannot fit,
report the exact mismatch. Do not automatically raise the limits or change
strategy admission rules to force a result.

No live validation requires a particular profit, fill count, or artificial
throughput target.

## 4. Start from the reusable implementation

The handoff identifies these existing areas. Verify and reuse them:

Under gridlab/src/gridlab/runtime/:
- testnet.py
- testnet_signing.py
- testnet_rules.py
- testnet_transport.py
- contracts.py
- isolated.py
- gateway.py
- reconciliation.py
- online_decisions.py
- binance_public.py
- binance_ingress.py
- binance_runner.py

Other relevant areas:
- accounting/allocation.py
- persistence/allocation_journal.py
- canonical/order_decisions.py
- canonical/safety.py
- Existing strategy/bootstrap/adaptation implementations.
- Ticket 27 Testnet tests.
- Applicable Ticket 21/22/24 runtime, operator, and reconciliation tests.
- Selected Ticket 108 accounting/recovery tests as regression references.

The existing adapter is reported as offline-qualified. Run its relevant
tests on the selected baseline before treating that qualification as current.

Reuse:
- Durable intent/outbox and dispatch ordering.
- Existing signing and transport abstractions.
- Existing canonical decisions where genuinely venue-independent.
- Accounting primitives after verifying partial-settlement semantics.
- Existing operator and persistence interfaces.

Adapt the Paper deferred-reaction pattern where useful.
Do not copy its simulator payloads, baseline assumptions, or full-fill-only
refusals into the Testnet execution path.

## 5. Establish the minimal shared contract

Before parallel implementation, agree on the normalized authenticated-event
contract and file ownership.

Keep this a small implementation decision supported by source inspection.
Do not create a separate architecture project.

Represent:
- An authenticated order-state update.
- An optional individual execution/trade fact, or a separate execution type.
- Account/balance observations where needed.

Do not assume every authenticated order event is a financial execution.

Include the identifiers and facts needed for:
- Environment and account scope.
- Symbol.
- Managed intent and client-order identity.
- Exchange order identity.
- Execution type and order status, independently.
- Individual trade identity when one exists.
- Last execution quantity and actual quote amount/price.
- Observed cumulative execution quantities.
- Commission amount and asset.
- Exchange transaction time and local receipt time.
- Source channel and provenance.

Use Decimal-based financial arithmetic.

Publish the contract where other agents can consume it. One owner edits
shared contracts and decoders.

Maintain compatibility with existing persisted records.
Version changed payloads where required by the actual schema conventions;
do not alter historical canonical identities by accident.

## 6. Required execution and accounting behavior

### R1. Durable intent and ownership

Before external submission, durably establish:
- The managed intent.
- Its stable client-order binding.
- The required reservation or exposure commitment.
- The relevant run/account/environment scope.

Keep network I/O outside SQLite write transactions.

A client-ID prefix is a discovery hint, not sufficient ownership proof.
Bind observed orders to the durable intent registry before accounting for
them as this strategy's orders or cancelling them.

Do not cancel unrelated account orders.

### R2. Real executions enter the runtime directly

Add a typed authenticated execution/order-update ingress path.

It must reach durable processing and accounting without using:
- Paper liquidity claims.
- Simulated fills.
- A fresh public aggregate trade as proof that an authenticated fill occurred.

Validate external facts and their bindings at the appropriate boundary.

A stale strategy input, STOP, an interlock, or a changed strategy epoch may
block a new order. Those conditions must not discard an execution already
performed by the exchange.

### R3. Separate fill deduplication from order-state handling

Deduplicate financial postings using a stable exchange-trade identity
scoped to environment, account/generation, and symbol.

Use the same economic identity across stream and REST delivery.
Do not include local receipt time or transport channel in that identity.

Do not use tradeId=-1 as a universal event key.

Handle non-trade order updates through a separate idempotent transition path.
Do not create financial postings for acknowledgements or status-only updates.

An old status update must not regress newer state. A late, previously unseen
trade must still be accounted for.

Conflicting economic facts under one trade identity must produce a specific
conflict, rather than silently accepting different amounts.

### R4. Cumulative quantities and missing trades

Do not add cumulative executed quantity as a fresh fill on every update.

Use individual authenticated trade facts for execution and fee postings.
Use cumulative order quantities to detect missing or inconsistent evidence.

If observed cumulative execution exceeds the trades already accounted for,
retrieve the missing trade evidence. Do not invent execution prices or fees
from that discrepancy.

Keep observed order state distinct from fully reconciled economic state.

### R5. Partial fills and commissions

Support normal partial execution.

Settle each unique fill, preserve the commitment for the remaining open
quantity, and release residual reservations only when the relevant terminal
state is adequately reconciled.

Inspect the existing reserved-settlement formula. Simply deleting a
partial-fill exception is insufficient.

Preserve the actual commission asset:
- Base asset.
- Quote asset.
- Another asset.
- Zero commission, including a nullable asset where valid.

Do not reinterpret every commission as quote currency.

Account for valid partial fills without invoking Paper's refusal/freeze
behavior. The strategy may wait for complete execution before placing its
follow-on order if that is its defined rule.

A partially filled and then cancelled order must leave its actual inventory
and any remaining strategy obligation represented correctly.

### R6. Events may precede the submission acknowledgement

Support:
- Execution before REST acknowledgement is processed.
- Execution discovered after a submission timeout.
- Duplicate acknowledgement after execution.
- Late stream delivery following REST reconciliation.

Use the pre-submission client-order binding to correlate these observations.
Bind the exchange order ID consistently without duplicating reservations,
orders, fills, or fees.

### R7. Ambiguous submissions

For the initial implementation, do not automatically resubmit an ambiguous
placement.

Resolve OUTCOME_UNKNOWN through bounded authenticated queries and trade
reconciliation.

One "not found" response does not prove that the original request failed.
Keep uncertainty explicit when definitive evidence is unavailable.

Do not submit a replacement intent that can duplicate an unresolved original.

Correctly retaining UNRESOLVED is required failure behavior; it is not a
passed live milestone.

### R8. STOP and cancellation

STOP must:
- Prevent new exposure immediately at the documented runtime boundary.
- Permit authenticated reconciliation and accounting.
- Permit narrowly authorized cancellation of this bot's orders.
- Preserve the interlock for placements and cancel-and-replace operations.

Do not clear the interlock globally just to send a cancellation.
Do not treat every SELL as inherently risk-reducing.

If a target cannot be safely bound to this bot, preserve the unresolved
condition rather than cancelling an unrelated order.

Handle cancellation/fill races.
Process exit or a cancellation acknowledgement alone does not establish that
all executions have been accounted for.

STOP should not automatically liquidate existing holdings unless that is an
explicitly configured strategy action.

### R9. Recovery and reconnect

On restart:
- Restore durable intents, bindings, reservations, and accounted executions.
- Reconcile uncertain and open exchange orders.
- Retrieve missing trades.
- Reconcile account state.
- Require the supported explicit START/continuation path before new exposure.

Do not duplicate submission, fills, fees, or follow-on commands.

On authenticated-stream interruption:
- Mark the observation gap.
- Reconnect using the supported method.
- Perform REST reconciliation with overlap.
- Deduplicate overlap and close the gap before normal new exposure resumes.

Do not silently drop private execution events on queue overflow.

### R10. Account scope and discontinuities

Reconcile against the initial account snapshot plus observed activity.

Distinguish:
- Total account holdings.
- This strategy's allocation.
- Existing unrelated holdings/orders.
- Confirmed trades and commissions.
- External changes or unexplained differences.

Do not overwrite accounting to make it equal an asynchronous account snapshot.

Do not invent an exchange reset-generation field or treat ordinary balance
changes as reset proof.

For an unexplained discontinuity, preserve history, prevent new exposure,
and report the reconciliation problem. Never recreate old orders automatically.

A sophisticated automatic reset detector is not required for the first
bounded milestone.

### R11. Current API behavior and bounded I/O

Verify the current official Binance Spot Testnet documentation for the
methods implemented.

Reuse existing signing/transport where suitable.

Provide the required authenticated reads, including order status, open
orders, own trades, and account state. Obtain current venue rules and time
through their appropriate public endpoints.

Use the correct authentication classification; do not unnecessarily sign
public requests.

Choose user-data subscription authentication compatible with the configured
key type. Check userDataStream.subscribe.signature where applicable;
do not assume plain userDataStream.subscribe works with every key type.

Implement finite network deadlines, bounded retries for safe reads, and
appropriate rate-limit backoff. Do not automatically retry placement.

Do not hard-code a universal rate limit from an example error message.

### R12. Trust boundaries and routine work

Validate incoming external facts once at their boundary.
Reuse unchanged derived values only under explicit ownership/version rules.

Re-evaluate dynamic authorization for new decisions:
operator state, current risk, current evidence, and available exposure.

Avoid importing Paper baseline/simulator-history reconstruction into Testnet.

Do not repeatedly rebuild full history during routine processing when a
bounded current-state update suffices.

Measure a concrete problem before optimizing it.
There is no 50-observations/second qualification requirement.

## 7. Subagent responsibilities and file ownership

Use three implementation roles, combining or sequencing them if required
by available slots.

### Agent A — Venue transport and exchange evidence

Own:
- testnet.py parser/adapter changes.
- testnet_signing.py, testnet_transport.py, testnet_rules.py as needed.
- New authenticated read, stream, and reconciliation-transport modules.
- Their focused tests.

Deliver:
- Correct normalized order/trade/account observations.
- Authenticated reads.
- Compatible user-data subscription.
- Bounded I/O and reconnect support.
- Recorded transport fixtures for ambiguous outcomes, overlaps, and races.

Do not edit isolated.py, shared contracts, or allocation accounting.

### Agent B — Runtime, accounting, and strategy integration

Single owner for:
- contracts.py.
- isolated.py.
- accounting/allocation.py.
- persistence/allocation_journal.py.
- Shared canonical/order/risk changes.
- Their focused tests.

Deliver:
- Authenticated ingress and atomic processing.
- Partial-fill/commission/reservation accounting.
- Explicit Testnet-compatible canonical intents and risk context.
- STOP cancellation allowance without permitting new exposure.
- Recovery/reconciliation integration.
- Durable fill-to-follow-on behavior.
- Public-path recorded end-to-end coverage.

Preserve existing Paper behavior where it remains supported.
Do not masquerade Testnet as ENGINEERING_PAPER to bypass a mode check.

### Agent C — Application, configuration, and market-data bootstrap

Own:
- New Testnet configuration and launcher modules.
- Testnet endpoint configuration in public-data components, as agreed.
- Required bootstrap/rolling-input integration.
- Operational reporting and user instructions.
- Their focused tests.

Deliver:
- One runnable Testnet entry point.
- Local credential-provider integration with redaction.
- Environment and database isolation.
- Testnet Kline bootstrap and continuous rolling strategy evidence.
- Configurable bounds and supported START/STOP/restart commands.
- Evidence reports for smoke and strategy modes.

Coordinate market-data changes with Agent B.
Do not independently change shared canonical or runtime contracts.

### Controller responsibilities

- Establish the minimal shared contract and ownership before concurrent edits.
- Give each agent exact files, outcomes, dependencies, and required evidence.
- Resolve ordinary implementation choices.
- Review returned diffs and tests.
- Integrate code and own Git operations.
- Maintain one compact task/evidence record.
- Run the live validations itself after source is stable.
- Assign an independent review of the final integrated changes.

A worker needing another owner's file must propose the change or obtain an
explicit ownership transfer. Do not let agents edit shared files concurrently.

If the environment gives agents isolated worktrees, integrate reviewed
commits deliberately. If it shares files, enforce the ownership above.

## 8. Milestones and definitions of done

### M0 — Working baseline and contract

Done when:
- The implementation branch/worktree is established and identified.
- Existing user work is preserved.
- Imports resolve to that checkout.
- Relevant existing adapter tests have been run.
- Event contracts, ownership, and dependency order are established.

Proceed directly into implementation.

### M1 — Complete deterministic application lifecycle

Exercise the actual runtime/application interfaces with recorded transport:

durable intent
→ submission/acknowledgement
→ partial execution
→ duplicate delivery
→ another execution or cancellation
→ reconciliation
→ restart.

The focused suite must also cover:
- Execution before acknowledgement.
- Ambiguous submission without duplicate placement.
- A late trade after a newer order snapshot.
- Commission asset handling.
- STOP with a cancellation/fill race.
- Stream/REST overlap.
- Environment mismatch.

Done when:
- Economic effects are correct and applied once.
- Reservations track outstanding exposure correctly.
- STOP blocks placement while reconciliation/cancellation remain available.
- Restart does not duplicate actions or accounting.
- The path uses the public runtime/application interface.

Private fault injection is acceptable to exercise crash boundaries.
Directly constructing the expected database state is not a substitute for
the application lifecycle test.

### M2 — Actual bounded Testnet order lifecycle

After M1, use locally configured Testnet keys.

Through the application:
1. Read current account state and venue rules.
2. Establish the bounded bot allocation.
3. Persist an intent and its binding.
4. Submit the first actual limit order.
5. Observe/query its exchange identity and status.
6. Account for any executions.
7. Cancel its remaining open quantity as needed.
8. Reconcile order, trades, reservations, and affected account assets.

The optional second order follows the limits above and is permitted only
after the first is reconciled.

Done when:
- Actual client/exchange order identities are recorded.
- The order outcomes are reconciled.
- No smoke-owned open order remains.
- No unresolved submission/cancellation remains.
- Local accounting agrees with the reconciled evidence.
- A reproducible evidence report identifies the source revision and settings.

A validation-only order endpoint is not sufficient.
A passive order with zero fills can pass its submit/query/cancel lifecycle.
Do not claim observed fill validation unless a fill actually occurred.

UNRESOLVED, remaining open orders, or unexplained accounting differences
mean FAILED or BLOCKED, never PASS.

### M3 — Existing grid strategy operating on Testnet

Complete this milestone after M2. Do not leave it as an unassigned follow-up.

Use:
- Actual Testnet bootstrap and rolling market inputs.
- The existing strategy's real admission rules.
- Testnet-compatible canonical intents.
- Current account/venue/risk evidence.
- The same execution/accounting/reconciliation path proved in M1/M2.

Run the bounded strategy session.

Demonstrate:
- Confirmed public START.
- At least one genuine canonical strategy order accepted on Testnet.
- Correct recording of any executions and commissions.
- The defined partial/full-fill follow-on behavior in local tests.
- One controlled restart/reconciliation through the supported public path.
- Explicit continuation before new exposure.
- STOP and reconciliation of all orders owned by this strategy instance.

Done when:
- The session operates within its persisted bounds.
- No duplicate execution or order is introduced by restart.
- STOP leaves no open bot-owned order or unresolved outcome.
- The resulting holdings, fees, reservations, and order states are explained.

A zero-fill strategy session may demonstrate strategy order integration,
but does not demonstrate live fill behavior.

If market conditions do not satisfy the strategy's admission rules, report
"strategy operation not demonstrated." Do not fabricate a regime or submit
a diagnostic order and label it a strategy decision.

## 9. Testing and live-run discipline

Run narrow tests for changed behavior and affected shared contracts.

Use existing Ticket 27 tests plus the necessary new execution/accounting
tests. Select relevant runtime/operator/reconciliation and Paper regression
tests when shared code changes.

Do not run all repository tests after every change.
Do not repeat full expensive gates for each subagent or small commit.
Do not perform parameter sweeps, Monte Carlo campaigns, or throughput probes
for this migration without a demonstrated need.

Before the first actual order:
- M1 must pass.
- Source must be stable and its revision/state recorded.
- The controller must review the execution, accounting, and STOP path.

Plan for:
- One actual order-lifecycle validation sequence.
- One bounded strategy validation sequence.

A further live sequence requires a concrete fix or a distinct unanswered
diagnostic question. Do not repeat unchanged runs hoping for a pass.

Within an active sequence, normal bounded queries, reconnects, and
reconciliation are part of the lifecycle, not new validation attempts.

Do not abandon a possibly open order merely because the planned run time
expired. Disable new exposure, perform bounded cancellation/reconciliation,
and explicitly report any remaining unresolved obligation.

Run the repository's required final validation at an appropriate checkpoint.
Respect required hooks; do not bypass them.

Investigate failures enough to distinguish introduced failures from existing
ones. Historical reports of failures are not sufficient proof that a current
failure is unrelated.

Rerun the affected tests or failed stage after a fix. Broaden validation only
for a specific remaining risk or required repository gate.

## 10. Credentials, external blockers, and autonomy

Credentials stay local and outside source control.

Never print secrets or request that I paste them into chat.
Use a credential provider/configuration mechanism with redacted diagnostics.

When credentials and necessary permissions are available, this prompt
authorizes the bounded Spot Testnet validations described above.

Production trading is not authorized.

If keys, connectivity, or a managed permission block external validation:
- Complete all independent local work.
- Run the deterministic integration tests.
- Commit coherent implementation changes.
- Provide the exact local setup step and next command.
- Mark affected live milestones BLOCKED or NOT RUN.
- Do not claim Testnet readiness or acceptance.

Do not ask me to choose routine schema names, module names, or implementation
details. Make a defensible decision and record its rationale.

Ask only when genuinely missing information changes the product scope,
requires exceeding the stated bounds, or cannot be resolved from the
repository and this prompt.

## 11. Commits, reports, and continuity

Make coherent commits on the Testnet feature branch under repository policy.
Do not leave a large uncommitted implementation at the end merely because
live credentials are unavailable.

Do not merge into main as part of this instruction.
Do not claim that inherited Paper work has passed acceptance.

Keep one concise progress/evidence record containing:
- Current revision and worktree.
- Milestone status.
- Ownership and active tasks.
- Tests actually run.
- Key decisions.
- Exact external blockers.
- Next executable action.

Reuse the repository's ticket/report conventions where suitable.
Avoid generating a new standalone report for every small change.

Maintain this state across context compaction.
Do not restart the analysis or ask me to reauthorize completed decisions.

Provide concise progress updates when a milestone changes, a significant
finding changes the plan, or an external blocker is established.

## 12. Final deliverables

Provide:

1. Implementation worktree, branch, revision, commits, and remaining status.
2. Runnable Testnet entry point and exact setup/start/stop/restart commands.
3. Configuration names and validation bounds, without secret values.
4. Summary of reused, adapted, and newly implemented components.
5. Files changed and important interface/schema changes.
6. Focused test results and required final-gate results.
7. M0/M1/M2/M3 status: PASS, FAILED, BLOCKED, or NOT RUN.
8. Actual live client/exchange order identities and reconciled outcomes,
   where live validation ran.
9. Any remaining open orders, uncertain outcomes, or accounting differences.
10. Known limitations and the precise next action for any blocked milestone.

Do not summarize successful offline tests as a live pass.
Do not summarize a smoke-test pass as completed strategy integration.
Do not report an unresolved exchange outcome as acceptance.

Begin by verifying the selected baseline and handoff, establish the small
shared contract, delegate the independent packets, and implement.

## 13. Create and maintain the implementation ticket

Create a new implementation ticket for this Testnet migration before making
application changes.

I authorize creating and updating this task's ticket through the repository's
established issue workflow. Use the actual project tracker, whether it uses
local Markdown issue files or a connected issue tracker.

Follow the repository's ticket-number reservation, naming, and template rules.
Do not invent a ticket number or create a duplicate if this exact task has
already been registered during this session.

Suggested title, adjusted to the repository's naming convention:

Ticket <allocated number> — Binance Spot Testnet strategy execution,
accounting, and recovery

Do not reopen the live Paper acceptance project.
Reference Ticket 27 and Ticket 108 as dependencies/background where useful.
Do not mark Ticket 108 accepted because Testnet work succeeds.

### Ticket contents

The ticket must preserve the complete implementation instructions supplied
in this prompt, including this addition.

Include a concise overview first, followed by the full execution prompt in
an "Implementation instructions" section or appendix.

If the tracker has a body-size limitation, put the full instructions in one
versioned implementation brief and link it prominently from the ticket.
The brief becomes part of the ticket's requirements. Do not silently replace
the full instructions with a loose summary.

The ticket must explicitly include:

- The intended user-visible outcome.
- The supplied handoff report and its location.
- The selected starting revision:
  8f63c6aecdf29522578ea772313dffefae9b4edf
- The authorized exception allowing the new branch to start from that feature
  revision instead of main.
- Testnet-only scope and environment isolation.
- The configured virtual-fund, order-count, and duration bounds.
- Requirements R1–R12.
- Milestones M0–M3 and their definitions of done.
- Agent responsibilities, shared-file ownership, and dependencies.
- Testing and live-run limits.
- Explicit exclusions and deferred Paper work.
- Links to the execution report and relevant evidence artifacts.

Use the existing requirement and milestone identifiers consistently.
Do not create a second conflicting numbering scheme.

### Ticket updates

The controller is the sole owner of ticket updates.

Update the ticket at meaningful milestones and when an important blocker,
scope decision, or implementation change occurs.

Maintain separate statements for:

1. Implementation status.
2. Validation status.
3. Live Testnet evidence.

Code being implemented does not mean a live milestone passed.

Do not check off an acceptance item merely because a function exists or a
subagent reports completion. Link it to the relevant test or observed result.

Keep the ticket open while required milestones remain failed, blocked, or
not run. Follow the repository's normal closure/Answer policy only when the
applicable completion criteria are actually met.

## 14. Maintain one consolidated execution report

Create one Markdown report for this implementation:

analysis-reports/testnet/ticket-<actual-ticket-number>-execution-report.md

Replace the placeholder with the allocated ticket number immediately.

If the repository mandates another reporting location, use that convention
and record the actual path in the ticket.

This report replaces the generic progress/evidence record requested earlier.
Do not maintain competing summaries or create a new report after every
small change.

The report must be self-contained enough for an independent reviewer who
has the original handoff and this task prompt, but has not seen the agent
conversation.

The controller owns the report. Subagents return concise evidence summaries
to the controller instead of editing the report concurrently.

Update it:
- After establishing the baseline and work ownership.
- At significant implementation/validation milestones.
- When a material assumption or blocker changes.
- Before returning the final response.

Keep it factual and concise. Reference logs and artifacts instead of copying
entire terminal transcripts.

### A. Executive outcome

Start with:

- What was implemented.
- What actually works through the application.
- What was demonstrated on Testnet.
- What remains incomplete.
- Whether any open order, unresolved submission/cancellation, or unexplained
  accounting difference remains.

Include a milestone table:

Milestone | Implementation state | Validation result | Evidence | Limitation

Use these validation results:
PASS / FAILED / BLOCKED / NOT RUN

Distinguish:
- Deterministic recorded-transport coverage.
- Actual order-lifecycle smoke.
- Actual strategy operation.
- Observed live fills.
- Tested but not live-observed failure cases.

For every blocker, state the exact next action.

### B. Source and environment provenance

Record:

- Ticket identifier and location/link.
- Absolute implementation worktree.
- Branch.
- Starting revision.
- Implementation commits and their purposes.
- Validated code revision.
- Revision used for each live run.
- Final Git status, including relevant uncommitted changes.
- Python executable and version.
- Imported gridlab source path.
- Relevant dependency/configuration versions.
- Report update time with an explicit timezone.

Distinguish the validated code revision from a later documentation-only
commit containing the final report.

If application code changed after a test or live run, say which evidence
still applies and what was rerun. Do not imply that an older passing result
validated later code automatically.

Record any material difference from the starting state described in the
handoff.

### C. Changed files and component reuse

Provide a table:

File | Important symbols/interfaces | Change | Reason | Validation

State the absolute repository root once, then use exact repository-relative
file paths.

Include:
- New files.
- Modified files.
- Renames/deletions, if any.
- Relevant uncommitted implementation files.
- Schema, contract, configuration, and entry-point changes.

Explain which components were:
- Reused.
- Adapted.
- Newly implemented.
- Kept for offline Paper use.

Describe backward compatibility where persisted records or canonical
contracts changed.

Do not count inherited Paper changes as new Testnet implementation work.

### D. Requirements and definitions of done

Map R1–R12 and the milestone criteria to evidence.

Use a compact table:

Requirement | Implementation file/symbol | Test or live evidence |
Status | Remaining limitation

A source reference establishes that code exists.
A test result establishes only the behavior actually exercised.
A live artifact establishes only the observed run.

Clearly identify missing or partially covered requirements.

Do not add new acceptance requirements merely to fill the report template.

### E. Important design decisions and assumptions

Record decisions that materially affect behavior, including:

- Normalized order-update versus execution representation.
- Identity/ownership binding.
- Trade deduplication and status-update handling.
- Reservation and partial-settlement behavior.
- Commission-asset handling.
- Unknown-outcome reconciliation.
- STOP/cancellation behavior.
- Restart and stream-gap recovery.
- Strategy follow-on rules after partial or full execution.
- Environment/account isolation.
- Remaining Paper dependencies.
- Trust/version boundaries for reused validated state.

For each material assumption, state:
- The assumption.
- Whether it was verified.
- Its evidence.
- What would fail or remain uncertain if it is wrong.

Document any deviation from the original prompt, its rationale, and its
authorization. Do not quietly convert an implementation shortcut into a new
requirement.

### F. Bugs, issues, and fixes

Maintain a concise findings table:

Finding | Evidence/reproduction | Cause | Fix | Regression evidence | Status

For each material bug:
- Describe the incorrect behavior and its consequence.
- Identify the affected file/symbol.
- Explain the demonstrated cause.
- Describe the change.
- Name the regression test or other verification.
- State whether it is fixed, partially fixed, deferred, or still open.

Distinguish:
- Pre-existing defects discovered during migration.
- Defects introduced and corrected during this implementation.
- Unverified hypotheses.
- External environment/API problems.
- Product limitations.

Do not describe a failure as "pre-existing" solely because an earlier report
used that label. Either provide current supporting evidence or mark that
classification unverified.

Include rejected hypotheses only when they materially explain a decision.

### G. Tests and validation actually executed

For each meaningful test selection or validation step, record:

- Exact reproducible command.
- Working directory and necessary import-path setup.
- Source revision/state.
- Classification: unit, recorded integration, live Testnet, lint, formatting,
  or repository gate.
- Passed, failed, skipped, and xfail counts, where applicable.
- Exit status.
- Relevant log/artifact path.
- What the result establishes.
- What it does not establish.

Record test counts from actual output; do not estimate them.

Keep historical or inspected-only tests separate from tests executed now.

Explain whether critical integration tests use public runtime interfaces,
recorded transport, private fault injection, or direct storage setup.

Record final-gate failures and their disposition accurately.
Do not run additional expensive tests merely to populate this report.

### H. Actual Testnet execution evidence

For every live validation sequence, record:

- Run identifier and timestamps.
- Exact source revision.
- Environment and endpoint hosts.
- Symbol.
- Redacted effective configuration.
- Order, exposure, duration, and request bounds.
- Client-order and exchange-order identities.
- Submission and acknowledgement outcomes.
- Partial/final executed quantities.
- Actual commission amounts grouped by asset.
- Cancellation and reconciliation outcomes.
- Initial bot allocation and resulting holdings/reservations.
- Any unexplained differences from exchange evidence.
- Observed START, STOP, and restart/continuation behavior.
- Remaining open bot orders.
- Pending commands/ingress requiring processing.
- Any OUTCOME_UNKNOWN or UNRESOLVED state.
- Machine-readable evidence artifact paths.

Where timing is relevant, distinguish:
- Exchange event time.
- Local receipt.
- Durable processing/commit.
- Operator request.
- Actual disable boundary.

Do not conflate an attempted action with a confirmed exchange outcome.

If a live step was not run, state the reason and the exact missing prerequisite.
Do not fill its fields with synthetic fixture results.

Do not include credentials, private keys, signed URLs, full environment
dumps, or unrelated account information.

### I. Controller review and orchestration

Briefly record:

Agent/role | Owned work | Delivered result | Controller verification

Record material findings from the independent final review and how they were
resolved.

Distinguish evidence the controller directly checked from evidence reported
by a subagent.

Do not include full agent conversations or duplicate their intermediate logs.

### J. Reproduction and remaining work

Provide exact commands for:

- Required local configuration, using secret placeholders.
- Relevant focused tests.
- Testnet order-lifecycle smoke.
- Strategy START.
- STOP.
- Restart/reconciliation and explicit continuation.

List:
- Remaining blockers.
- Known limitations.
- Deferred work that is outside this task.
- The next executable action for each incomplete milestone.

Identify the most useful source/test files for independent review, especially
those implementing execution accounting, deduplication, ambiguous outcomes,
STOP, and recovery.

## 15. Produce a focused implementation diff for independent review

In addition to the report, produce one review patch covering the new Testnet
implementation.

Suggested location:

analysis-reports/testnet/ticket-<actual-ticket-number>-implementation.patch

Use the repository's artifact convention if different.

The comparison baseline is:

8f63c6aecdf29522578ea772313dffefae9b4edf

Compare against the final implementation state.
Do not compare against main and include the 38 inherited Paper commits.

Include relevant:
- Application source.
- Tests.
- Configuration/schema changes.
- Operational documentation.

Exclude:
- Secrets.
- Databases.
- Large generated logs.
- The patch itself.
- Generated execution reports and run artifacts that would make the diff
  recursive or unnecessarily large.

Prefer generating the patch from committed implementation changes.

If relevant implementation changes remain uncommitted, include that delta
and new files explicitly, or clearly state that the patch is incomplete.
Do not omit new untracked source files silently.

Record the patch's comparison range and source state in the report.

Do not stage unrelated files or alter the working tree merely to generate
the patch. Do not force ignored generated artifacts into Git.

The patch is a review artifact, not another report or a new acceptance gate.

## 16. Final handoff to me

At completion, return the actual absolute paths or tracker links for:

1. The implementation ticket.
2. The consolidated execution report.
3. The focused implementation patch.
4. Relevant live evidence JSON files, if live validation ran.

Also provide a short chat summary containing:

- Final code revision and worktree status.
- M0/M1/M2/M3 results.
- Main implemented capabilities.
- Tests and final-gate outcome.
- Actual Testnet outcome.
- Any remaining open orders or unresolved obligations.
- The precise next action if blocked.

Do not make me reconstruct the result from progress messages.

The report and patch should describe the same implementation state, with
any difference explicitly explained.

Keep documentation proportional. The goal is a reviewable implementation
handoff, not a second documentation project.

## Six-hour campaign continuation after fc283ce

The active boundary regression at `e17a741` covers an acknowledged
placement, the accepted depth snapshot and a subsequent validated quote,
followed by fail-closed handling and STOP for an unsupported record.
The previous 3.312-second attempt remains unscored with its journal and
undispatched intent preserved.

The authorized December 11 preview refused
`FILL_PROFILE_BUY_NOT_PASSIVE` at a 1,448.74 USDT BUY and 1,447.65 USDT ask.
START did not apply. Authenticated STOP reconciled 150 USDT available,
zero ETH, zero reservations and no open or unresolved orders. The
active snapshot fix is locally verified. External validation of that
path, six-hour endurance, and authenticated fill/cycle coverage remain
pending. [Campaign evidence](../../../analysis-reports/testnet/ticket-164-six-hour-endurance-report.md#continuation-after-fc283ce-on-december-11-2026)

The following live campaign used source `48f7d3d`. It reached START and
ran 2,079.125 seconds before STOP. Windows logged a Modern Standby
network disconnect during the last coverage gap, and the runtime
latched the private-stream interruption. The first-hour checkpoint
was not reached. Prior to standby, the monitor had already measured
249.1785 seconds of unknown readiness coverage at 30 minutes.

Authenticated BUY `2103654` acquired 0.0103 ETH for 14.904718 USDT
with zero ETH commission. The resulting paired SELL and the other
BUY were canceled unfilled. STOP reconciled 135.095282 USDT available,
0.0103 ETH inventory, zero reservations, and zero open or unresolved
orders. The isolated journal and the original 3.312-second run are
preserved. [Live campaign evidence](../../../analysis-reports/testnet/ticket-164-six-hour-endurance-report.md#live-campaign-with-an-authenticated-buy-fill-on-december-11-2026)

The follow-up diagnosis confirmed 249.178500 unique seconds of unknown
coverage in the first 30 minutes. Commit `70d938c` corrects a reproduced
observer lifetime defect and records per-gap timing. The 2,100-second
order-disabled AC rehearsal completed with continuous synthetic
monitor coverage and released its scoped power request. The retained
lot and 135.095282 USDT remain assigned to the stopped allocation. A
redacted seven-batch BASE fixture replays that closing state.
Representative order-disabled timing and explicit independent funding
remain prerequisites for another qualification run.
[Diagnosis and handoff](../../../analysis-reports/testnet/ticket-164-six-hour-endurance-report.md#readiness-evidence-and-retained-lot-diagnosis)
