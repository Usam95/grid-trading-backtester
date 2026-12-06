"""Behavioral coverage for Ticket 66 search-domain and execution identity rules."""

from __future__ import annotations

import copy
from pathlib import Path
from types import SimpleNamespace

import pytest

import backend.research_search as search_module
import backend.research_search_service as service_module
from backend.research_configurations import (
    _path_set,
    build_catalogue,
    build_review,
)
from backend.research_search import (
    SEARCH_DETERMINISTIC_POLICY,
    SearchPlanError,
    build_search_identity,
    build_search_plan,
    normalize_domain,
)
from backend.schemas import (
    ResearchConfigurationPreviewRequest,
    ResearchSearchDomain,
    ResearchSearchRequest,
)
from backend.studio_runs import ProjectRevisionConflictError, SqliteStudioRunStore
from gridlab.api.facade import run_backtest
from test_ticket56_parameter_search import _inputs
from test_ticket64_research_job_lifecycle import _job


def _field(selection, path: str):
    return next(field for field in build_catalogue(selection).fields if field.path == path)


def _isolate_identity_search_admission(monkeypatch: pytest.MonkeyPatch) -> None:
    """Isolate identity binding from capacity; these tests never dispatch Search."""
    monkeypatch.setattr(
        search_module,
        "capacity_admission_for_plan",
        lambda **_kwargs: {
            "admitted": True,
            "status": "QUALIFIED",
            "warnings": [],
            "reasons": [],
        },
    )


def test_catalogue_declares_type_units_resolution_scale_and_mapping_capabilities():
    _project, selection, _configuration, _benchmark = _inputs()

    integer = _field(selection, "grid.levels")
    assert integer.value_type == "integer"
    assert integer.supported_units == ["levels"]
    assert integer.supported_scales == ["linear"]
    assert integer.supported_resolutions == ["values", "step", "count"]
    assert integer.supported_mappings == ["identity"]

    enum = _field(selection, "grid.spacing")
    assert enum.value_type == "enum"
    assert enum.allowed_values == ["geometric", "arithmetic", "atr"]
    assert enum.supported_resolutions == ["values"]

    boolean = _field(selection, "fill.fill_on_touch")
    assert boolean.value_type == "boolean"
    assert boolean.allowed_values == [True, False]

    action_set = _field(
        selection, "grid.regime.action_policy.range_normal_allowed_actions"
    )
    assert action_set.value_type == "action_set"
    assert action_set.supported_mappings == ["canonical_actions"]
    assert action_set.supported_resolutions == ["values"]

    nullable = _field(selection, "fill.participation")
    assert nullable.nullable is True


@pytest.mark.parametrize(
    ("domain", "message"),
    [
        (
            ResearchSearchDomain(path="grid.levels", values=[8], unit="price"),
            "unit .* unsupported",
        ),
        (
            ResearchSearchDomain(
                path="grid.levels", start=8, stop=16, step=4, scale="log"
            ),
            "scale .* unsupported",
        ),
        (
            ResearchSearchDomain(path="grid.levels", values=[8], mapping="scaled"),
            "mapping .* unsupported",
        ),
        (
            ResearchSearchDomain(path="grid.spacing", start=0, stop=1, resolution=2),
            "does not support count resolution",
        ),
        (
            ResearchSearchDomain(path="grid.levels", values=[1]),
            "out-of-range",
        ),
        (
            ResearchSearchDomain(path="fees.taker", values=[float("nan")]),
            "must be finite",
        ),
        (
            ResearchSearchDomain(
                path="grid.regime.action_policy.range_normal_allowed_actions",
                values=[["hold", "hold"]],
            ),
            "duplicate actions",
        ),
        (
            ResearchSearchDomain(
                path="grid.regime.action_policy.range_normal_allowed_actions",
                values=[["not-an-action"]],
            ),
            "unsupported actions",
        ),
    ],
)
def test_domain_capability_rejections_are_precise(
    domain: ResearchSearchDomain, message: str
):
    _project, selection, _configuration, _benchmark = _inputs()
    with pytest.raises(SearchPlanError, match=message):
        normalize_domain(domain, field=_field(selection, domain.path))


