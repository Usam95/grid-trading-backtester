"""Opt-in process-local UTC for private Testnet runs."""

from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import time
from urllib.request import Request, urlopen
from uuid import uuid4

from gridlab.canonical.events import DomainTime


def _sample(origin):
    url = origin + "/?nonce=" + uuid4().hex
    start = time.time()
    tick = time.monotonic()
    with urlopen(
        Request(url, method="HEAD", headers={"Cache-Control": "no-cache"}), timeout=4
    ) as response:
        end = time.time()
        elapsed = time.monotonic() - tick
        if (
            response.url != url
            or response.status != 200
            or response.headers.get("Age", "0") != "0"
            or elapsed > 1.5
            or abs(end - start - elapsed) > 0.1
        ):
            raise RuntimeError("unusable HTTPS time response")
        stamp = parsedate_to_datetime(response.headers["Date"])
        if stamp.tzinfo is None:
            raise RuntimeError("missing reference timezone")
        return stamp.timestamp() + 0.5 - (start + end) / 2


def reference_clock():
    offsets = [
        _sample(origin) for origin in ("https://www.microsoft.com", "https://www.google.com")
    ]
    if abs(offsets[0] - offsets[1]) > 1.25 or max(map(abs, offsets)) > 30:
        raise RuntimeError("invalid or inconsistent UTC references")
    delta = timedelta(seconds=sum(offsets) / 2)
    print(
        "Private Testnet UTC reference offsets (seconds)",
        [round(x, 3) for x in offsets],
        flush=True,
    )
    return lambda: DomainTime(datetime.now(timezone.utc) + delta)
