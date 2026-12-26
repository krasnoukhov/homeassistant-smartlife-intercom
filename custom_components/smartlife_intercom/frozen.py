"""Tells from Smart Life's DP log whether the monitor froze.

Its video can hang while it stays online. A ring then reports the channel but
never the picture and the message, so nothing tells Home Assistant about it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from .const import (
    RING_CHANNEL_CODE,
    RING_FOLLOW_SECONDS,
    RING_MESSAGE_CODE,
    RING_PICTURE_CODE,
    SD_STATUS_CODE,
    START_CODE,
    START_SETTLE_SECONDS,
)

RING_CODES = (RING_CHANNEL_CODE, RING_PICTURE_CODE, RING_MESSAGE_CODE, START_CODE)
# Reports of one status dump can land a second apart
_SAME_REPORT_SECONDS = 2


def working_at(times: Mapping[str, Sequence[int]]) -> int:
    """When the monitor last started or reported a whole ring, 0 if never."""
    return max(
        (
            at
            for code in (START_CODE, RING_PICTURE_CODE, RING_MESSAGE_CODE)
            for at in times.get(code, ())
        ),
        default=0,
    )


def lost_ring_at(times: Mapping[str, Sequence[int]], now: float) -> int | None:
    """When the newest ring that never got its picture and message came."""
    working = working_at(times)
    started = max(times.get(START_CODE, ()), default=0)
    for at in sorted(times.get(RING_CHANNEL_CODE, ()), reverse=True):
        if at <= working:
            return None
        if now - at < RING_FOLLOW_SECONDS or at - started < START_SETTLE_SECONDS:
            continue
        # The Smart Life app makes the monitor report everything at once
        if any(
            abs(dump - at) <= _SAME_REPORT_SECONDS
            for dump in times.get(SD_STATUS_CODE, ())
        ):
            continue
        return at
    return None