@pytest.mark.parametrize(
    ("path", "domain", "expected"),
    [
        (
            "grid.levels",
            ResearchSearchDomain(path="grid.levels", values=[12, 8], unit="levels"),
            [8, 12],
        ),
        (
            "grid.levels",
            ResearchSearchDomain(path="grid.levels", start=8, stop=16, step=4),
            [8, 12, 16],
        ),
        (
            "grid.levels",
            ResearchSearchDomain(path="grid.levels", start=8, stop=16, resolution=3),
            [8, 12, 16],
        ),
        (
            "fees.taker",
            ResearchSearchDomain(
                path="fees.taker", start=0.0005, stop=0.005, resolution=3, scale="log"
            ),
            [0.0005, 0.0015811388300841897, 0.005],
        ),
        (
            "grid.spacing",
            ResearchSearchDomain(path="grid.spacing", values=["atr"]),
            ["atr"],
        ),
        (
            "fill.fill_on_touch",
            ResearchSearchDomain(path="fill.fill_on_touch", values=[True, False]),
            [False, True],
        ),
        (
            "grid.regime.action_policy.range_normal_allowed_actions",
            ResearchSearchDomain(
                path="grid.regime.action_policy.range_normal_allowed_actions",
                values=[["reduce_only_sell", "hold"]],
            ),
            [["hold", "reduce_only_sell"]],
        ),
    ],
)
def test_supported_domain_types_scales_resolutions_units_and_mappings(
    path: str, domain: ResearchSearchDomain, expected: list[object]
):
    _project, selection, _configuration, _benchmark = _inputs()
    normalized = normalize_domain(domain, field=_field(selection, path))
    assert normalized.values == expected


def test_active_catalogue_dependency_is_checked_before_inactive_dependency():
    project, selection, configuration, benchmark = _inputs()
    preview, trials = build_search_plan(
        project,
        selection,
        configuration,
        benchmark,
        ResearchSearchRequest(
            expected_revision=project.revision,
            execution_mode="parameter_search",
            domains=[
                ResearchSearchDomain(
                    path="grid.regime.range_lookback_bars", values=[100, 120]
                )
            ],
        ),
    )
    assert preview.valid
    assert [trial.parameters["grid.regime.range_lookback_bars"] for trial in trials] == [
        100,
        120,
    ]


@pytest.mark.parametrize(
    ("path", "message"),
    [
        ("not.a.catalogue.field", "not in the backend catalogue"),
        ("grid.regime.range_atr_multiplier", "inactive"),
        ("grid.adaptation_mode", "fixed"),
    ],
)
def test_unknown_inactive_and_fixed_domains_fail_during_backend_admission(
    path: str, message: str
):
    project, selection, configuration, benchmark = _inputs()
    preview, trials = build_search_plan(
        project,
        selection,
        configuration,
        benchmark,
        ResearchSearchRequest(
            expected_revision=project.revision,
            execution_mode="parameter_search",
            domains=[ResearchSearchDomain(path=path, values=[8])],
        ),
    )
    assert not preview.valid
    assert any(message in error for error in preview.errors)
    assert all(trial.status != "COMPLETED" for trial in trials)


def test_duplicate_and_conflicting_domains_fail_before_family_generation():
    project, selection, configuration, benchmark = _inputs()
    duplicate_preview, duplicate_trials = build_search_plan(
        project,
        selection,
        configuration,
        benchmark,
        ResearchSearchRequest(
            expected_revision=project.revision,
            execution_mode="parameter_search",
            domains=[
                ResearchSearchDomain(path="grid.levels", values=[8]),
                ResearchSearchDomain(path="grid.levels", values=[12]),
            ],
        ),
    )
    assert not duplicate_preview.valid
    assert any("duplicate search domain" in error for error in duplicate_preview.errors)
    assert all(trial.status != "COMPLETED" for trial in duplicate_trials)

    _field_levels = _field(selection, "grid.levels")
    with pytest.raises(SearchPlanError, match="cannot combine discrete values"):
        normalize_domain(
            ResearchSearchDomain(path="grid.levels", values=[8, 12], start=8, stop=16),
            field=_field_levels,
        )


