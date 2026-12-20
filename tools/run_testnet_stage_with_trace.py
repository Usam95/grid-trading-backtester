"""Run the genuine Testnet campaign CLI with a local, redacted call observer.

This helper forwards arguments unchanged to the campaign application. It does
not replace venue, validation, persistence, signing, or accounting components.
Trace records contain only fixed event labels, locations, safe symbols, result
classes/states, and a small allow-list of policy refusal messages.
"""

from __future__ import annotations

import functools
import json
import re
import sys
import time
import traceback
from pathlib import Path
from typing import Any, Protocol


class _TraceClock(Protocol):
    _trace_readiness_deadline: float

    def monotonic(self) -> float: ...


_SYMBOL = re.compile(r"^[A-Z0-9]{3,20}$")
_SAFE_REASONS = (
    "dispatch route differs from its reviewed profile or preview",
    "campaign authorization does not cover this complete preview set",
    "dispatch routes must cover every confirmed grid exactly once",
    "campaign confirmation is expired or no longer matches the preview set",
    "command is not present in the durable admission outbox",
    "admitted command has no durable owner binding",
    "command terms are not in the exact authorized grid plan or consequence",
    "START preview digest differs from the saved exact preview",
    "START requires a valid operator identifier",
    "the reviewed preview cannot cover the full authorized active duration",
    "command is outside the exact preview set",
    "command is not allowed by the current dispatch policy",
    "authenticated account evidence is stale",
    "shared authenticated evidence is stale at dispatch",
    "signed commission rules changed after preview",
    "the reviewed maker plan crosses the current ask",
    "reviewed plan failed current START safety",
    "the authenticated account has pre-existing open orders",
    "the account changed while collecting the opening boundary",
    "the campaign host has not acquired placement authority",
    "authenticated campaign preflight did not become ready",
    "START requires current authenticated account and market evidence",
    "the reviewed plan crosses the current ask",
    "proposed maker order crosses the current verified book",
    "market evidence is unavailable at dispatch",
    "signed account commission rates require four exact decimal strings",
    "signed account commission rates are invalid",
    "prior decision evidence must be past-only",
    "refreshed venue rules lack matching Testnet exchangeInfo provenance",
    "refreshed venue rules are stale or from the future",
    "refreshed venue rule economics differ from the pinned epoch",
)
_SAFE_MARKET_REFUSALS = {
    "market_warmup",
    "quote_unavailable_or_stale",
    "closed_candle_receipt_stale",
    "closed_candle_stale",
    "venue_rules_stale",
    "venue_rules_changed",
    "kline_read_unavailable",
    "kline_overlap_unavailable",
    "disputed_candle_overlap_unavailable",
    "rest_window_overlap_unavailable",
}


class TraceWriter:
    def __init__(self, path: Path) -> None:
        self.path = path

    def emit(
        self, event: str, *, component: str, location: str, **fields: object
    ) -> bool:
        row = {
            "at_unix_ns": time.time_ns(),
            "event": event,
            "component": component,
            "location": location,
            **fields,
        }
        try:
            with self.path.open("a", encoding="utf-8") as stream:
                stream.write(
                    json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n"
                )
            return True
        except OSError:
            # Diagnostics must not change runtime safety or settlement behavior.
            return False


def _safe_symbol(args: tuple[object, ...], kwargs: dict[str, object]) -> str | None:
    symbol_values = [kwargs["symbol"]] if isinstance(kwargs.get("symbol"), str) else []
    symbol_values.extend(getattr(candidate, "symbol", None) for candidate in args)
    symbol_values.extend(
        getattr(getattr(candidate, "exact_order_intent", None), "symbol", None)
        for candidate in args
    )
    for value in symbol_values:
        if isinstance(value, str) and _SYMBOL.fullmatch(value):
            return value
    return None


