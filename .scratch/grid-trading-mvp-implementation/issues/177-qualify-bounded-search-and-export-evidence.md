# 177 — Qualify bounded Search and export reproducible evidence

Type: verification / Research Studio workflow
Status: open
Label: ready-for-human
Blocked by: none

## What to build

Restore the smallest useful, authorized Research Studio Search workflow on the corrected replay build. Take one reviewed configuration through a durable job and Results, and reopen its exact evidence from a portable export. Give the researcher a meaningful explanation when admission denies the workload.

The audit’s one-trial preview returned an invalid capacity plan and starting the job returned HTTP 400 before dispatch. Ticket 105 qualified an earlier identity. Ticket 163 owns the later worker sizing decision and is downstream of this qualification.

## Acceptance criteria

- [ ] Before measurement, obtain explicit approval of the source/workstation, verified development-only data, workload and ceilings for trials, bars, time, retries, disk and workers. A synthetic diagnostic or stale 512-trial calibration cannot qualify the current build. The prior 32-attempt diagnostic authorization does not extend to this ticket.
- [ ] Use the existing capacity mechanism, job store and immutable artifact path. Record current build and dependency identity, execution policy, workload envelope and resource evidence, including coordinator, workers, staging and durable writes. A representative workload either earns bounded admission or produces an explicit refusal with the missing evidence and next authorized action. A refusal leaves workflow restoration open.
- [ ] After qualification, use Research V2 to bind a verified development range and reviewed configuration, preview, start one configuration, reopen its exact Results, and export an evidence bundle. Its digest and manifest bind the data revision, effective assumptions, run/trial, backend metrics and available order, fill, rejection and inventory evidence. A separate reader verifies the digest and reconstructs the same breakdown.
- [ ] Keep stale and mismatched plans fail-closed with safe operator-facing guidance. Preserve rejected, failed, canceled, reused and completed trial outcomes. A job may finish with zero eligible candidates.
- [ ] Hand off the measured envelope to Ticket 163. Worker-default selection stays within that ticket. This milestone grants no economic qualification or Paper, Testnet or live authority.

## Focused regression tests

- [ ] Capacity loader and Search routes, stale source/dependency or mismatched workload denies before job creation. The supported small envelope is accepted only with matching evidence.
- [ ] One small deterministic Studio integration case with the supported service and a single worker. Verify preview identity, durable binding, artifact retrieval and export/readback. Assert full metric values survive chart sampling and a modified export fails digest verification.
- [ ] Isolated job lifecycle case exercises cancellation and restart/reattach through the existing store, and a tiny fixture family with failed/rejected outcomes produces no winner. Keep fixture evidence separate from production qualification.

## Reuse and boundaries

Use Ticket 105's qualification procedure and existing Ticket 137 job binding, Ticket 147 Results recovery, Ticket 152 error contracts and Ticket 160–162 artifact infrastructure. Keep the existing admission guard. Any measured production run requires the separate approval described above. No reserved data, external services or campaign activity.

## Progress

Tickets 175 and 176 are merged on local `main` and their replay changes are present in this implementation.

- Search can consume an exact selected-configuration capacity receipt. It binds the verified development dataset and range, effective configuration and execution policy, benchmark artifacts, source, dependencies, and workstation. The boundary allows one trial and one worker with zero automatic retries. Broad Search retains its existing qualification path. Missing or mismatched evidence denies admission before a job can be created.
- Research V2 Results now offers a JSON download for the exact completed Search trial. Its manifest binds the immutable artifact sections and the reported metrics, including order rejection counts when present. The export contains the stored bounded grid and trade presentation and describes section availability. The reader checks canonical encoding, the bundle digest, and section digests.
- Offline tests use temporary stores and synthetic inputs. They exercise receipt integrity, exact-range admission, denial before durable creation, initial job binding, and export and readback. The fixture receipts are never installed as production qualification.

Real-data qualification remains open. The next step is to review and approve an exact source and workstation, the development snapshot, one reviewed configuration and its benchmarks, and the resource ceilings. A measured run and Research V2 readback must precede closing this ticket or handing a measured envelope to Ticket 163.
