from backend.research_configurations import build_review
from backend.schemas import ResearchConfigurationPreviewRequest


def test_review_distinguishes_target_principal_from_runtime_admission():
    def review(size):
        response = build_review(
            ResearchConfigurationPreviewRequest(values={
                "grid.levels": 12, "sizing.mode": "fixed_quote",
                "sizing.value": size, "bootstrap.base_fraction": 0.5,
            }), project_id="preview",
        )
        assert response.valid, response.errors
        return response.derived["feasibility"]

    dense = review(80)
    assert dense["planned_levels"] == 12
    assert dense["target_principal"] == "960"
    assert dense["status"] == "limited"
    assert review(5)["status"] == "runtime_checks_required"
