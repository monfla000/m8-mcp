"""Replay a capture file (M8_CAPTURE_DIR) into a Screen - for tests and debugging.

    python -m m8_mcp.replay path/to/m8-123.cap     # prints the final screen
"""
from __future__ import annotations

import sys

from .protocol import Screen, Slip


def read_capture(path):
    import gzip
    opener = gzip.open if str(path).endswith(".gz") else open
    with opener(path, "rb") as f:
        data = f.read()
    i = 0
    while i + 5 <= len(data):
        d = data[i:i + 1]
        n = int.from_bytes(data[i + 1:i + 5], "little")
        yield d, data[i + 5:i + 5 + n]
        i += 5 + n


def replay(path, until_tx: int | None = None) -> Screen:
    scr, slip, tx = Screen(), Slip(), 0
    for d, payload in read_capture(path):
        if d == b"T":
            continue
        if d == b">":
            tx += 1
            if until_tx is not None and tx > until_tx:
                break
        else:
            for fr in slip.feed(payload):
                scr.handle(fr)
    return scr


def states(path):
    """Yield (tx_index, Screen) just before each new button press - i.e. the settled
    result of the previous action."""
    scr, slip, tx, prev = Screen(), Slip(), 0, 0
    for d, payload in read_capture(path):
        if d == b"T":
            continue
        if d == b">":
            tx += 1
            if payload[:1] == b"C" and len(payload) > 1:
                if payload[1] and not prev:
                    yield tx, scr
                prev = payload[1]
        else:
            for fr in slip.feed(payload):
                scr.handle(fr)
    yield tx, scr


if __name__ == "__main__":
    print(replay(sys.argv[1]).render())
