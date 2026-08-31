"""Research tooling: grid search, walk-forward (OOS), Monte Carlo robustness."""
from gridlab.research.grid_search import grid_search, ParamSpace
from gridlab.research.holdout_package import (
    HoldoutBundle,
    HoldoutConsumptionRegistry,
    HoldoutFreeze,
    HoldoutPathResult,
    PaperCandidatePackage,
    SQLiteHoldoutPackageStore,
    admit_package,
    evaluate_holdout,
    expose_holdout,
    prepare_package,
    seal_package,
    transfer_package,
)
from gridlab.research.walk_forward import walk_forward
from gridlab.research.monte_carlo import monte_carlo
from gridlab.research.transition_posture import (
    COMPACTION_SCHEMA_VERSION,
    CompactedTransitionPostureEvidence,
    compact_transition_posture_evidence,
    posture_at_bar,
    reference_posture_at_bar,
)

__all__ = [
    "HoldoutBundle",
    "HoldoutConsumptionRegistry",
    "HoldoutFreeze",
    "HoldoutPathResult",
    "PaperCandidatePackage",
    "ParamSpace",
    "SQLiteHoldoutPackageStore",
    "admit_package",
    "evaluate_holdout",
    "expose_holdout",
    "grid_search",
    "monte_carlo",
    "prepare_package",
    "seal_package",
    "transfer_package",
    "walk_forward",
    "COMPACTION_SCHEMA_VERSION",
    "CompactedTransitionPostureEvidence",
    "compact_transition_posture_evidence",
    "posture_at_bar",
    "reference_posture_at_bar",
]
