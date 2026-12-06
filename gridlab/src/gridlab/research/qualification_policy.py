"""Versioned identities for candidate qualification claims."""

QUALIFICATION_POLICY_ID = "candidate-qualification-policy/v1"
QUALIFICATION_TRACKS = frozenset(
    {"symbol_specific", "cross_symbol_generalization"}
)
DEFAULT_QUALIFICATION_TRACK = "symbol_specific"
