"""Bounded offline burst measurement of the actual hourly public capture writer."""

import argparse
import json
import platform
import queue
import statistics
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from gridlab.canonical.events import DomainTime
from gridlab.runtime import binance_public as public
from gridlab.runtime.hourly_capture import verified_lines
from gridlab.runtime.paired_capture import capture_writer
from gridlab.runtime.paired_replay_codec import decode_payload, encode_payload

_SYMBOLS = ("BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "XRPUSDT")
_AT = DomainTime(datetime(2026, 12, 23, 12, tzinfo=timezone.utc))
_MS = 1798027200000
_QUEUE_SIZE = 128


def _event(symbol, number):
    config = public.BinancePublicMarketDataConfig(
        symbol=symbol, raw_trade_stream_enabled=True,
        market_data_environment=public.BinancePublicMarketDataEnvironment.PRODUCTION_PUBLIC,
    )
    raw = json.dumps({"stream": symbol.lower() + "@trade", "data": {
        "e": "trade", "E": _MS + number, "s": symbol, "t": number,
        "p": "10.0000", "q": f"{number}.00", "T": _MS + number, "m": number % 2 == 0,
    }}, separators=(",", ":"))
    event = public.normalize_binance_public_message(
        raw, config=config, received_time=_AT, generation_identity="burst:" + symbol,
    )
    if event is None:
        raise ValueError("synthetic event rejected")
    return event


def run_probe(*, symbol_count=5, records_per_symbol=256):
    """Measure synthetic interleaved writes, including queue wait and gzip buffering."""
    if type(symbol_count) is not int or not 1 <= symbol_count <= len(_SYMBOLS):
        raise ValueError("symbol count must be between 1 and 5")
    if type(records_per_symbol) is not int or not 1 <= records_per_symbol <= 4096:
        raise ValueError("records per symbol must be between 1 and 4096")
    symbols = _SYMBOLS[:symbol_count]
    queues = {symbol: queue.Queue(_QUEUE_SIZE) for symbol in symbols}
    ready = {symbol: threading.Event() for symbol in symbols}
    stop, failed = threading.Event(), threading.Event()
    lags = {symbol: [] for symbol in symbols}
    with tempfile.TemporaryDirectory(prefix="gridlab-capture-burst-") as directory:
        root = Path(directory)

        def writer(symbol):
            try:
                with capture_writer(root / symbol,
                                    public.BinancePublicMarketDataEnvironment.PRODUCTION_PUBLIC,
                                    symbol, hourly=True, utc_clock=lambda: _AT.value) as write:
                    ready[symbol].set()
                    while not stop.is_set() or not queues[symbol].empty():
                        try:
                            started, event = queues[symbol].get(timeout=0.05)
                        except queue.Empty:
                            continue
                        write(event)
                        lags[symbol].append((time.perf_counter_ns() - started) / 1_000_000)
            except BaseException:
                failed.set()
                raise
            finally:
                ready[symbol].set()

        with ThreadPoolExecutor(max_workers=symbol_count) as pool:
            futures = [pool.submit(writer, symbol) for symbol in symbols]
            try:
                for signal in ready.values():
                    if not signal.wait(30):
                        raise TimeoutError("capture writer startup timed out")
                started = time.perf_counter()
                for number in range(1, records_per_symbol + 1):
                    for symbol in symbols:
                        event = _event(symbol, number)
                        enqueued = time.perf_counter_ns()
                        while True:
                            if failed.is_set():
                                raise RuntimeError("capture writer failed")
                            try:
                                queues[symbol].put((enqueued, event), timeout=0.1)
                                break
                            except queue.Full:
                                pass
            finally:
                stop.set()
            for future in futures:
                future.result()
            elapsed = time.perf_counter() - started

        raw_bytes = gzip_bytes = sealed_bytes = 0
        counts = {}
        for symbol in symbols:
            lines = iter(verified_lines(root / symbol))
            header = json.loads(next(lines))
            if header != {"schema": "paired-public-capture/v1", "origin": "production_public",
                           "symbol": symbol}:
                raise ValueError("capture header mismatch")
            count = 0
            for line in lines:
                row = json.loads(line)
                if "end_position" in row:
                    if row["end_position"] != count:
                        raise ValueError("capture trailer mismatch")
                    break
                count += 1
                expected = encode_payload("public_market", _event(symbol, count))
                if (row["position"] != count or row["kind"] != "public_market"
                        or row["payload"] != expected):
                    raise ValueError("capture value or sequence mismatch")
                decode_payload(row["kind"], row["payload"])
            else:
                raise ValueError("capture trailer missing")
            if next(lines, None) is not None or count != records_per_symbol:
                raise ValueError("capture count mismatch")
            counts[symbol] = count
            manifest = json.loads((root / symbol / "segments.json").read_bytes())
            raw_bytes += sum(part["raw_bytes"] for part in manifest["parts"])
            gzip_bytes += sum(part["gzip_bytes"] for part in manifest["parts"])
            sealed_bytes += sum(p.stat().st_size for p in (root / symbol).iterdir() if p.is_file())
        samples = sorted(lag for values in lags.values() for lag in values)
        total = sum(counts.values())
        if len(samples) != total or elapsed <= 0:
            raise ValueError("capture measurement incomplete")
        return {
            "environment": {"system": platform.system(), "release": platform.release(),
                            "python": platform.python_version()},
            "input": "synthetic interleaved public trades; no network",
            "counts": counts, "records": total, "queue_capacity_per_symbol": _QUEUE_SIZE,
            "write_seconds": elapsed, "records_per_second": total / elapsed,
            "producer_to_write_ms": {"p50": statistics.median(samples),
                                     "p95": samples[(95 * len(samples) + 99) // 100 - 1],
                                     "max": samples[-1]},
            "raw_bytes": raw_bytes, "gzip_bytes": gzip_bytes, "sealed_bytes": sealed_bytes,
            "verified": True,
            "scope": "local buffered writes and sealing; excludes network and Azure capacity",
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--symbols", type=int, default=5)
    parser.add_argument("--records-per-symbol", type=int, default=256)
    args = parser.parse_args()
    print(json.dumps(run_probe(symbol_count=args.symbols, records_per_symbol=args.records_per_symbol),
                     sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
