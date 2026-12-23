"""Writes a series declaration for offline tests; not the versioned production file."""

import json

KINDS = ["trade", "orderbook", "funding", "openinterest", "longshortratio"]
SERIES = [(symbol, kind, None) for symbol in ("BTCUSDT", "ETHUSDT") for kind in KINDS]
SERIES += [
    (symbol, "klines", interval)
    for symbol in ("BTCUSDT", "ETHUSDT")
    for interval in ("1m", "5m", "15m")
]


def absence(symbol, kind, day, **changes):
    return (
        dict(
            symbol=symbol,
            type=kind,
            interval=None,
            day=str(day),
            source_response="HTTP 404 on HEAD",
            checked_at="2099-01-01T00:00:00Z",
        )
        | changes
    )


def declaration(starts=None, absences=()):
    """Every BTC/ETH series from 2000-01-01 unless `starts` says otherwise."""
    series = [
        dict(
            symbol=symbol,
            type=kind,
            interval=interval,
            start=str((starts or {}).get((symbol, kind, interval), "2000-01-01")),
        )
        for symbol, kind, interval in SERIES
    ]
    return dict(series=series, absences=list(absences))


def write_declaration(path, starts=None, absences=()):
    path.write_text(json.dumps(declaration(starts, absences)))
    return path
