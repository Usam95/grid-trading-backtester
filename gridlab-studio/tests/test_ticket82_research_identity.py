from dataclasses import replace

from backend.research_identity import build_research_build_provenance
from backend.research_cache import trial_cache_identity
from backend.research_search import build_search_plan
from backend.schemas import ResearchSearchDomain, ResearchSearchRequest
from test_ticket56_parameter_search import _inputs
from gridlab.engine.compiled import ExecutionProvenance


def _provenance(**overrides):
    values = {
        "source_revision": "a" * 40,
        "source_status": "clean",
        "dependency_lock_identity": "lock-a",
        "evidence_schema_identity": "schema-a",
        "execution_provenance": ExecutionProvenance.reference(),
        "engine_identity": "engine-a",
        "base_build_identity": "build-a",
    }
    values.update(overrides)
    return build_research_build_provenance(**values)


def test_research_build_identity_binds_each_reusable_evidence_dimension():
    baseline = _provenance()

    variants = (
        _provenance(source_revision="b" * 40),
        _provenance(dependency_lock_identity="lock-b"),
        _provenance(evidence_schema_identity="schema-b"),
        _provenance(
            execution_provenance=replace(
                ExecutionProvenance.reference(),
                selected_path="compiled",
                kernel_version="kernel-b",
            )
        ),
    )

    assert baseline.portable_reuse is True
    assert len({item.build_identity for item in (baseline, *variants)}) == 5


def test_dirty_source_is_explicit_and_not_portable():
    result = _provenance(source_status="dirty", source_tree_identity="tree-dirty")

    assert result.source_status == "dirty"
    assert result.portable_reuse is False
    assert "dirty" in " ".join(result.limitations)


def test_unavailable_inputs_are_preserved_as_explicit_non_portable_identity():
    result = _provenance(
        source_revision=None,
        source_status="unavailable",
        source_tree_identity=None,
        dependency_lock_identity=None,
        execution_provenance=None,
    )

    assert result.source_revision is None
    assert result.dependency_lock_identity is None
    assert result.execution_identity is None
    assert result.portable_reuse is False
    assert result.limitations


def test_trial_cache_key_changes_with_execution_identity_even_when_economics_do_not():
    reference = _provenance()
    compiled = _provenance(
        execution_provenance=replace(
            ExecutionProvenance.reference(),
            selected_path="compiled",
            kernel_version="kernel-b",
        )
    )

    def key(provenance):
        return trial_cache_identity(
            dataset_identity="dataset",
            range_identity="range",
            benchmark_identity="benchmark",
            configuration_identity="configuration",
            engine_configuration_identity="engine-configuration",
            engine_identity="engine-a",
            build_identity=provenance.build_identity,
            evidence_schema_identity=provenance.evidence_schema_identity,
            execution_identity=provenance.execution_identity,
        )

    assert key(reference) != key(compiled)


def test_search_plan_binds_every_trial_to_the_admitted_build_and_execution():
    project, selection, configuration, benchmark = _inputs()
    preview, trials = build_search_plan(
        project,
        selection,
        configuration,
        benchmark,
        ResearchSearchRequest(
            expected_revision=project.revision,
            execution_mode="parameter_search",
            domains=[ResearchSearchDomain(path="grid.levels", values=[8, 12])],
            trial_budget=2,
        ),
    )

    assert preview.build_provenance is not None
    assert all(
        trial.planned_build_identity == preview.build_provenance.build_identity
        and trial.planned_execution_identity
        == preview.build_provenance.execution_identity
        and trial.trial_cache_key
        for trial in trials
    )
