"""Supervised ETHUSDT Testnet exit only. Never activate a grid or issue a BUY."""

from argparse import ArgumentParser
from contextlib import closing
from decimal import Decimal
import json
from pathlib import Path
import time
from uuid import uuid4
import traceback

from gridlab.runtime.testnet import BinanceTestnetCredential
from gridlab.runtime.testnet_application import EnvironmentTestnetCredentialProvider
from gridlab.runtime.testnet_campaign_control import _account_authority
from gridlab.runtime.testnet_campaign_venue import compose_testnet_campaign_io
from gridlab.runtime.testnet_exit_recovery import reconcile_restored_exit
from gridlab.runtime.testnet_exit_supervisor import supervise_exit
from gridlab.runtime.testnet_private_host import reference_clock
from gridlab.runtime.testnet_profiles import TestnetAccountManifest
from gridlab.runtime.testnet_stopped_exit import stopped_exit


def _service_interval(
    io, seconds, report, stop_requested, *, monotonic=time.monotonic, sleep=time.sleep
):
    """Keep clock validation and public queues moving between signed reads."""
    deadline = monotonic() + seconds
    was_ready = None
    while True:
        io.poll()
        events = io.drain_market_events()
        if events:
            report(
                "market",
                count=len(events),
                kinds=sorted({event.kind for event in events}),
            )
        ready = io.clock_ready
        if ready != was_ready and (not ready or was_ready is False):
            quality = io.clock_discipline.report()
            report(
                "clock",
                ready=ready,
                reason=quality.get("reason"),
                validation=quality.get("validation_reason"),
            )
        was_ready = ready
        remaining = deadline - monotonic()
        if remaining <= 0 or stop_requested() or not io.private_ready:
            return
        sleep(min(0.1, remaining))


def _failure(error, io):
    frame = traceback.extract_tb(error.__traceback__)[-1]
    return dict(
        error=type(error).__name__,
        location=f"{Path(frame.filename).name}:{frame.lineno}",
        clock=io.clock_ready,
        private=io.private_ready,
        clock_problem=io.clock_problem,
        validation=io.clock_discipline.report().get("validation_reason"),
    )


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--credential-file", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    actions = parser.add_mutually_exclusive_group(required=True)
    actions.add_argument("--restore-simulated-eth", action="store_true")
    actions.add_argument("--recover-stop", action="store_true")
    args = parser.parse_args()
    if args.credential_file.name != ".env.testnet.local":
        parser.error("approved Testnet credential file required")
    source = args.source.resolve(strict=True)
    lot = stopped_exit(source)
    if not (
        lot.symbol == "ETHUSDT"
        and lot.quantity == Decimal("0.0071")
        and (
            lot.campaign_id,
            lot.buy_venue_order_id,
            lot.sell_venue_order_id,
            lot.target,
        )
        in (
            (
                "9c49bd22f3634bbc9317245613705611",
                "3094216",
                "3094483",
                Decimal("1405.20"),
            ),
            (
                "06e6f9ee411b48159a5a45608ac97eb7",
                "3206042",
                "3208225",
                Decimal("1392.13"),
            ),
        )
    ):
        raise ValueError("outside authorized retained ETH rehearsal")
    path = args.evidence.resolve()
    if args.recover_stop:
        run = json.loads((path / "run.json").read_bytes())
        if run["source"] != lot.campaign_id:
            raise ValueError("recovery source differs")
        campaign = run["campaign"]
    else:
        path.mkdir(parents=True, exist_ok=False)
        campaign = uuid4().hex
        (path / "run.json").write_text(
            json.dumps(dict(campaign=campaign, source=lot.campaign_id)),
            encoding="utf-8",
        )
    with _account_authority(lot.account_owner, campaign) as marker:
        root = marker.parent
    profile = TestnetAccountManifest.from_payload(
        json.loads((source / "opening.json").read_bytes())["manifest"]
    )
    raw = EnvironmentTestnetCredentialProvider(args.credential_file).load()
    credential = BinanceTestnetCredential(
        raw.api_key, raw.api_secret, raw.credential_version
    )

    def stop():
        return (path / "STOP").exists() or args.recover_stop

    def confirm(plan):
        (grid,) = plan.grids
        (item,) = grid.preview.order_intents
        if not (
            item.symbol == lot.symbol
            and item.quantity.decimal == lot.quantity
            and item.price.decimal == lot.target
            and item.order_type == "LIMIT_MAKER"
            and item.side == "SELL"
            and plan.campaign_id == campaign
            and not stop()
        ):
            raise ValueError("outside approved maker terms")
        (path / "preview.json").write_text(
            json.dumps(grid.preview.to_payload(), sort_keys=True), encoding="utf-8"
        )
        return "private-testnet-retained-exit", plan.preview_set_digest

    def report(event, **fields):
        line = json.dumps(
            dict(event=event, at=io.clock().value.isoformat(), **fields), sort_keys=True
        )
        print(line, flush=True)
        with (path / "events.jsonl").open("a", encoding="utf-8") as log:
            log.write(line + "\n")

    with closing(
        compose_testnet_campaign_io(
            profiles=profile.grids, credential=credential, local_clock=reference_clock()
        )
    ) as io:
        if not args.recover_stop:
            ready = time.monotonic() + 90
            while not stop() and time.monotonic() < ready:
                io.poll()
                if (
                    io.private_ready
                    and io.clock_ready
                    and io.grids[lot.grid_id].proposal_inputs(io.clock()).refusal_reason
                    is None
                ):
                    break
                time.sleep(0.2)
            deadline = time.monotonic() + 1800
            result = supervise_exit(
                source=source,
                owner_root=root,
                campaign_id=campaign,
                io=io,
                stop_requested=stop,
                confirm=confirm,
            )
            report("dispatch", state=result.state.value, venue=result.venue_order_id)
        else:
            deadline = time.monotonic()
        last = None
        failures = 0
        while True:
            active = json.loads(marker.read_bytes())
            if active.get("campaign_id") != campaign:
                raise ValueError("exit is no longer owned")
            if active.get("active") is False:
                report("closed", status=active["status"], remaining=active["remaining"])
                return
            io.poll()
            stopping = (
                stop()
                or time.monotonic() >= deadline
                or failures > 0
                or not io.private_ready
            )
            try:
                state = reconcile_restored_exit(
                    owner_root=root, campaign_id=campaign, io=io, stop=stopping
                )
            except Exception as error:
                failures += 1
                report("hold", failure=failures, **_failure(error, io))
                if failures >= 5:
                    raise
                _service_interval(io, 5, report, lambda: False)
                continue
            status = (
                state.status,
                str(state.remaining),
                state.projection.fingerprint,
                stopping,
            )
            if status != last:
                report(
                    "reconciled",
                    status=state.status,
                    remaining=str(state.remaining),
                    projection=state.projection.fingerprint,
                    stop=stopping,
                    venue=state.venue_order_id,
                )
                last = status
            if not state.terminal:
                _service_interval(
                    io,
                    2 if stopping else 5,
                    report,
                    lambda: not stopping and (stop() or time.monotonic() >= deadline),
                )


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(
            type(error).__name__,
            [
                (Path(x.filename).name, x.lineno)
                for x in traceback.extract_tb(error.__traceback__)[-6:]
            ],
        )
        raise SystemExit(1) from None
