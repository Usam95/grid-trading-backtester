"""Keep long campaign diagnostics from holding rollback-journal reader locks."""

from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import time


@contextmanager
def maintenance_source(database: Path) -> Iterator[Path]:
    """Use a private online copy for DELETE and native snapshots for WAL."""
    database = database.resolve()
    with TemporaryDirectory(prefix=".maintenance-", dir=database.parent) as scratch:
        path = Path(scratch) / "snapshot.sqlite3"
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as source:
            mode = source.execute("PRAGMA journal_mode").fetchone()[0]
            if mode == "wal":
                path = database
            else:
                size = source.execute("PRAGMA page_size").fetchone()[0]
                deadline = time.monotonic() + 30

                def progress(status: int, remaining: int, total: int) -> None:
                    if total * size > 256 * 1024**2:
                        raise ValueError("maintenance snapshot exceeds 256 MiB")
                    if time.monotonic() >= deadline:
                        raise TimeoutError("maintenance snapshot exceeded its work budget")

                # No surrounding BEGIN. SQLite can release its source lock
                # between copy steps and restart if another writer commits.
                with closing(sqlite3.connect(path)) as destination:
                    source.backup(destination, pages=128, progress=progress)
        yield path