def _safe_reason(exc: Exception) -> str | None:
    if type(exc) is not ValueError and type(exc).__name__ not in {
        "CampaignBlocked",
        "GridPlacementHeld",
    }:
        return None
    message = str(exc)
    if re.match(r"^stage-[ab] requires its exact authorized symbol set$", message):
        return "stage requires its exact authorized symbol set"
    safety = re.fullmatch(
        r"[A-Z0-9]{3,20} START safety evidence rejected \((.+)\)", message
    )
    if safety is not None:
        detail = safety.group(1)
        return detail if detail in _SAFE_REASONS else "START safety evidence rejected"
    return next(
        (
            reason
            for reason in _SAFE_REASONS
            if message == reason or message.startswith(reason + " ")
        ),
        None,
    )


def _failure_fields(exc: Exception) -> dict[str, object]:
    fields: dict[str, object] = {"exception_class": type(exc).__name__}
    frames = traceback.extract_tb(exc.__traceback__)
    if frames:
        origin = frames[-1]
        fields["failure_site"] = (
            f"{Path(origin.filename).name}:{origin.lineno}:{origin.name}"
        )
    reason = _safe_reason(exc)
    if reason is not None:
        fields["validation_reason"] = reason
    return fields


def _instrument(
    cls: type,
    method: str,
    *,
    component: str,
    event: str,
    writer: TraceWriter,
    outcome: str = "completed",
    also_emit: tuple[str, ...] = (),
) -> None:
    original = getattr(cls, method, None)
    if original is None or getattr(original, "__trace_observer__", False):
        return

    @functools.wraps(original)
    def observed(self: object, *args: object, **kwargs: object) -> Any:
        location = f"{cls.__module__}.{cls.__name__}.{method}"
        adapter_symbol = getattr(self, "_symbol", None)
        symbol = _safe_symbol(args, kwargs) or (
            adapter_symbol
            if isinstance(adapter_symbol, str) and _SYMBOL.fullmatch(adapter_symbol)
            else None
        )
        base = {"symbol": symbol} if symbol else {}
        writer.emit(f"{event}_entered", component=component, location=location, **base)
        try:
            result = original(self, *args, **kwargs)
        except Exception as exc:
            writer.emit(
                f"{event}_refused",
                component=component,
                location=location,
                **base,
                **_failure_fields(exc),
            )
            raise
        fields: dict[str, str | bool] = {"result_class": type(result).__name__}
        state = getattr(result, "state", None)
        if isinstance(state, str) and state.isascii() and len(state) <= 48:
            fields["state"] = state
        checkpoint = getattr(result, "checkpoint", None)
        if checkpoint is not None:
            fields["reconciled"] = bool(checkpoint.ready_for_admission)
        writer.emit(
            f"{event}_{outcome}",
            component=component,
            location=location,
            **base,
            **fields,
        )
        if fields.get("state") == "ACKNOWLEDGED":
            writer.emit(
                "venue_order_accepted", component=component, location=location, **base
            )
        for extra in also_emit:
            if getattr(result, "command", None) is None:
                continue
            writer.emit(extra, component=component, location=location, **base, **fields)
        return result

    setattr(observed, "__trace_observer__", True)
    setattr(cls, method, observed)


