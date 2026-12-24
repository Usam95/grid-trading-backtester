"""Assemble and verify a credential-free replay directory from sealed campaign outputs."""

import argparse
from contextlib import closing
from datetime import datetime, timedelta
from decimal import Decimal, Inexact, localcontext
import hashlib
import json
from pathlib import Path
import re
import shutil
import sqlite3

from gridlab.runtime.campaign_capture import _validate_private_payload
from gridlab.runtime.capture_watermarks import _digest, verify_watermarks
from gridlab.runtime.hourly_capture import MAX_MANIFEST_BYTES, SCHEMA, verified_lines
from gridlab.runtime.paired_capture import verify_capture
from gridlab.runtime.paired_replay_codec import decode_payload

VERSION = "gridlab-replay-bundle/v1"
LIMIT = 64 * 1024**3
_HASH = re.compile(r"sha256:[a-f0-9]{64}")
_SECRET = re.compile(
    rb'(?i)(?:api[_-]?key|api[_-]?secret|private[_-]?key|password|signature|listen[_-]?key|'
    rb'authorization|access[_-]?token|refresh[_-]?token|wire_parameters|client_secret|secret)'
    rb'(?:\\*")?\s*[:=]|bearer\s+|-----BEGIN [A-Z ]*PRIVATE KEY'
)


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate replay field")
    return result


def _load(raw):
    if _SECRET.search(raw):
        raise ValueError("forbidden material in replay evidence")
    obj = json.loads(raw, object_pairs_hook=_unique)
    json.dumps(obj, allow_nan=False)
    return obj