def test_staged_family_includes_seed_but_omits_admission_revision_from_identity():
    project, selection, configuration, benchmark = _inputs()
    first_request = ResearchSearchRequest(
        expected_revision=1,
        execution_mode="parameter_search",
        domains=[ResearchSearchDomain(path="grid.levels", values=[16, 8, 12])],
        trial_budget=2,
        seed=None,
    )
    second_request = first_request.model_copy(
        update={"expected_revision": 99, "seed": 123456}
    )
    first_preview, first_trials = build_search_plan(
        project, selection, configuration, benchmark, first_request
    )
    second_preview, second_trials = build_search_plan(
        project, selection, configuration, benchmark, second_request
    )
    assert first_preview.valid and second_preview.valid
    assert first_preview.deterministic_policy == SEARCH_DETERMINISTIC_POLICY
    assert first_preview.seed == search_module.DEFAULT_SEED
    assert second_preview.seed == 123456
    assert [trial.parameters for trial in first_trials] != [
        trial.parameters for trial in second_trials
    ] or first_preview.family_identity != second_preview.family_identity
    assert first_preview.family_identity != second_preview.family_identity
    assert build_search_identity(first_preview, first_request) != build_search_identity(
        second_preview, second_request
    )
    explicit_request = first_request.model_copy(
        update={
            "domains": [
                ResearchSearchDomain(
                    path="grid.levels", values=[16, 8, 12], unit="levels", mapping="identity"
                )
            ]
        }
    )
    explicit_preview, _ = build_search_plan(
        project, selection, configuration, benchmark, explicit_request
    )
    assert explicit_preview.family_identity == first_preview.family_identity
    assert build_search_identity(explicit_preview, explicit_request) == build_search_identity(
        first_preview, first_request
    )
    assert [trial.planned_engine_configuration_identity for trial in first_trials]
    assert all(
        trial.planned_engine_configuration_identity != trial.configuration_identity
        for trial in first_trials
    )


def test_each_material_search_input_changes_family_and_cache_identity(
    monkeypatch: pytest.MonkeyPatch,
):
    project, selection, configuration, benchmark = _inputs()
    request = ResearchSearchRequest(
        expected_revision=project.revision,
        execution_mode="parameter_search",
        domains=[ResearchSearchDomain(path="grid.levels", values=[8, 12])],
    )

    def identity_for(
        *,
        request_override=request,
        selection_override=selection,
        configuration_override=configuration,
        benchmark_override=benchmark,
    ):
        preview, _ = build_search_plan(
            project,
            selection_override,
            configuration_override,
            benchmark_override,
            request_override,
        )
        assert preview.valid
        return preview, build_search_identity(preview, request_override)

    _baseline_preview, baseline = identity_for()
    variations = [
        identity_for(
            request_override=request.model_copy(
                update={
                    "domains": [
                        ResearchSearchDomain(path="grid.levels", values=[8, 16])
                    ]
                }
            )
        ),
        identity_for(
            configuration_override=configuration.model_copy(
                update={"configuration_id": "configuration-material-change"}
            )
        ),
        identity_for(
            selection_override=selection.model_copy(
                update={"dataset_identity": "e" * 64}
            )
        ),
        identity_for(
            benchmark_override=benchmark.model_copy(
                update={"selection_id": "benchmark-material-change"}
            )
        ),
    ]
    assert all(
        identity.family != baseline.family and identity.cache_key != baseline.cache_key
        for _preview, identity in variations
    )

    monkeypatch.setattr(search_module, "SEARCH_ENGINE_IDENTITY", "gridlab-engine/test")
    _engine_preview, engine_identity = identity_for()
    assert engine_identity.family != baseline.family
    monkeypatch.setattr(search_module, "SEARCH_BUILD_IDENTITY", "gridlab-build/test")
    _build_preview, build_identity = identity_for()
    assert build_identity.family != engine_identity.family


