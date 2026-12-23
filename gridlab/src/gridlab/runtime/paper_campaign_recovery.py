"""Offline Paper recovery. Neither credentials nor a connection to a venue are used."""

from contextlib import ExitStack, contextmanager
import os
import time

from gridlab.runtime.paper_campaign_runtime import recover_grid_runtime
from gridlab.runtime.paper_campaign_session import PaperRuntimeSession


@contextmanager
def writer_lease(directory, name):
    """The OS releases the lock even after abrupt process termination."""
    lock = directory / (name + ".writer")
    if lock.is_symlink():
        raise ValueError("linked Paper lease")
    with lock.open("a+b") as handle:
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError("Paper writer still active") from exc
        yield


def recover_stopped_campaign(directory, *, expected_digest, source_identity, build_identity, clock):
    from gridlab.runtime.paper_campaign_checkpoint import read_preview

    preview = read_preview(directory / "preview.json", expected_digest)
    session = PaperRuntimeSession(directory, preview, clock=time.monotonic)
    session._binding = (
        expected_digest,
        source_identity,
        build_identity,
        str(preview.preflight.capital),
        str(preview.preflight.unallocated),
    )
    with ExitStack() as locks:
        locks.enter_context(writer_lease(directory, "coordinator"))
        for symbol in sorted(session.stops):
            locks.enter_context(writer_lease(directory, symbol))
        with session._transaction() as db:
            if db.execute("SELECT phase FROM campaign").fetchone()[0] not in ("ready", "stopped"):
                raise ValueError("incomplete Paper opening")
            rows = db.execute("SELECT symbol,grid_id,amount,run_id FROM grants").fetchall()
            if {s: (grid, amount) for s, grid, amount, _ in rows} != session._grants:
                raise ValueError("Paper recovery grants differ from preview")
            session._run_ids = {s: run for s, _, _, run in rows}
        session.stop(reason="frozen_recovery")
        for symbol, run in session._run_ids.items():
            path = directory / (symbol + ".sqlite3")
            if path.is_symlink():
                raise ValueError("linked Paper journal")
            grid = recover_grid_runtime(
                path,
                preview=preview,
                symbol=symbol,
                source_identity=source_identity,
                build_identity=build_identity,
                recovered_at=clock(),
            )
            if grid.seed.run_id != run:
                raise ValueError("Paper recovery run binding mismatch")
            session.runtimes[symbol] = grid
        return session.reconcile_stop(clock)
