from __future__ import annotations

import pytest

from tools import verify_frontend


def test_fast_profile_omits_playwright_but_keeps_typed_checks() -> None:
    assert verify_frontend.select_verification_scripts("fast") == (
        "typecheck",
        "test",
        "build",
    )


def test_full_profile_preserves_the_complete_script_sequence() -> None:
    assert verify_frontend.select_verification_scripts("full") == (
        "typecheck",
        "test",
        "build",
        "test:browser",
    )


def test_profile_selection_rejects_unknown_profiles() -> None:
    with pytest.raises(ValueError, match="unknown frontend verification profile"):
        verify_frontend.select_verification_scripts("research-integrity")


def test_cli_defaults_to_full_profile() -> None:
    assert verify_frontend.parse_args([]).profile == "full"


def test_cli_accepts_fast_profile() -> None:
    assert verify_frontend.parse_args(["--profile", "fast"]).profile == "fast"