def test_nested_trial_parameters_are_deeply_immutable():
    project, selection, configuration, benchmark = _inputs()
    original_requested = copy.deepcopy(configuration.requested)
    preview, trials = build_search_plan(
        project,
        selection,
        configuration,
        benchmark,
        ResearchSearchRequest(
            expected_revision=project.revision,
            execution_mode="parameter_search",
            domains=[
                ResearchSearchDomain(
                    path="grid.regime.action_policy.range_normal_allowed_actions",
                    values=[["reduce_only_sell", "hold"], ["hold"]],
                )
            ],
        ),
    )
    assert preview.valid
    assert len(trials) == 2
    first_actions = trials[0].parameters[
        "grid.regime.action_policy.range_normal_allowed_actions"
    ]
    sibling_actions = trials[1].parameters[
        "grid.regime.action_policy.range_normal_allowed_actions"
    ]
    assert isinstance(first_actions, list)
    first_actions.append("exposure_increasing_buy")
    assert "exposure_increasing_buy" not in sibling_actions
    assert configuration.requested == original_requested


def test_explicit_repository_root_supplies_browser_panel_and_execution_archive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    database, job = _job(tmp_path, statuses=["PENDING"])
    project, selection, configuration, benchmark = _inputs()
    monkeypatch.setattr(
        service_module,
        "_dependencies",
        lambda _project_id, _store: (project, selection, configuration, benchmark),
    )
    intended_root = tmp_path / "intended-archive"
    captured: dict[str, object] = {}
    panel = {"archive_id": "intended-panel"}

    def datasets(root):
        captured["browser_root"] = root
        return {}

    monkeypatch.setattr(
        service_module,
        "DatasetAnalysisService",
        lambda root: SimpleNamespace(datasets=lambda: datasets(root)),
    )
    monkeypatch.setattr(
        service_module,
        "read_synchronized_production_archive",
        lambda root: captured.update({"panel_root": root}) or panel,
    )
    monkeypatch.setattr(
        service_module,
        "studio_production_panel_repository",
        lambda: pytest.fail("explicit execution root must not use the global repository"),
    )

    def executor(request, browser, received_panel, root, _defaults):
        captured.update(
            {
                "executor_browser": browser,
                "executor_panel": received_panel,
                "executor_root": root,
                "request": request,
            }
        )
        return SimpleNamespace(
            submitted_configuration=SimpleNamespace(
                effective_identity=job.trials[0].planned_engine_configuration_identity
            ),
            model_dump=lambda **_kwargs: {"economic": {"final_equity": 250.0}},
        )

    service_module.execute_research_search_job(
        job.id, database, intended_root, trial_executor=executor
    )
    with SqliteStudioRunStore(database) as store:
        final = store.get_research_search_job(job.id)
    assert final is not None and final.status == "COMPLETED"
    assert final.trials[0].configuration_identity == configuration.configuration_id
    assert final.trials[0].engine_configuration_identity == (
        final.trials[0].planned_engine_configuration_identity
    )
    assert captured["browser_root"] == intended_root
    assert captured["panel_root"] == intended_root
    assert captured["executor_root"] == intended_root
    assert captured["executor_panel"] is panel


