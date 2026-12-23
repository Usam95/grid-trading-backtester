"""Bounded diagnostics over verified public capture records.

Boundaries describe observed records only. They never certify continuous coverage.
"""

from __future__ import annotations

from collections import Counter, OrderedDict

_GENERATIONS = 64
_INCIDENTS = 256
_RECENT = 4096
_SOURCES = frozenset({"source_open", "source_close", "source_incident", "public_market",
                      "rest_aggregate", "rest_page", "depth_snapshot", "derived_bbo"})
_MARKET = frozenset({"TRADE", "AGGREGATE_TRADE", "KLINE", "BBO", "DEPTH_DIFF"})


class CaptureIntervals:
    """Consume verified records in capture order, retaining bounded diagnostic samples."""

    def __init__(self, symbol: str, origin: str) -> None:
        self.symbol = symbol
        self.origin = origin
        self._generations = []
        self._generation_count = 0
        self._current = None
        self._incidents = []
        self._counts = Counter()
        self._recent = OrderedDict()
        self._cursors = {}
        self._last_position = 0
        self._last_offset = 0

    def _incident(self, category, position, offset_us, detail=None):
        self._counts[category] += 1
        if len(self._incidents) < _INCIDENTS:
            self._incidents.append({"category": category, "position": position,
                                    "offset_us": offset_us, "generation": self._current["generation"] if self._current else None,
                                    "detail": detail})

    def _boundary(self, source, position, offset_us):
        if self._current is None:
            return
        sources = self._current["observed_sources"]
        boundary = sources.setdefault(source, {"first_position": position, "first_offset_us": offset_us,
                                                "count": 0})
        boundary.update(last_position=position, last_offset_us=offset_us, count=boundary["count"] + 1)

    def _sequence(self, source, key, fingerprint, position, offset_us, *, contiguous=False):
        identity = (source, key)
        if identity in self._recent:
            prior = self._recent[identity]
            self._recent.move_to_end(identity)
            self._incident("duplicate" if prior == fingerprint else "divergent_duplicate",
                           position, offset_us, source)
        else:
            self._recent[identity] = fingerprint
            if len(self._recent) > _RECENT:
                self._recent.popitem(last=False)
                self._counts["dedup_window_evictions"] += 1
        if contiguous:
            previous = self._cursors.get(source)
            if previous is not None and key > previous + 1:
                self._incident("observed_sequence_jump", position, offset_us, source)
            if previous is None or key > previous:
                self._cursors[source] = key

    def observe(self, kind: str, body: dict, position: int, offset_us: int) -> None:
        if kind not in _SOURCES:
            return
        self._last_position, self._last_offset = position, offset_us
        if kind == "source_open":
            if self._current is not None and self._current["close"] is None:
                self._incident("missing_terminal", position, offset_us)
            generation = str(body["generation"]["source_identity"])[:160]
            self._generation_count += 1
            if self._generation_count > 1:
                self._incident("generation_reset", position, offset_us)
            self._current = {"generation": generation, "open": {"position": position, "offset_us": offset_us},
                             "close": None, "observed_sources": {}}
            if len(self._generations) < _GENERATIONS:
                self._generations.append(self._current)
            self._recent.clear()
            self._cursors.clear()
        elif kind == "source_close":
            if self._current is not None:
                self._current["close"] = {"position": position, "offset_us": offset_us,
                                          "quality": str(body.get("quality", "unknown"))[:80]}
                if body.get("quality") != "HEALTHY":
                    self._incident("degraded_terminal", position, offset_us)
        elif kind == "source_incident":
            detail = str(body.get("incident", {}).get("kind", "unknown"))[:120]
            upper = detail.upper()
            category = ("backlog" if any(word in upper for word in ("BACKLOG", "QUEUE", "OVERFLOW", "LAG"))
                        else "duplicate" if "DUPLICATE" in upper else "gap" if "GAP" in upper
                        else "reset" if any(word in upper for word in ("RESET", "RECONNECT", "ROTATION"))
                        else "source_incident")
            self._incident(category, position, offset_us, detail)
        elif kind == "public_market" and body.get("kind") in _MARKET:
            market = body["kind"]
            source = "stream:" + market
            self._boundary(source, position, offset_us)
            key = body.get("source_sequence")
            if type(key) is int:
                self._sequence(source, key, body.get("content_fingerprint"), position, offset_us,
                               contiguous=market in ("TRADE", "AGGREGATE_TRADE"))
        elif kind == "rest_page":
            self._boundary("rest:PAGE", position, offset_us)
            page_id = body.get("page_identity")
            if isinstance(page_id, str):
                self._sequence("rest:PAGE", page_id, page_id, position, offset_us)
            cursor = body.get("requested_from_id")
            if type(cursor) is int:
                prior = self._cursors.get("rest:PAGE")
                if prior is not None and cursor < prior:
                    self._incident("rest_cursor_regression", position, offset_us, "rest:PAGE")
                self._cursors["rest:PAGE"] = cursor
        elif kind == "rest_aggregate":
            self._boundary("rest:AGGREGATE_TRADE", position, offset_us)
            trade = body.get("observation", {}).get("aggregate_trade", {})
            key = trade.get("aggregate_id")
            if type(key) is int:
                self._sequence("rest:AGGREGATE_TRADE", key, tuple(trade.get(k) for k in (
                    "first_trade_id", "last_trade_id", "price", "quantity", "buyer_is_maker")),
                    position, offset_us, contiguous=True)
                if ("stream:AGGREGATE_TRADE", key) in self._recent:
                    self._counts["rest_after_stream_overlap"] += 1
        elif kind in ("depth_snapshot", "derived_bbo"):
            self._boundary(kind, position, offset_us)
            if kind == "depth_snapshot" and body.get("bridge_status") != "ACCEPT":
                self._incident("unverified_depth_bridge", position, offset_us)

    def report(self) -> dict:
        """Return a detached JSON-safe report. No complete interval is inferred."""
        import copy

        counts = dict(self._counts)
        incidents = list(self._incidents)
        if self._current is not None and self._current["close"] is None:
            counts["missing_terminal"] = counts.get("missing_terminal", 0) + 1
            if len(incidents) < _INCIDENTS:
                incidents.append({"category": "missing_terminal", "position": self._last_position,
                                  "offset_us": self._last_offset, "generation": self._current["generation"],
                                  "detail": None})
        return copy.deepcopy({"symbol": self.symbol, "origin": self.origin,
                              "generation_count": self._generation_count, "generations": self._generations,
                              "generations_truncated": self._generation_count > _GENERATIONS,
                              "incident_counts": counts, "incidents": incidents,
                              "incidents_truncated": sum(v for k, v in counts.items()
                                  if k not in ("dedup_window_evictions", "rest_after_stream_overlap")) > len(incidents),
                              "complete_intervals": [], "authority": "diagnostic_only"})
