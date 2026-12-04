"""Typed-view projection of canonical candidate gates; grants no eligibility."""

from collections.abc import Mapping

from backend.research_candidate_decision import _at, _ticket16_gate_passes
from backend.research_candidate_evidence import evaluate_gate_matrix
from gridlab.research.walk_forward import REQUIRED_HARD_GATE_MANIFEST


def candidate_gate_view(ticket16, ticket17_envelope, reasons):
    evidence = ticket16.get("evidence") if isinstance(ticket16, Mapping) else None
    evidence = evidence if isinstance(evidence, Mapping) else {}
    rows = []
    for descriptor in REQUIRED_HARD_GATE_MANIFEST:
        passed, detail = _ticket16_gate_passes(evidence, descriptor)
        value = _at(evidence, descriptor["path"])
        unavailable = value is None or not evidence
        if descriptor["check"] == "passed":
            unavailable = (
                not isinstance(value, Mapping) or type(value.get("passed")) is not bool
            )
        rows.append(
            {
                "id": "ticket16." + descriptor["name"],
                "label": "Ticket 16: " + descriptor["name"].replace("_", " "),
                "state": "passed"
                if passed
                else "unavailable"
                if unavailable
                else "failed",
                "reason": detail,
            }
        )
    artifact = (
        ticket17_envelope.get("artifact")
        if isinstance(ticket17_envelope, Mapping)
        else None
    )
    for gate in evaluate_gate_matrix(
        dict(artifact) if isinstance(artifact, Mapping) else {}
    ):
        rows.append(
            {
                "id": "ticket17." + gate.name,
                "label": "Ticket 17: " + gate.label,
                "state": (
                    {"PASSED": "passed", "FAILED": "failed", "MISSING": "unavailable"}[
                        gate.status
                    ]
                    if isinstance(artifact, Mapping) and artifact
                    else "unavailable"
                ),
                "reason": gate.reason,
            }
        )
    # Identity, provenance, DSR and source-binding blockers remain visible in
    # addition to economic gates. A displayed passing cell cannot override one.
    for index, reason in enumerate(reasons):
        unavailable = any(
            term in reason.lower()
            for term in (
                "unavailable",
                "missing",
                "incomplete",
                "unverified",
                "not proven",
                "not evaluated",
                "not completed",
                "absent",
                "not sealed",
            )
        )
        rows.append(
            {
                "id": f"candidate.prerequisite.{index}",
                "label": "Candidate prerequisite",
                "state": "unavailable" if unavailable else "failed",
                "reason": reason,
            }
        )
    return rows
