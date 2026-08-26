# Research jobs

## Purpose

Track long-running adaptive research separately from one-off Experiments and Grid Lab runs. The view also presents archive synchronization jobs when present.

![Research jobs](../images/research-jobs.png "Adaptive research jobs and archive synchronization status")

## When and prerequisites

Open when you want to start or reconnect to an adaptive research job, or inspect an archive synchronization job.

## Inputs/configuration

The current experiment draft supplies the adaptive base specification and declared dataset context. Start a bounded adaptive research job, reconnect by job identity, or cancel an active job where the screen permits. Cancellation takes effect at a phase checkpoint, not necessarily immediately.

## What the backend does

Jobs are identity-bound, resumable, restart-safe, cancellable, and bounded. The backend records worker history and terminal errors; the browser polls and renders status.

## Outputs

Job family, identity, status (`QUEUED`, `RUNNING`, `RESUMABLE`, `COMPLETED`, `FAILED`, or `CANCELLED` as applicable), phase, progress, elapsed time, checkpoint and result/error details.

## Connections and limitations

Experiments jobs, Grid Lab run jobs, panel-robustness jobs, and adaptive Research jobs remain distinct. Runs has a narrower history view: completed Experiments jobs only. A job's completion is not evidence that promotion gates passed.
