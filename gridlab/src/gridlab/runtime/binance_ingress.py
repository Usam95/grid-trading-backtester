from __future__ import annotations

from typing import Callable

from gridlab.canonical.events import CanonicalEvent, DomainTime
from gridlab.runtime.binance_public import (
    BinanceAggregateTradeObservationRecord,
    BinanceDepthDerivedBBOObservationRecord,
    BinanceGenerationStarted,
    BinancePublicMarketEvent,
    binance_aggregate_trade_event,
    binance_depth_derived_bbo_event,
)
from gridlab.runtime.contracts import (
    IngressAdmissionReceipt,
    RuntimeIngressItem,
    make_market_data_ingress_item,
)
from gridlab.runtime.isolated import SQLiteModeIsolatedRuntime
from gridlab.runtime.market_data import MarketDataGeneration


class BinancePublicMarketDataRuntimeIngress:
    def __init__(
        self,
        runtime: SQLiteModeIsolatedRuntime,
        *,
        policy_identity: str,
    ) -> None:
        if not isinstance(runtime, SQLiteModeIsolatedRuntime):
            raise TypeError("Binance market-data ingress requires the SQLite runtime")
        runtime.require_market_data_identity(policy_identity=policy_identity)
        self._runtime = runtime
        self._policy_identity = policy_identity
        self._generation: MarketDataGeneration | None = None

    def bind_generation(self, record: BinanceGenerationStarted) -> None:
        if not isinstance(record, BinanceGenerationStarted):
            raise TypeError("market-data ingress requires a generation-start record")
        generation = record.generation
        self._runtime.require_market_data_identity(
            policy_identity=self._policy_identity,
            generation_identity=generation.source_identity,
        )
        if (
            generation.source_name != "binance-public"
            or generation.continuity != "new"
            or generation.predecessor_identity is not None
            or generation.ended_at is not None
        ):
            raise ValueError("market-data ingress only accepts the run's initial open generation")
        if self._generation is not None and self._generation != generation:
            raise ValueError("market-data ingress is already bound to another generation")
        self._generation = generation

    def admit(
        self,
        record: BinanceAggregateTradeObservationRecord | BinanceDepthDerivedBBOObservationRecord,
        *,
        committed_at: DomainTime,
    ) -> IngressAdmissionReceipt:
        item = self._market_observation_item(record)
        return self._runtime.admit_transport_observation(
            item,
            committed_at=committed_at,
        )

    def admit_batch(
        self,
        records: tuple[
            BinanceAggregateTradeObservationRecord | BinanceDepthDerivedBBOObservationRecord,
            ...,
        ],
        *,
        clock: Callable[[], DomainTime],
    ) -> tuple[IngressAdmissionReceipt, ...]:
        if not isinstance(records, tuple) or not records:
            raise TypeError("Binance batch ingress requires a non-empty tuple")
        items = tuple(self._market_observation_item(record) for record in records)
        return self._runtime.admit_transport_observation_batch(items, clock=clock)

    def _market_observation_item(
        self,
        record: BinanceAggregateTradeObservationRecord | BinanceDepthDerivedBBOObservationRecord,
    ) -> RuntimeIngressItem:
        if isinstance(record, BinanceAggregateTradeObservationRecord):
            generation = record.generation
            if record.policy_identity != self._policy_identity:
                raise ValueError("aggregate-trade policy identity does not match the runtime")
            event = self._aggregate_trade_event(record)
            market_event = record.observation.aggregate_trade
        elif isinstance(record, BinanceDepthDerivedBBOObservationRecord):
            generation = record.generation
            if record.policy_identity != self._policy_identity:
                raise ValueError("depth-derived BBO policy identity does not match the runtime")
            event = self._depth_derived_bbo_event(record)
            market_event = record.observation
        else:
            raise TypeError(
                "runtime ingress accepts only reconciled aggregate trades and derived BBO"
            )

        if self._generation is None or generation != self._generation:
            raise ValueError("market-data observation is outside the bound generation")
        self._runtime.require_market_data_identity(
            policy_identity=self._policy_identity,
            generation_identity=generation.source_identity,
        )
        item = make_market_data_ingress_item(
            event=event,
            market_event=market_event,
            generation=generation,
            aggregate_trade_observation=(
                record if isinstance(record, BinanceAggregateTradeObservationRecord) else None
            ),
        )
        return item

    def admit_closed_kline(
        self,
        record: BinancePublicMarketEvent,
        *,
        committed_at: DomainTime,
    ) -> IngressAdmissionReceipt:
        if not isinstance(record, BinancePublicMarketEvent):
            raise TypeError("closed-kline ingress requires a normalized Binance public event")
        observation = record.closed_kline
        generation = self._generation
        if observation is None or record.kind.value != "KLINE" or record.canonical_event is None:
            raise ValueError("runtime adaptation ingress accepts only fully closed Kline events")
        if generation is None or record.generation_identity != generation.source_identity:
            raise ValueError("closed Kline is outside the bound market-data generation")
        if (
            record.symbol != observation.symbol
            or record.source_event_key != observation.source_event_key
            or record.source_sequence != observation.source_sequence
            or record.received_time != observation.received_time
        ):
            raise ValueError("closed Kline transport identity conflicts with its typed bar")
        self._runtime.require_market_data_identity(
            policy_identity=self._policy_identity,
            generation_identity=generation.source_identity,
        )
        item = make_market_data_ingress_item(
            event=record.canonical_event,
            market_event=observation,
            generation=generation,
        )
        return self._runtime.admit_transport_observation(item, committed_at=committed_at)

    @staticmethod
    def _aggregate_trade_event(
        record: BinanceAggregateTradeObservationRecord,
    ) -> CanonicalEvent:
        return binance_aggregate_trade_event(record)

    @staticmethod
    def _depth_derived_bbo_event(
        record: BinanceDepthDerivedBBOObservationRecord,
    ) -> CanonicalEvent:
        return binance_depth_derived_bbo_event(record)