def _read(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_MANIFEST_BYTES:
        raise ValueError("invalid replay metadata file")
    return _load(path.read_bytes())


def _hash(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def _write(path, obj):
    data = json.dumps(obj, allow_nan=False, sort_keys=True, separators=(",", ":")).encode()
    if len(data) > MAX_MANIFEST_BYTES or _SECRET.search(data):
        raise ValueError("unsafe or excessive replay manifest")
    with path.open("xb") as file:
        file.write(data)


def _files(root):
    inventory = {}
    total = 0

    def visit(directory):
        nonlocal total
        for path in directory.iterdir():
            if path.is_symlink() or path.is_junction():
                raise ValueError("linked replay artifact")
            if path.is_dir():
                if directory != root:
                    raise ValueError("unexpected nested replay directory")
                visit(path)
            elif path != root / "bundle.json":
                if not path.is_file() or len(inventory) >= 100_000:
                    raise ValueError("invalid replay artifact")
                size = path.stat().st_size
                total += size
                if total > LIMIT:
                    raise ValueError("replay storage budget exceeded")
                inventory[path.relative_to(root).as_posix()] = [size, _hash(path)]
    visit(root)
    return inventory


def _streams(symbols, paper):
    yield "opening"
    yield from sorted(symbols)
    if paper:
        for symbol in sorted(symbols):
            yield "ingress-" + symbol
    else:
        yield from ("settlements", "strategy-inputs", "private-observations")


def _copy_stream(source, target, remaining):
    if source.is_symlink() or source.is_junction():
        raise ValueError("linked campaign stream")
    meta = _read(source / "segments.json")
    if meta["schema"] != SCHEMA or meta["complete"] is not True:
        raise ValueError("sealed v2 stream required")
    target.mkdir(mode=0o700)
    for name in ["segments.json", *(part["name"] for part in meta["parts"])]:
        if name != "segments.json" and not re.fullmatch(r"[0-9]{8}T[0-9]{2}-[0-9]{6}\.jsonl\.gz", name):
            raise ValueError("invalid segment name")
        src = source / name
        if src.is_symlink() or not src.is_file():
            raise ValueError("missing or linked segment")
        remaining -= src.stat().st_size
        if remaining < 0:
            raise ValueError("replay staging budget exceeded")
        with src.open("rb") as inp, (target / name).open("xb") as out:
            shutil.copyfileobj(inp, out, length=1024**2)
    return remaining


def _check_stream(path, kind=None):
    count = 0
    gaps = set()
    generations = {}
    for count, raw in enumerate(verified_lines(path), 1):
        if _SECRET.search(raw):
            raise ValueError("forbidden material in replay stream")
        if kind is None:
            continue
        row = _load(raw)
        if type(row["position"]) is not int or row["position"] != count:
            raise ValueError("replay sequence mismatch")
        if kind == "strategy":
            if row["kind"] == "source_open":
                body = decode_payload("source_open", row["payload"])
                generations.setdefault(row["symbol"], set()).add(body["generation"]["source_identity"])
            continue
        if kind == "private":
            _validate_private_payload(row)
            if row["kind"] in ("gap", "overlap"):
                gap = row["payload"]["gap_id"]
                if row["kind"] == "gap":
                    if gap in gaps:
                        raise ValueError("duplicate private gap")
                    gaps.add(gap)
                elif gap not in gaps:
                    raise ValueError("unmatched private overlap")
                else:
                    gaps.remove(gap)
                continue
            if row["kind"] != "testnet_private_observation":
                raise ValueError("unexpected private input")
        elif row["kind"] != kind or datetime.fromisoformat(row["recorded_at"]).utcoffset() != timedelta(0):
            raise ValueError("journal origin or timestamp mismatch")
        decode_payload(row["kind"], row["payload"])
    return count, gaps, generations


def _paper_source(runtime, terminal):
    path = runtime / "grants.sqlite3"
    if path.is_symlink():
        raise ValueError("linked grants database")
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        (preview, source, build, capital, remainder, phase), = db.execute(
            "SELECT digest,source,build,capital,unallocated,phase FROM campaign"
        )
        grants = db.execute("SELECT symbol,grid_id,amount,run_id,stopped FROM grants LIMIT 6").fetchall()
    if phase != "stopped" or preview != terminal["preview_digest"] or not 1 <= len(grants) <= 5:
        raise ValueError("campaign is not frozen against its preview")
    if any(stopped != 1 for *_, stopped in grants):
        raise ValueError("active Paper grant")
    return {"build": build, "source": source, "capital": capital, "unallocated": remainder,
            "grants": {s: [gid, amount, run] for s, gid, amount, run, _ in grants}}


def _symbols(opening):
    symbols = opening["symbols"]
    if len(symbols) not in (1, 2, 5) or any(not re.fullmatch("[A-Z0-9]{1,20}", s) for s in symbols):
        raise ValueError("invalid replay symbols")
    return symbols


def _journals(terminal, paper):
    return terminal["journals"] if paper else {"settlements": terminal}


def _outcome_name(key):
    return "outcomes-" + key + ".json"


def build_bundle(source: Path, destination: Path, *, origin="production_public",
                 database=None, build=None, experiment=None, budget_bytes=LIMIT):
    """Build from a stopped run. A failed stage has no publishable bundle.json."""
    from gridlab.runtime.replay_opening import restore_opening
    from gridlab.runtime.replay_outcomes import export_outcomes

    if origin not in ("production_public", "testnet") or not 0 < budget_bytes <= LIMIT:
        raise ValueError("invalid origin or replay budget")
    paper = origin == "production_public"
    runtime = source / "runtime" if paper else source
    if runtime.is_symlink() or runtime.is_junction() or source.is_symlink():
        raise ValueError("linked runtime")
    terminal = _read(runtime / "terminal.json")
    opening = restore_opening(runtime / "opening", origin)
    symbols = _symbols(opening)
    authority = _paper_source(runtime, terminal) if paper else {"build": build}
    if not _HASH.fullmatch(authority["build"] or ""):
        raise ValueError("require the release build digest")
    journals = _journals(terminal, paper)
    if paper and set(journals) != set(symbols):
        raise ValueError("inconsistent terminal grid set")
    if not paper and database is None:
        raise ValueError("require the Testnet campaign journal")
    destination.mkdir(mode=0o700, exist_ok=False)
    remaining = budget_bytes
    for name in _streams(symbols, paper):
        path = source / name
        if name == "opening":
            path = runtime / name
        elif name.startswith("ingress-"):
            path = runtime / "ingress" / name[8:]
            if path.parent.is_symlink() or path.parent.is_junction():
                raise ValueError("linked ingress")
        remaining = _copy_stream(path, destination / name, remaining)
    for key, entry in journals.items():
        db = runtime / (key + ".sqlite3") if paper else database
        if db.is_symlink():
            raise ValueError("linked journal")
        control = runtime / "grants.sqlite3" if paper else None
        mark = entry["watermark"]
        verify_watermarks(db, mark, control_path=control)
        export_outcomes(db, destination / _outcome_name(key), origin=origin, watermark=mark)
        verify_watermarks(db, mark, control_path=control)
    manifest = {"schema": VERSION, "origin": origin, "authority": authority,
                "experiment": experiment, "campaign_id": opening["campaign_id"],
                "terminal": terminal, "files": _files(destination)}
    report = _validate(destination, manifest)
    manifest["identity"] = report["identity"]
    if sum(info[0] for info in manifest["files"].values()) + len(json.dumps(manifest)) > budget_bytes:
        raise ValueError("replay bundle exceeds budget")
    _write(destination / "bundle.json", manifest)
    return report

def _validate(root, manifest):
    from gridlab.runtime.replay_opening import restore_opening
    from gridlab.runtime.replay_outcomes import verify_outcomes

    origin = manifest["origin"]
    if origin not in ("production_public", "testnet") or manifest["schema"] != VERSION:
        raise ValueError("invalid replay schema or origin")
    paper = origin == "production_public"
    authority = manifest["authority"]
    if not _HASH.fullmatch(authority["build"]):
        raise ValueError("invalid build identity")
    opening = restore_opening(root / "opening", origin)
    if opening["campaign_id"] != manifest["campaign_id"]:
        raise ValueError("opening campaign mismatch")
    symbols = _symbols(opening)
    terminal = manifest["terminal"]
    journals = _journals(terminal, paper)
    names = set(_streams(symbols, paper))
    allowed = names | {_outcome_name(key) for key in journals}
    if {p.name for p in root.iterdir()} - {"bundle.json"} != allowed:
        raise ValueError("unexpected bundle inventory")
    for name in names:
        directory = root / name
        meta = _read(directory / "segments.json")
        if (meta["schema"] != SCHEMA or meta["complete"] is not True
                or {p.name for p in directory.iterdir()} != {"segments.json", *(x["name"] for x in meta["parts"])}):
            raise ValueError("unexpected stream inventory")
    if paper and (set(journals) != set(symbols) or set(authority["grants"]) != set(symbols)
                  or terminal["preview_digest"] != opening["preview_identity"]):
        raise ValueError("terminal opening mismatch")
    experiment = manifest["experiment"]
    if experiment is not None:
        from gridlab.runtime.paired_experiment import manifest_identity
        manifest_identity(experiment)
        run = experiment["runs"]["ENGINEERING_PAPER" if paper else "TESTNET"]
        if run["build_digest"] != authority["build"] or {g["symbol"] for g in run["grids"]} != set(symbols):
            raise ValueError("paired run build or symbols mismatch")
        for grid in run["grids"]:
            state = symbols[grid["symbol"]]
            if grid["market_generation_id"] != state["generation_id"] or grid["grid_id"] != state["grid_id"]:
                raise ValueError("experiment generation or grid mismatch")
    outcomes = {}
    issues = set()
    for key, entry in journals.items():
        mark = entry["watermark"]
        if (mark["identity"] != _digest({k: v for k, v in mark.items() if k != "identity"})
                or mark["mode"] != ("paper" if paper else "testnet") or mark["complete"] is not True
                or not mark["terminal_boundary_observed"] or mark["issues"]):
            raise ValueError("unverified journal watermark")
        if paper:
            state = symbols[key]
            grid, amount, run_id = authority["grants"][key]
            if (grid != state["grid_id"] or run_id != mark["campaign_id"]
                    or mark["generation_id"] != state["generation_id"]
                    or state.get("run_id") not in (None, run_id)):
                raise ValueError("Paper opening generation or run mismatch")
            opening_quote = [item["quantity"] for item in state["initial_holdings"]
                             if item["asset"] == "USDT" and item["account"] == "available"]
            if Decimal(amount) <= 0 or len(opening_quote) != 1 or Decimal(opening_quote[0]) != Decimal(amount):
                raise ValueError("invalid grid grant")
        elif (mark["campaign_id"] != opening["campaign_id"]
              or mark["generation_id"] != opening["account_generation_id"]):
            raise ValueError("Testnet campaign generation mismatch")
        path = root / ("ingress-" + key if paper else key)
        count, _, _ = _check_stream(path, "runtime_ingress" if paper else "testnet_settlement_input")
        table = "runtime_journal" if paper else "testnet_campaign_executions"
        if (entry["segments_sha256"] != _hash(path / "segments.json")
                or not count == entry["rows"] == mark["tables"][table]["rows"]):
            raise ValueError("terminal journal rows differ from source")
        outcome_path = root / _outcome_name(key)
        with outcome_path.open("rb") as file:
            for line in file:
                if _SECRET.search(line):
                    raise ValueError("forbidden material in outcome evidence")
        result = verify_outcomes(outcome_path, origin=origin, watermark=mark)
        if result["counts"]["journal_rows" if paper else "execution_rows"] != count:
            raise ValueError("outcome journal count mismatch")
        outcomes[key] = result
        issues.update(result.get("issues", []))
    strategy = {}
    if paper:
        with localcontext() as ctx:
            ctx.traps[Inexact] = True
            remainder = Decimal(authority["unallocated"])
            if remainder < 0 or sum(Decimal(g[1]) for g in authority["grants"].values()) + remainder != Decimal(authority["capital"]):
                raise ValueError("opening grants do not reconcile")
            totals = {"USDT": remainder}
            for result in outcomes.values():
                for asset, amount in result["holdings"].items():
                    totals[asset] = totals.get(asset, Decimal(0)) + Decimal(amount)
            holdings = terminal["holdings"]
            if {k: v for k, v in totals.items() if v or k == "USDT"} != {k: Decimal(v) for k, v in holdings.items()}:
                raise ValueError("terminal holdings do not reconcile")
    else:
        from gridlab.runtime.strategy_capture_check import verify_strategy_inputs
        holdings = outcomes["settlements"]["holdings"]
        _, gaps, _ = _check_stream(root / "private-observations", "private")
        if gaps:
            issues.add("unresolved private gap")
        _, _, generations = _check_stream(root / "strategy-inputs", "strategy")
        strategy = verify_strategy_inputs(root / "strategy-inputs", tuple(symbols))["symbols"]
        for s, state in symbols.items():
            if state["generation_id"] not in generations.get(s, set()):
                raise ValueError("consumed Testnet generation differs from opening")
    details = {}
    for symbol, state in symbols.items():
        path = root / symbol
        _check_stream(path)
        # Testnet's full market recorder is independent from its consumed input pump.
        report = verify_capture(path, manifest=experiment if paper else None)
        if report["origin"] != origin or report["symbol"] != symbol:
            raise ValueError("public recording origin or symbol mismatch")
        intervals = report["intervals"]
        generations = intervals["generations"]
        if not generations or (paper and generations[0]["generation"] != state["generation_id"]):
            raise ValueError("market generation mismatch")
        if paper and experiment is not None and not report["binding"]:
            raise ValueError("paired Paper stream missing binding")
        excluded = set(report["issues"]) | issues | set(strategy.get(symbol, {}).get("issues", []))
        if intervals["generation_count"] != 1 or generations[0]["close"] is None:
            excluded.add("unproven market boundaries")
        details[symbol] = {
            "generation_id": state["generation_id"], "grid_id": state["grid_id"],
            "counts": report["counts"], "issues": sorted(excluded),
            "intervals": intervals, "usable_intervals": [] if excluded else generations,
        }
    return {"identity": _digest(manifest), "origin": origin, "campaign_id": manifest["campaign_id"],
            "experiment_id": experiment["experiment_id"] if experiment else None,
            "build": authority["build"], "symbols": details, "holdings": holdings,
            "outcomes": outcomes, "complete": all(not v["issues"] for v in details.values())}


def inspect_bundle(root: Path, *, expected=None):
    if root.is_symlink() or root.is_junction():
        raise ValueError("linked replay directory")
    manifest = _read(root / "bundle.json")
    if set(manifest) != {"identity", "schema", "origin", "authority", "experiment",
                         "campaign_id", "terminal", "files"}:
        raise ValueError("invalid bundle fields")
    identity = manifest.pop("identity")
    if identity != _digest(manifest) or (expected is not None and identity != expected):
        raise ValueError("bundle identity mismatch")
    if _files(root) != manifest["files"]:
        raise ValueError("bundle inventory or digest mismatch")
    return _validate(root, manifest)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    pack = commands.add_parser("build")
    pack.add_argument("source", type=Path)
    pack.add_argument("directory", type=Path)
    pack.add_argument("--origin", choices=("production_public", "testnet"), required=True)
    pack.add_argument("--database", type=Path)
    pack.add_argument("--build")
    pack.add_argument("--experiment", type=Path)
    check = commands.add_parser("inspect")
    check.add_argument("directory", type=Path)
    check.add_argument("--expected")
    for action in ("publish", "download"):
        cmd = commands.add_parser(action)
        cmd.add_argument("directory", type=Path)
        cmd.add_argument("store", type=Path)
        if action == "download":
            cmd.add_argument("identity")
        cmd.add_argument("--budget-bytes", type=int, required=True)
    pack.add_argument("--budget-bytes", type=int, required=True)
    args = parser.parse_args()
    if args.action == "build":
        report = build_bundle(args.source, args.directory, origin=args.origin, database=args.database,
                              build=args.build, experiment=_read(args.experiment) if args.experiment else None,
                              budget_bytes=args.budget_bytes)
    elif args.action == "inspect":
        report = inspect_bundle(args.directory, expected=args.expected)
    else:
        from gridlab.runtime.replay_storage import download, publish
        if args.action == "publish":
            report = {"storage_identity": publish(args.directory, args.store,
                      budget_bytes=args.budget_bytes, validate=inspect_bundle)}
        else:
            download(args.store, args.identity, args.directory,
                     budget_bytes=args.budget_bytes, validate=inspect_bundle)
            report = {"downloaded": args.identity}
    print(json.dumps(report, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
