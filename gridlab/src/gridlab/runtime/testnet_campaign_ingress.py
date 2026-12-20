"""Normalized private observations for one configured Testnet account."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass

from gridlab.canonical.events import DomainTime
from gridlab.runtime.contracts import TestnetAccountState, TestnetExecution, TestnetOrderUpdate
from gridlab.runtime.testnet import decode_execution_report, decode_testnet_account_state
from gridlab.runtime.testnet_user_stream import TestnetUserDataFrame


@dataclass(frozen=True, slots=True)
class TestnetPrivateObservation:
    received_at: DomainTime
    order_update: TestnetOrderUpdate | None = None
    execution: TestnetExecution | None = None
    account_state: TestnetAccountState | None = None
    reconciliation_required: str | None = None


def decode_campaign_private_frames(
    frames: Iterable[TestnetUserDataFrame],
    *,
    account_scope_id: str,
    generation_id: str,
) -> Iterator[TestnetPrivateObservation]:
    """Decode a single authenticated stream using its pinned account identities."""
    for frame in frames:
        event_type = frame.event.get("e")
        if event_type == "executionReport":
            update, execution = decode_execution_report(
                frame.message,
                account_scope_id=account_scope_id,
                generation_id=generation_id,
                received_at=frame.received_at,
                source_channel=frame.source_channel,
                source_payload=frame.raw_payload,
            )
            yield TestnetPrivateObservation(
                received_at=frame.received_at,
                order_update=update,
                execution=execution,
            )
        elif event_type == "outboundAccountPosition":
            yield TestnetPrivateObservation(
                received_at=frame.received_at,
                account_state=decode_testnet_account_state(
                    frame.message,
                    account_scope_id=account_scope_id,
                    generation_id=generation_id,
                    received_at=frame.received_at,
                    source_channel=frame.source_channel,
                    source_payload=frame.raw_payload,
                ),
            )
        elif event_type == "balanceUpdate":
            yield TestnetPrivateObservation(
                received_at=frame.received_at,
                reconciliation_required="authenticated_balance_delta_requires_full_snapshot",
            )
