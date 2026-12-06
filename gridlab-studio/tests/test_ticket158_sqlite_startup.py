"""Regression coverage for Ticket 158's read-only SQLite startup path."""

import pytest

from backend.studio_runs import SqliteStudioRunStore


@pytest.mark.parametrize(
    ("object_type", "object_name"),
    [
        ("TABLE", "studio_ticket16_candidate_evidence_jobs"),
        ("INDEX", "studio_ticket16_candidate_jobs_scope_idx"),
        ("INDEX", "studio_ticket16_candidate_jobs_cache_idx"),
    ],
)
def test_missing_ticket16_schema_object_bootstraps_without_losing_rows(
    tmp_path, object_type: str, object_name: str
) -> None:
    database = tmp_path / "studio.sqlite3"

    with SqliteStudioRunStore(database) as store:
        store._connection.execute(
            "INSERT INTO studio_backtest_runs (run_id, created_at, payload_json) "
            "VALUES (?, ?, ?)",
            ("preserved-run", "2026-12-06T00:00:00+00:00", '{"kept":true}'),
        )
        store._connection.commit()
        migration_count = store._connection.execute(
            "SELECT COUNT(*) FROM studio_schema_migrations"
        ).fetchone()[0]
        store._connection.execute(f"DROP {object_type} {object_name}")
        store._connection.commit()

    with SqliteStudioRunStore(database) as reopened:
        schema_objects = {
            (str(row[0]), str(row[1]))
            for row in reopened._connection.execute(
                "SELECT type, name FROM sqlite_master "
                "WHERE name IN (?, ?, ?)",
                (
                    "studio_ticket16_candidate_evidence_jobs",
                    "studio_ticket16_candidate_jobs_scope_idx",
                    "studio_ticket16_candidate_jobs_cache_idx",
                ),
            ).fetchall()
        }
        preserved = reopened._connection.execute(
            "SELECT payload_json FROM studio_backtest_runs WHERE run_id = ?",
            ("preserved-run",),
        ).fetchone()
        reopened_migration_count = reopened._connection.execute(
            "SELECT COUNT(*) FROM studio_schema_migrations"
        ).fetchone()[0]

    assert schema_objects == {
        ("table", "studio_ticket16_candidate_evidence_jobs"),
        ("index", "studio_ticket16_candidate_jobs_scope_idx"),
        ("index", "studio_ticket16_candidate_jobs_cache_idx"),
    }
    assert preserved == ('{"kept":true}',)
    assert reopened_migration_count == migration_count
