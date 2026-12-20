"""FastAPI adapters for the safe Research API error catalogue."""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException

from backend.research_error_catalog import (
    research_api_error_detail,
    research_api_error_status,
)
from backend.schemas import ResearchApiErrorCode, ResearchApiErrorResponse


def research_api_http_error(code: ResearchApiErrorCode) -> HTTPException:
    detail = research_api_error_detail(code)
    return HTTPException(
        status_code=research_api_error_status(code),
        detail=detail.model_dump(mode="json"),
    )


def research_api_error_responses(*status_codes: int) -> dict[int | str, dict[str, Any]]:
    return {
        status_code: {
            "model": ResearchApiErrorResponse,
            "description": "Stable, safe Research API error with recovery guidance.",
        }
        for status_code in status_codes
    }
