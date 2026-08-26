# Statuses and identities

## Job statuses

Jobs may be `QUEUED`, `RUNNING`, `RESUMABLE`, `COMPLETED`, `FAILED`, or `CANCELLED`, depending on family. A cancellation request is checkpointed. A transient polling failure is not the same as a failed backend job.

## Evidence status

`provenance.computed` means every required section was derived from real execution; it does not mean every regime cell was observed. Calendar completeness is a separate gate. Unverified sections must remain visible and fail closed.

## Identity fields

Keep job IDs, run IDs, artifact IDs, dataset IDs, verified-range IDs, configuration IDs, trial-family identities, and replay fingerprints together when exporting or reviewing evidence. Equal-looking screen values do not establish equal identity.

## Authority

Research identities and passing gates are evidence only. Candidate selection is a read-only handoff; package admission and runtime controls belong to separate Operations workflows.

