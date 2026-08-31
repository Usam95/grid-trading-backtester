# 68 — Surface live research progress and runtime estimates

**What to build:** Give the operator truthful, backend-owned feedback while a
durable research job is executing a long canonical replay, including the
current phase, elapsed time, heartbeat freshness, completed work, and a
carefully qualified runtime estimate. The Research Studio V2 status surface
must explain whether a job is active, slow but alive, stale, resumable, or
terminal without fabricating progress or changing research evidence.

**Blocked by:** 56 — Configure and execute durable parameter search (resolved);
64 — Repair durable research-job lifecycle and reviewed-plan execution
(resolved).

**Status:** ready-for-agent

- [ ] The durable research job records and exposes periodic activity updates
  during canonical replay, including a phase/checkpoint, last-activity time,
  elapsed time, and a bounded processed-work/total-work measure where the
  engine can provide one; updates do not create a second job store or mutate
  immutable research inputs/evidence.
- [ ] Selected-configuration and parameter-search jobs retain truthful planned,
  attempted, completed, failed, invalid, and duplicate trial counts while
  reporting in-flight work separately from sealed trial evidence.
- [ ] Runtime estimates are derived from the admitted range/work size and
  observed execution rate or a clearly identified calibrated baseline; the
  system displays `estimating` or an explicitly approximate estimate when
  evidence is insufficient and never presents a fixed ten-second promise for a
  long replay.
- [ ] Research Studio V2 shows `running for`, current phase, last activity,
  processed work where available, and estimated remaining time where justified;
  it distinguishes an active/slow worker from a stale or resumable job and
  preserves the existing cancel and reattach behavior.
- [ ] Refresh and browser reattachment restore the same job status and timing
  facts, and a terminal transition replaces the live status with the sealed
  outcome and final elapsed time.
- [ ] Regression tests cover a long single-trial replay whose progress remains
  at the trial-start boundary, prove heartbeat/progress updates and honest
  count semantics, and verify the browser renders elapsed/phase/stale/ETA
  states without calculating financial metrics.

## Evidence motivating this ticket

The live selected-configuration job for the SOLEUR project replayed about
92,160 one-minute bars. It remained `RUNNING` at `10%`, checkpoint
`trial-0-started`, with no durable update for more than 15 minutes while the
worker continued consuming CPU. The persisted preview reported an estimated
runtime of 10 seconds. The current status row does not show elapsed time,
phase, heartbeat freshness, or processed work, so the operator cannot
distinguish normal long execution from a stalled worker.

**Non-goals:** Do not change strategy semantics, canonical accounting,
candidate ranking, promotion gates, or result identities. Do not make the
browser infer financial progress or invent an ETA from wall-clock time alone.