def test_executed_identity_mismatch_preserves_evidence_and_blocks_winner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    database, job = _job(tmp_path, statuses=["PENDING"])
    project, selection, configuration, benchmark = _inputs()
    monkeypatch.setattr(
        service_module,
        "_dependencies",
        lambda _project_id, _store: (project, selection, configuration, benchmark),
    )
    intended_root = tmp_path / "archive"
    monkeypatch.setattr(
        service_module,
        "DatasetAnalysisService",
        lambda _root: SimpleNamespace(datasets=lambda: {}),
    )
    monkeypatch.setattr(
        service_module,
        "read_synchronized_production_archive",
        lambda _root: {"archive_id": "archive"},
    )

    actual_identity = "gridlab-effective/v1:sha256:executed-mismatch"

    def executor(*_args):
        return SimpleNamespace(
            submitted_configuration=SimpleNamespace(effective_identity=actual_identity),
            model_dump=lambda **_kwargs: {
                "economic": {"final_equity": 251.0},
                "executed_identity": actual_identity,
            },
        )

    service_module.execute_research_search_job(
        job.id, database, intended_root, trial_executor=executor
    )
    with SqliteStudioRunStore(database) as store:
        final = store.get_research_search_job(job.id)
    assert final is not None
    assert final.status == "FAILED"
    assert final.winner_eligible is False
    assert final.trials[0].status == "FAILED"
    assert final.trials[0].engine_configuration_identity == actual_identity
    assert final.trials[0].result == {
        "economic": {"final_equity": 251.0},
        "executed_identity": actual_identity,
    }
    assert final.trials[0].error is not None
    assert "expected" in final.trials[0].error
    assert actual_identity in final.trials[0].error


def test_ineligible_completed_cache_entry_is_not_reused(tmp_path: Path, monkeypatch):
    database, job = _job(tmp_path)
    project, selection, configuration, benchmark = _inputs()
    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(
            job.model_copy(update={"status": "COMPLETED", "winner_eligible": False})
        )
        monkeypatch.setattr(
            service_module,
            "_dependencies",
            lambda _project_id, _store: (project, selection, configuration, benchmark),
        )
        replacement = service_module.research_search_service.create(
            project.id, job.request, store
        )
    assert replacement.id != job.id
    assert replacement.cache_hit is False


def test_completed_search_cache_survives_an_admission_revision_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _isolate_identity_search_admission(monkeypatch)
    database, job = _job(tmp_path)
    project, selection, configuration, benchmark = _inputs()
    completed_trial = job.trials[0].model_copy(
        update={
            "status": "COMPLETED",
            "engine_configuration_identity": job.trials[0].planned_engine_configuration_identity,
            "result": {"economic": {"final_equity": 250.0}},
        }
    )
    completed_job = job.model_copy(
        update={
            "status": "COMPLETED",
            "trials": [completed_trial],
            "planned_trials": 1,
            "completed_trials": 1,
            "winner_eligible": True,
        }
    )
    revised_project = project.model_copy(update={"revision": project.revision + 1})
    monkeypatch.setattr(
        service_module,
        "_dependencies",
        lambda _project_id, _store: (revised_project, selection, configuration, benchmark),
    )
    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(completed_job)
        store.save_project(revised_project)
        request = job.request.model_copy(update={"expected_revision": revised_project.revision})
        cached = service_module.research_search_service.create(
            project.id, request, store
        )
    assert cached.cache_hit is True
    assert cached.cached_from_job_id == job.id
    assert cached.identity.cache_key == job.identity.cache_key
    assert cached.identity.family != cached.id
    with SqliteStudioRunStore(database) as store:
        bound_project = store.get_project(project.id)
        persisted_cache_hit = store.get_research_search_job(cached.id)
    assert bound_project is not None
    assert bound_project.references.search == cached.id
    assert persisted_cache_hit is not None
    assert persisted_cache_hit.id == cached.id
    assert persisted_cache_hit.identity.family == cached.identity.family