def _install(writer: TraceWriter) -> None:
    from gridlab.runtime import testnet_campaign_application as application
    from gridlab.runtime import testnet_campaign_dispatch as dispatch
    from gridlab.runtime import testnet_campaign_runner as runner
    from gridlab.runtime.testnet import BinanceTestnetAdapter

    specs = (
        (application.CampaignApplication, "preview", "campaign", "readiness"),
        (
            application.CampaignApplication,
            "confirm",
            "canonical_start",
            "start_confirmation",
        ),
        (
            application.CampaignApplication,
            "reconcile",
            "authenticated_reconciliation",
            "reconciliation",
        ),
        (
            application.CampaignApplication,
            "placement_guard",
            "dispatch_validation",
            "market_and_account_guard",
        ),
        (
            runner.TestnetCampaignRunner,
            "preview_initial_orders",
            "canonical_plan",
            "canonical_plan",
        ),
        (
            runner.TestnetCampaignRunner,
            "dispatch_initial_orders",
            "durable_admission",
            "initial_orders",
        ),
        (
            dispatch.TestnetSymbolDispatchAuthority,
            "dispatch",
            "dispatch_validation",
            "dispatch",
        ),
        (
            BinanceTestnetAdapter,
            "_guard_local",
            "dispatch_validation",
            "adapter_validation",
        ),
    )
    for cls, method, component, event in specs:
        _instrument(cls, method, component=component, event=event, writer=writer)

    original_authorize = application.CampaignApplication._authorize_start

    @functools.wraps(original_authorize)
    def observed_authorize(self: object, *args: object, **kwargs: object) -> Any:
        location = "gridlab.runtime.testnet_campaign_application.CampaignApplication._authorize_start"
        writer.emit(
            "canonical_validation_entered",
            component="canonical_start",
            location=location,
        )
        try:
            authorization = original_authorize(self, *args, **kwargs)
        except Exception as exc:
            fields = _failure_fields(exc)
            symbol = re.match(
                r"^([A-Z0-9]{3,20}) START safety evidence rejected ", str(exc)
            )
            if symbol is not None and type(exc).__name__ == "CampaignBlocked":
                fields["symbol"] = symbol.group(1)
            writer.emit(
                "canonical_validation_refused",
                component="canonical_start",
                location=location,
                **fields,
            )
            raise
        writer.emit(
            "canonical_validation_passed",
            component="canonical_start",
            location=location,
        )
        return authorization

    application.CampaignApplication._authorize_start = observed_authorize

    original_dispatch_init = dispatch.TestnetSymbolDispatchAuthority.__init__

    @functools.wraps(original_dispatch_init)
    def observed_dispatch_init(self: object, *args: object, **kwargs: object) -> Any:
        binder = kwargs.get("bind_venue_order")
        if callable(binder):

            @functools.wraps(binder)
            def observed_binder(
                command_id: str, venue_order_id: str, **bind_kwargs: object
            ) -> Any:
                result = binder(command_id, venue_order_id, **bind_kwargs)
                symbol = getattr(result, "symbol", None)
                fields: dict[str, object] = {}
                if isinstance(symbol, str) and _SYMBOL.fullmatch(symbol):
                    fields["symbol"] = symbol
                if (
                    isinstance(venue_order_id, str)
                    and venue_order_id.isascii()
                    and venue_order_id.isdecimal()
                ):
                    fields["venue_order_id"] = venue_order_id
                writer.emit(
                    "native_order_identity_bound",
                    component="durable_order_binding",
                    location="gridlab.runtime.testnet_campaign_settlement.bind_venue_order",
                    **fields,
                )
                return result

            kwargs["bind_venue_order"] = observed_binder
        return original_dispatch_init(self, *args, **kwargs)

    dispatch.TestnetSymbolDispatchAuthority.__init__ = observed_dispatch_init

    from gridlab.runtime.testnet_shared_admission import SQLiteTestnetAdmissionStore

    _instrument(
        SQLiteTestnetAdmissionStore,
        "admit",
        component="durable_reservation_outbox",
        event="admission",
        writer=writer,
        also_emit=("reservation_committed", "outbox_admitted"),
    )

    original_command = runner.testnet_command_for_proposal

    @functools.wraps(original_command)
    def observed_command(*args: object, **kwargs: object) -> Any:
        command = original_command(*args, **kwargs)
        symbol = _safe_symbol(args, kwargs)
        fields = {"symbol": symbol} if symbol is not None else {}
        writer.emit(
            "intent_created",
            component="canonical_order",
            location=(
                "gridlab.runtime.testnet_shared_admission.testnet_command_for_proposal"
            ),
            **fields,
        )
        return command

    runner.testnet_command_for_proposal = observed_command

    original_evidence = application.CampaignApplication._start_evidence

    @functools.wraps(original_evidence)
    def observed_start_evidence(
        self: _TraceClock, *args: object, **kwargs: object
    ) -> Any:
        location = "gridlab.runtime.testnet_campaign_application.CampaignApplication._start_evidence"
        try:
            markets, holds = original_evidence(self, *args, **kwargs)
        except Exception as exc:
            writer.emit(
                "readiness_refused",
                component="start_readiness",
                location=location,
                exception_class=type(exc).__name__,
            )
            raise
        writer.emit(
            "readiness_established" if not holds else "readiness_held",
            component="start_readiness",
            location=location,
            hold_count=len(holds),
        )
        if getattr(self, "_trace_readiness_deadline", None) is None:
            setattr(self, "_trace_readiness_deadline", self.monotonic() + 60.0)
        readiness_remaining = max(
            0.0, self._trace_readiness_deadline - self.monotonic()
        )
        writer.emit(
            "readiness_window",
            component="start_readiness",
            location=location,
            remaining_seconds=readiness_remaining,
        )
        at = args[0] if args else kwargs.get("now")
        io = getattr(self, "io", None)
        account = getattr(self, "last_account", None)
        private_at = getattr(io, "private_observed_at", None)
        context: dict[str, object] = {
            "clock_ready": bool(getattr(io, "clock_ready", False)),
            "private_ready": bool(getattr(io, "private_ready", False)),
            "signed_account_present": account is not None,
        }
        for label, observed in (
            ("signed_account_age_seconds", getattr(account, "received_at", None)),
            ("private_observation_age_seconds", private_at),
        ):
            timestamp = getattr(observed, "value", None)
            if hasattr(at, "value") and timestamp is not None:
                context[label] = (at.value - timestamp).total_seconds()
        discipline = getattr(io, "clock_discipline", None)
        report = (
            discipline.report()
            if discipline is not None and callable(getattr(discipline, "report", None))
            else {}
        )
        for label in ("uncertainty_ms", "validation_uncertainty_ms"):
            value = report.get(label) if isinstance(report, dict) else None
            if isinstance(value, (str, int, float)):
                context[f"clock_{label}"] = value
        writer.emit(
            "authenticated_freshness_snapshot",
            component="start_readiness",
            location=location,
            **context,
        )
        rows = []
        grids = getattr(io, "grids", {})
        for grid_id, market in markets.items():
            symbol = getattr(getattr(market, "rules", None), "symbol", None)
            quote = getattr(market, "best_bid_offer", None)
            candles = getattr(market, "candles", None)
            if not isinstance(symbol, str) or not _SYMBOL.fullmatch(symbol):
                continue
            row: dict[str, object] = {
                "symbol": symbol,
                "quote_valid": quote is not None,
                "candles_valid": candles is not None,
                "market_valid": quote is not None and candles is not None,
            }
            refusal = getattr(market, "refusal_reason", None)
            if isinstance(refusal, str) and refusal in _SAFE_MARKET_REFUSALS:
                row["refusal_reason"] = refusal
            grid = grids.get(grid_id) if isinstance(grids, dict) else None
            quote_event = getattr(grid, "last_quote_event", None)
            quote_received = getattr(quote, "received_time", None) or getattr(
                quote_event, "received_time", None
            )
            for label, observed in (
                ("quote_age_seconds", quote_received),
                ("candle_receipt_age_seconds", getattr(candles, "received_at", None)),
                (
                    "candle_close_age_seconds",
                    getattr(getattr(candles, "candles", [None])[-1], "closed_at", None)
                    if candles is not None and getattr(candles, "candles", None)
                    else None,
                ),
            ):
                timestamp = getattr(observed, "value", None)
                if hasattr(at, "value") and timestamp is not None:
                    row[label] = (at.value - timestamp).total_seconds()
            rows.append(row)
        writer.emit(
            "market_freshness_snapshot",
            component="start_readiness",
            location=location,
            markets=rows,
        )
        return markets, holds

    application.CampaignApplication._start_evidence = observed_start_evidence

    original_publish = application.CampaignApplication.publish
    allowed_states = {
        "PREFLIGHT",
        "AWAITING_START",
        "STARTING",
        "ACTIVE",
        "STOPPING",
        "STOPPED",
        "RECONCILIATION_REQUIRED",
    }

    @functools.wraps(original_publish)
    def observed_publish(self: _TraceClock, state: str, **fields: object) -> Any:
        result = original_publish(self, state, **fields)
        if state == "AWAITING_START":
            setattr(self, "_trace_confirmation_deadline", self.monotonic() + 20.0)
        if state in allowed_states:
            event = (
                "placement_authority_granted"
                if state == "STARTING"
                else (
                    "grid_activation"
                    if state == "ACTIVE"
                    else f"campaign_{state.lower()}"
                )
            )
            writer.emit(
                event,
                component="campaign_state",
                location=(
                    "gridlab.runtime.testnet_campaign_application.CampaignApplication.publish"
                ),
                campaign_state=state,
            )
        return result

    application.CampaignApplication.publish = observed_publish

    original_poll = application.CampaignApplication.poll

    @functools.wraps(original_poll)
    def observed_poll(self: _TraceClock, *args: object, **kwargs: object) -> Any:
        result = original_poll(self, *args, **kwargs)
        if getattr(self, "_trace_readiness_deadline", None) is None:
            deadline = getattr(self, "_trace_confirmation_deadline", None)
            if deadline is not None:
                writer.emit(
                    "start_confirmation_window",
                    component="canonical_start",
                    location="gridlab.runtime.testnet_campaign_application.CampaignApplication.poll",
                    remaining_seconds=max(0.0, deadline - self.monotonic()),
                )
        return result

    application.CampaignApplication.poll = observed_poll

    from gridlab.runtime.testnet_transport import UrllibTestnetRestTransport

    original_request = UrllibTestnetRestTransport.request

    @functools.wraps(original_request)
    def observed_request(self: object, method: str, path: str, **kwargs: object) -> Any:
        if method != "POST" or path != "/api/v3/order":
            return original_request(self, method, path, **kwargs)
        location = (
            "gridlab.runtime.testnet_transport.UrllibTestnetRestTransport.request"
        )
        writer.emit("post_attempt", component="venue_transport", location=location)
        try:
            response = original_request(self, method, path, **kwargs)
        except Exception as exc:
            writer.emit(
                "post_transport_error",
                component="venue_transport",
                location=location,
                **_failure_fields(exc),
            )
            raise
        status_code = getattr(response, "status_code", None)
        fields = {"http_status": status_code} if type(status_code) is int else {}
        writer.emit(
            "post_response_received",
            component="venue_transport",
            location=location,
            **fields,
        )
        return response

    if not getattr(original_request, "__trace_observer__", False):
        setattr(observed_request, "__trace_observer__", True)
        UrllibTestnetRestTransport.request = observed_request


