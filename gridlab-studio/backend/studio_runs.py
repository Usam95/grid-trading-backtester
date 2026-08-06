"""Durable repository for typed Studio backtest resources."""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from types import TracebackType
from typing import Any

from backend.schemas import (
    ArchiveSyncJob,
    GridLabRunJob,
    ExperimentsJob,
    PanelRobustnessJob,
    ResearchJob,
    StudioBacktestRun,
)


DEFAULT_DATABASE = Path(__file__).resolve().parent.parent / ".studio" / "studio.sqlite3"


class SqliteStudioRunStore:
    """Small durable store owned by the local research service, not the browser."""

    def __init__(self, database: Path) -> None:
        self.database = database
        database.parent.mkdir(parents=True, exist_ok=True)
        # FastAPI may enter and exit a sync generator dependency on different
        # worker threads; this connection is still request-scoped.
        self._connection = sqlite3.connect(database, check_same_thread=False)
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS studio_backtest_runs (
                run_id TEXT PRIMARY KEY,
                created_at TEXT NOT NULL,
                payload_json TEXT NOT NULL
            )
            """
        )
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS studio_archive_sync_jobs (
                job_id TEXT PRIMARY KEY,
                updated_at TEXT NOT NULL,
                payload_json TEXT NOT NULL
            )
            """
        )
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS studio_research_jobs (
                job_id TEXT PRIMARY KEY,
                updated_at TEXT NOT NULL,
                payload_json TEXT NOT NULL
            )
            """
        )
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS studio_experiments_jobs (
                job_id TEXT PRIMARY KEY,
                updated_at TEXT NOT NULL,
                status TEXT NOT NULL,
                run_kind TEXT NOT NULL,
                cache_key TEXT NOT NULL,
                payload_json TEXT NOT NULL
            )
            """
        )
        self._connection.execute(
            """
            CREATE INDEX IF NOT EXISTS studio_experiments_jobs_cache_idx
            ON studio_experiments_jobs (cache_key, updated_at DESC)
            """
        )
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS studio_panel_robustness_jobs (
                job_id TEXT PRIMARY KEY,
                updated_at TEXT NOT NULL,
                status TEXT NOT NULL,
                cache_key TEXT NOT NULL,
                payload_json TEXT NOT NULL
            )
            """
        )
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS studio_gridlab_run_jobs (
                job_id TEXT PRIMARY KEY,
                updated_at TEXT NOT NULL,
                status TEXT NOT NULL,
                cache_key TEXT NOT NULL,
                payload_json TEXT NOT NULL
            )
            """
        )
        self._connection.execute(
            """
            CREATE INDEX IF NOT EXISTS studio_gridlab_run_jobs_cache_idx
            ON studio_gridlab_run_jobs (cache_key, updated_at DESC)
            """
        )
        self._connection.execute(
            """
            CREATE INDEX IF NOT EXISTS studio_panel_robustness_jobs_cache_idx
            ON studio_panel_robustness_jobs (cache_key, updated_at DESC)
            """
        )
        self._connection.commit()

    def save(self, run: StudioBacktestRun) -> None:
        self._connection.execute(
            "INSERT OR REPLACE INTO studio_backtest_runs VALUES (?, ?, ?)",
            (run.id, run.created_at.isoformat(), run.model_dump_json()),
        )
        self._connection.commit()

    def get(self, run_id: str) -> StudioBacktestRun | None:
        row = self._connection.execute(
            "SELECT payload_json FROM studio_backtest_runs WHERE run_id = ?",
            (run_id,),
        ).fetchone()
        if row is None:
            return None
        return StudioBacktestRun.model_validate(json.loads(row[0]))

    def save_job(self, job: ResearchJob) -> None:
        self._connection.execute(
            "INSERT OR REPLACE INTO studio_research_jobs VALUES (?, ?, ?)",
            (job.id, job.updated_at.isoformat(), job.model_dump_json()),
        )
        self._connection.commit()

    def get_job(self, job_id: str) -> ResearchJob | None:
        row = self._connection.execute(
            "SELECT payload_json FROM studio_research_jobs WHERE job_id = ?", (job_id,)
        ).fetchone()
        return None if row is None else ResearchJob.model_validate(json.loads(row[0]))

    def list_jobs(self) -> list[ResearchJob]:
        rows = self._connection.execute(
            "SELECT payload_json FROM studio_research_jobs ORDER BY updated_at DESC"
        ).fetchall()
        return [ResearchJob.model_validate(json.loads(row[0])) for row in rows]

    def save_experiments_job(self, job: ExperimentsJob) -> None:
        self._connection.execute(
            "INSERT OR REPLACE INTO studio_experiments_jobs VALUES (?, ?, ?, ?, ?, ?)",
            (
                job.id,
                job.updated_at.isoformat(),
                job.status,
                job.run_kind,
                job.identity.cache_key,
                job.model_dump_json(),
            ),
        )
        self._connection.commit()

    def get_experiments_job(self, job_id: str) -> ExperimentsJob | None:
        row = self._connection.execute(
            "SELECT payload_json FROM studio_experiments_jobs WHERE job_id = ?",
            (job_id,),
        ).fetchone()
        return (
            None if row is None else ExperimentsJob.model_validate(json.loads(row[0]))
        )

    def list_experiments_jobs(self) -> list[ExperimentsJob]:
        rows = self._connection.execute(
            "SELECT payload_json FROM studio_experiments_jobs ORDER BY updated_at DESC"
        ).fetchall()
        return [ExperimentsJob.model_validate(json.loads(row[0])) for row in rows]

    def latest_experiments_job_by_cache_key(
        self, cache_key: str
    ) -> ExperimentsJob | None:
        row = self._connection.execute(
            """
            SELECT payload_json
            FROM studio_experiments_jobs
            WHERE cache_key = ?
            ORDER BY updated_at DESC
            LIMIT 1
            """,
            (cache_key,),
        ).fetchone()
        return (
            None if row is None else ExperimentsJob.model_validate(json.loads(row[0]))
        )

    def save_panel_robustness_job(self, job: PanelRobustnessJob) -> None:
        self._connection.execute(
            "INSERT OR REPLACE INTO studio_panel_robustness_jobs VALUES (?, ?, ?, ?, ?)",
            (
                job.id,
                job.updated_at.isoformat(),
                job.status,
                job.identity.cache_key,
                job.model_dump_json(),
            ),
        )
        self._connection.commit()

    def get_panel_robustness_job(self, job_id: str) -> PanelRobustnessJob | None:
        row = self._connection.execute(
            "SELECT payload_json FROM studio_panel_robustness_jobs WHERE job_id = ?",
            (job_id,),
        ).fetchone()
        return (
            None
            if row is None
            else PanelRobustnessJob.model_validate(json.loads(row[0]))
        )

    def list_panel_robustness_jobs(self) -> list[PanelRobustnessJob]:
        rows = self._connection.execute(
            "SELECT payload_json FROM studio_panel_robustness_jobs ORDER BY updated_at DESC"
        ).fetchall()
        return [PanelRobustnessJob.model_validate(json.loads(row[0])) for row in rows]

    def latest_panel_robustness_job_by_cache_key(
        self, cache_key: str
    ) -> PanelRobustnessJob | None:
        row = self._connection.execute(
            """
            SELECT payload_json
            FROM studio_panel_robustness_jobs
            WHERE cache_key = ?
            ORDER BY updated_at DESC
            LIMIT 1
            """,
            (cache_key,),
        ).fetchone()
        return (
            None
            if row is None
            else PanelRobustnessJob.model_validate(json.loads(row[0]))
        )

    def save_gridlab_run_job(self, job: GridLabRunJob) -> None:
        self._connection.execute(
            "INSERT OR REPLACE INTO studio_gridlab_run_jobs VALUES (?, ?, ?, ?, ?)",
            (
                job.id,
                job.updated_at.isoformat(),
                job.status,
                job.identity.cache_key,
                job.model_dump_json(),
            ),
        )
        self._connection.commit()

    def get_gridlab_run_job(self, job_id: str) -> GridLabRunJob | None:
        row = self._connection.execute(
            "SELECT payload_json FROM studio_gridlab_run_jobs WHERE job_id = ?",
            (job_id,),
        ).fetchone()
        return (
            None
            if row is None
            else GridLabRunJob.model_validate(
                _migrate_gridlab_run_job_payload(json.loads(row[0]))
            )
        )

    def list_gridlab_run_jobs(self) -> list[GridLabRunJob]:
        rows = self._connection.execute(
            "SELECT payload_json FROM studio_gridlab_run_jobs ORDER BY updated_at DESC"
        ).fetchall()
        return [
            GridLabRunJob.model_validate(
                _migrate_gridlab_run_job_payload(json.loads(row[0]))
            )
            for row in rows
        ]

    def latest_gridlab_run_job_by_cache_key(
        self, cache_key: str
    ) -> GridLabRunJob | None:
        row = self._connection.execute(
            """
            SELECT payload_json
            FROM studio_gridlab_run_jobs
            WHERE cache_key = ?
            ORDER BY updated_at DESC
            LIMIT 1
            """,
            (cache_key,),
        ).fetchone()
        return (
            None
            if row is None
            else GridLabRunJob.model_validate(
                _migrate_gridlab_run_job_payload(json.loads(row[0]))
            )
        )

    def save_archive_job(self, job: ArchiveSyncJob) -> None:
        self._connection.execute(
            "INSERT OR REPLACE INTO studio_archive_sync_jobs VALUES (?, ?, ?)",
            (job.id, job.updated_at.isoformat(), job.model_dump_json()),
        )
        self._connection.commit()

    def get_archive_job(self, job_id: str) -> ArchiveSyncJob | None:
        row = self._connection.execute(
            "SELECT payload_json FROM studio_archive_sync_jobs WHERE job_id = ?",
            (job_id,),
        ).fetchone()
        return (
            None if row is None else ArchiveSyncJob.model_validate(json.loads(row[0]))
        )

    def list_archive_jobs(self) -> list[ArchiveSyncJob]:
        rows = self._connection.execute(
            "SELECT payload_json FROM studio_archive_sync_jobs ORDER BY updated_at DESC"
        ).fetchall()
        return [ArchiveSyncJob.model_validate(json.loads(row[0])) for row in rows]

    def close(self) -> None:
        self._connection.close()

    def __enter__(self) -> SqliteStudioRunStore:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()


