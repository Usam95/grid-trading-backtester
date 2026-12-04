from datetime import datetime, timedelta, timezone

from backend.schemas import (
    Ticket16CandidateEvidenceIdentity,
    Ticket16CandidateEvidenceJob,
    Ticket16CandidateEvidenceRequest,
)
from backend.studio_runs import SqliteStudioRunStore


def _job(now: datetime) -> Ticket16CandidateEvidenceJob:
    request = Ticket16CandidateEvidenceRequest(
        project_id="project-1",
        search_job_id="search-1",
        candidate_ordinal=3,
        result_id="result-3",
        selection_id="selection-1",
        search_family_identity="sha256:family",
        candidate_configuration_identity="sha256:configuration",
        engine_configuration_identity="sha256:engine",
        source_dataset_identity="sha256:dataset",
        source_range_identity="sha256:range",
    )
    identity = Ticket16CandidateEvidenceIdentity(
        **request.model_dump(),
        request_digest="sha256:request",
        cache_key="sha256:cache",
    )
    return Ticket16CandidateEvidenceJob(
        id="ticket16-1",
        status="QUEUED",
        created_at=now,
        updated_at=now,
        progress=0,
        request=request,
        identity=identity,
    )


def test_ticket16_candidate_job_is_project_bound_durable_and_lease_owned(tmp_path):
    now = datetime(2026, 12, 3, tzinfo=timezone.utc)
    db = tmp_path / "studio.sqlite"
    store = SqliteStudioRunStore(db)
    queued = _job(now)
    assert store.save_ticket16_candidate_evidence_job(queued)
    assert store.get_ticket16_candidate_evidence_job(queued.id) == queued

    running = store.claim_ticket16_candidate_evidence_job(
        queued.id, lease_token="worker-a", lease_seconds=30, now=now
    )
    assert running is not None
    assert running.status == "RUNNING"
    assert store.claim_ticket16_candidate_evidence_job(
        queued.id, lease_token="worker-b", now=now + timedelta(seconds=1)
    ) is None

    checkpointed = running.model_copy(
        update={
            "updated_at": now + timedelta(seconds=2),
            "progress": 35,
            "phase": "walk-forward",
            "checkpoint": "development-snapshot-loaded",
        }
    )
    assert not store.save_ticket16_candidate_evidence_job(
        checkpointed, lease_token="stale-worker"
    )
    assert store.save_ticket16_candidate_evidence_job(
        checkpointed, lease_token="worker-a", lease_seconds=5
    )
    store._connection.close()

    restarted = SqliteStudioRunStore(db)
    recovered = restarted.claim_ticket16_candidate_evidence_job(
        queued.id,
        lease_token="worker-b",
        now=now + timedelta(seconds=8),
    )
    assert recovered is not None
    assert recovered.status == "RUNNING"
    assert recovered.checkpoint == "development-snapshot-loaded"
    assert recovered.progress == 35
    assert restarted.list_ticket16_candidate_evidence_jobs(
        project_id="project-1"
    ) == [recovered]
    assert restarted.list_ticket16_candidate_evidence_jobs() == [recovered]
    assert restarted.list_ticket16_candidate_evidence_jobs(project_id="other") == []


def test_ticket16_candidate_job_rejects_mixed_project_identity(tmp_path):
    import pytest

    now = datetime(2026, 12, 3, tzinfo=timezone.utc)
    job = _job(now)
    with pytest.raises(ValueError, match="project_id"):
        Ticket16CandidateEvidenceJob.model_validate(
            {
                **job.model_dump(),
                "identity": job.identity.model_copy(
                    update={"project_id": "other"}
                ).model_dump(),
            }
        )


def test_running_ticket16_cancellation_cannot_be_overwritten_by_stale_worker(tmp_path):
    now = datetime(2026, 12, 3, tzinfo=timezone.utc)
    store = SqliteStudioRunStore(tmp_path / "studio.sqlite")
    queued = _job(now)
    assert store.save_ticket16_candidate_evidence_job(queued)
    running = store.claim_ticket16_candidate_evidence_job(
        queued.id, lease_token="worker-a", now=now
    )
    assert running is not None
    cancelled = store.cancel_ticket16_candidate_evidence_job(
        queued.id, now=now + timedelta(seconds=1)
    )
    assert cancelled is not None and cancelled.cancellation_requested
    stale_completion = running.model_copy(
        update={
            "status": "COMPLETED",
            "artifact_id": "ticket16-artifact-1",
            "progress": 100,
            "updated_at": now + timedelta(seconds=2),
        }
    )
    assert not store.save_ticket16_candidate_evidence_job(
        stale_completion, lease_token="worker-a"
    )
    assert store.get_ticket16_candidate_evidence_job(queued.id).status == "RUNNING"