def test_active_search_reuse_binds_exact_job_without_overwriting_newer_progress(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _isolate_identity_search_admission(monkeypatch)
    database, template = _job(tmp_path)
    project, selection, configuration, benchmark = _inputs()
    active = template.model_copy(update={"status": "RUNNING", "progress": 10})
    request = active.request.model_copy(update={"expected_revision": project.revision})
    monkeypatch.setattr(
        service_module,
        "_dependencies",
        lambda _project_id, _store: (project, selection, configuration, benchmark),
    )

    with SqliteStudioRunStore(database) as store:
        store.save_project(project)
        store.save_research_search_job(active)
        original_lookup = store.latest_research_search_job_status_by_cache_key

        def lookup_then_advance(cache_key: str, project_id: str | None = None):
            observed = original_lookup(cache_key, project_id)
            assert observed is not None
            store.save_research_search_job(
                active.model_copy(update={"progress": 42})
            )
            return observed

        monkeypatch.setattr(
            store, "latest_research_search_job_status_by_cache_key", lookup_then_advance
        )
        reused = service_module.research_search_service.create(
            project.id, request, store
        )
        bound_project = store.get_project(project.id)
        persisted_job = store.get_research_search_job_status(active.id)

    assert reused.id == active.id
    assert reused.identity.family != reused.id
    assert bound_project is not None
    assert bound_project.references.search == reused.id
    assert persisted_job is not None
    assert persisted_job.progress == 42


def test_stale_search_binding_does_not_insert_job_or_change_project_reference(
    tmp_path: Path,
):
    database, template = _job(tmp_path)
    project, _selection, _configuration, _benchmark = _inputs()
    current_project = project.model_copy(
        update={
            "revision": project.revision + 1,
            "references": project.references.model_copy(
                update={"search": template.id}
            ),
        }
    )
    unbound_job = template.model_copy(update={"id": "stale-search-rebind"})
    proposed_project = project.model_copy(
        update={
            "revision": project.revision + 1,
            "references": project.references.model_copy(
                update={"search": unbound_job.id}
            ),
        }
    )

    with SqliteStudioRunStore(database) as store:
        store.save_project(current_project)
        with pytest.raises(ProjectRevisionConflictError):
            store.bind_research_search_job_atomic(
                unbound_job, proposed_project, expected_revision=project.revision
            )
        unchanged_project = store.get_project(project.id)
        stale_job = store.get_research_search_job(unbound_job.id)

    assert unchanged_project == current_project
    assert unchanged_project is not None
    assert unchanged_project.references.search == template.id
    assert stale_job is None


def test_two_valid_search_configs_change_canonical_engine_economic_evidence():
    project, selection, configuration, benchmark = _inputs()
    preview, trials = build_search_plan(
        project,
        selection,
        configuration,
        benchmark,
        ResearchSearchRequest(
            expected_revision=project.revision,
            execution_mode="parameter_search",
            domains=[ResearchSearchDomain(path="grid.levels", values=[8, 24])],
        ),
    )
    assert preview.valid

    economic_outputs: list[dict[str, float]] = []
    for trial in trials:
        values = copy.deepcopy(configuration.requested)
        for path, value in trial.parameters.items():
            _path_set(values, path, copy.deepcopy(value))
        review = build_review(
            ResearchConfigurationPreviewRequest(values=values),
            project_id=project.id,
            selection=selection,
        )
        assert review.valid
        spec = copy.deepcopy(review.effective)
        spec["symbol"] = selection.symbol
        spec["data"] = {
            "kind": "synthetic",
            "n": 400,
            "start_price": 100,
            "seed": 13,
            "sigma": 0.02,
            "regime": "range",
            "interval_minutes": 60,
        }
        result = run_backtest(spec, include_trades=False)
        metrics = result["metrics"]
        economic_outputs.append(
            {
                "final_equity": float(metrics["final_equity"]),
                "fees_paid": float(metrics["fees_paid"]),
                "realized_pnl": float(metrics["realized_pnl"]),
                "n_trades": float(metrics["n_trades"]),
            }
        )

    assert economic_outputs[0] != economic_outputs[1]
    assert economic_outputs[0]["final_equity"] != economic_outputs[1]["final_equity"]