def studio_run_store() -> Iterator[SqliteStudioRunStore]:
    """Provide one short-lived connection to the configured local research store."""
    configured = os.environ.get("GRIDLAB_STUDIO_DATABASE")
    path = Path(configured) if configured else DEFAULT_DATABASE
    with SqliteStudioRunStore(path) as store:
        yield store


def _migrate_gridlab_run_job_payload(payload: Any) -> Any:
    if isinstance(payload, dict):
        migrated = {
            key: _migrate_gridlab_run_job_payload(value)
            for key, value in payload.items()
        }
        gates = migrated.get("gates")
        if isinstance(gates, dict):
            gate_schema_version = gates.get("schema_version")
            if gate_schema_version in {"regime-gates/v1", "regime-gates/v2"} or any(
                old_key in gates
                for old_key in (
                    "persistence_epochs",
                    "minimum_epoch_age_epochs",
                    "cooldown_epochs",
                    "material_change_frac",
                )
            ):
                gates = dict(gates)
                if "persistence_epochs" in gates:
                    gates["persistence_bars"] = gates.pop("persistence_epochs")
                if "minimum_epoch_age_epochs" in gates:
                    gates["minimum_epoch_age_bars"] = gates.pop(
                        "minimum_epoch_age_epochs"
                    )
                if "cooldown_epochs" in gates:
                    gates["cooldown_bars"] = gates.pop("cooldown_epochs")
                if "material_change_frac" in gates:
                    material_change_frac = gates.pop("material_change_frac")
                    gates.setdefault("minimum_center_shift_atr", material_change_frac)
                    gates.setdefault(
                        "minimum_range_width_change_fraction", material_change_frac
                    )
                gates.setdefault("minimum_center_shift_atr", 0.5)
                gates.setdefault("minimum_range_width_change_fraction", 0.1)
                gates["schema_version"] = "regime-gates/v3"
                migrated["gates"] = gates
        indicators = migrated.get("indicators")
        if isinstance(indicators, dict):
            indicator_schema_version = indicators.get("schema_version")
            if indicator_schema_version == "regime-indicators/v1" or any(
                old_key in indicators for old_key in ("ema_period", "ema_slope_period")
            ):
                indicators = dict(indicators)
                ema_period = indicators.pop("ema_period", None)
                ema_slope_period = indicators.pop("ema_slope_period", None)
                if "fast_ema_period" not in indicators and ema_period is not None:
                    indicators["fast_ema_period"] = ema_period
                if "slow_ema_period" not in indicators and ema_period is not None:
                    indicators["slow_ema_period"] = ema_period * 2
                if (
                    "ema_slope_lookback" not in indicators
                    and ema_slope_period is not None
                ):
                    indicators["ema_slope_lookback"] = ema_slope_period
                indicators.setdefault("rsi_trend_up_threshold", 60.0)
                indicators.setdefault("rsi_trend_down_threshold", 40.0)
                indicators.setdefault("adx_trend_enter_threshold", 25.0)
                indicators.setdefault("adx_trend_exit_threshold", 20.0)
                indicators.setdefault("high_volatility_enter_percentile", 0.8)
                indicators.setdefault("high_volatility_exit_percentile", 0.65)
                indicators.setdefault("high_volatility_atr_pct_threshold", 0.01)
                indicators["schema_version"] = "regime-indicators/v2"
                migrated["indicators"] = indicators
        regime = migrated.get("regime")
        if isinstance(regime, dict):
            regime_schema_version = regime.get("schema_version")
            if (
                regime_schema_version == "regime-adaptation-config/v1"
                or "range_lookback_bars" not in regime
            ):
                regime = dict(regime)
                regime.setdefault("range_lookback_bars", 100)
                regime["schema_version"] = "regime-adaptation-config/v2"
                migrated["regime"] = regime
        if "persistence_required" in migrated:
            migrated["persistence_bars_required"] = migrated.pop("persistence_required")
        return migrated
    if isinstance(payload, list):
        return [_migrate_gridlab_run_job_payload(item) for item in payload]
    return payload