def main(argv: list[str] | None = None) -> int:
    forwarded = list(sys.argv[1:] if argv is None else argv)
    if not forwarded or forwarded[0] not in {
        "run",
        "start",
        "status",
        "stop",
        "reconcile",
    }:
        raise SystemExit(
            "usage: run_testnet_stage_with_trace.py {run|start|status|stop|reconcile} ..."
        )
    try:
        directory_index = forwarded.index("--directory")
        directory = Path(forwarded[directory_index + 1]).resolve()
    except (ValueError, IndexError):
        raise SystemExit("the campaign command requires --directory") from None
    writer = TraceWriter(directory.with_suffix(".startup-trace.jsonl"))
    writer.path.parent.mkdir(parents=True, exist_ok=True)
    if not writer.emit(
        "observer_installed",
        component="local_observer",
        location="tools.run_testnet_stage_with_trace",
    ):
        raise SystemExit("cannot initialize the local startup trace")
    _install(writer)
    from gridlab.runtime.testnet_campaign_application import main as campaign_main

    try:
        return campaign_main(forwarded)
    except BaseException as exc:
        writer.emit(
            "campaign_cli_terminated",
            component="campaign_cli",
            location="gridlab.runtime.testnet_campaign_application.main",
            exception_class=type(exc).__name__,
        )
        raise


if __name__ == "__main__":
    raise SystemExit(main())
