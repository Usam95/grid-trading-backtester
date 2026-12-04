import pytest

from backend.research_performance_exposure import PerformanceInspection


@pytest.mark.parametrize("override", [
    {"inspection_id": None}, {"configuration_identity": 42},
    {"result_identity": " "}, {"source_identities": (None,)},
    {"source_identities": (" ",)},
])
def test_invalid_identity_metadata_cannot_become_known_inspection(override):
    payload = {
        "inspection_id": "inspection-a", "configuration_identity": "config-a",
        "result_identity": "result-a", "research_job_id": "job-a",
        "state": "inspected", "source_identities": ("source-a",),
    }
    with pytest.raises(ValueError):
        PerformanceInspection(**{**payload, **override})
