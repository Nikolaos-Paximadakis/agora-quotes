"""Provider-independent data models.

All timestamps are timezone-aware UTC. Constructing a model with a naive
datetime raises ``ValueError``; aware datetimes in other zones are converted.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Literal

Interval = Literal["1m", "5m", "15m", "1h", "1d", "1wk", "1mo"]
# Bars of these intervals are bounded by trading date, not by instant.
DAILY_INTERVALS: frozenset[str] = frozenset({"1d", "1wk", "1mo"})


def _as_utc(value: datetime, field: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field} must be timezone-aware, got naive {value!r}")
    return value.astimezone(timezone.utc)


@dataclass(frozen=True, slots=True)
class Quote:
    """The latest known price of one instrument.

    ``timestamp`` is the market time the price refers to, as reported by the
    source. ``retrieved_at`` is when this package fetched it. ``delayed`` is
    True unless the source explicitly reports the data as real-time.
    """

    symbol: str
    price: float
    currency: str | None
    timestamp: datetime
    delayed: bool
    source: str
    retrieved_at: datetime

    def __post_init__(self) -> None:
        # Frozen dataclass: normalise through object.__setattr__.
        object.__setattr__(self, "timestamp", _as_utc(self.timestamp, "timestamp"))
        object.__setattr__(self, "retrieved_at", _as_utc(self.retrieved_at, "retrieved_at"))


@dataclass(frozen=True, slots=True)
class Bar:
    """One OHLCV bar. ``timestamp`` is the bar's start time; prices are unadjusted."""

    symbol: str
    timestamp: datetime
    interval: Interval
    open: float
    high: float
    low: float
    close: float
    volume: float | None
    source: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "timestamp", _as_utc(self.timestamp, "timestamp"))


@dataclass(frozen=True, slots=True)
class Split:
    """A share split. ``ratio`` is new shares per old share (2.0 = 2-for-1, 0.1 = 1-for-10).

    A source may list other price adjustments as splits: Yahoo has GE's 2023
    spin-off as 1.281. The ratio is right for adjusting prices, but check what
    the event was before multiplying a number of shares by it.

    ``ex_date`` is the first session at the new price, in exchange time.
    """

    symbol: str
    ex_date: date
    ratio: float
    source: str


@dataclass(frozen=True, slots=True)
class Dividend:
    """A cash distribution per share, as the source states it.

    ``amount`` is per share as held on ``ex_date``: unadjusted for later
    splits, like ``Bar`` prices. ``currency`` is None when the source names
    none, which for Yahoo means the currency the symbol is quoted in.
    """

    symbol: str
    ex_date: date
    amount: float
    currency: str | None
    source: str


@dataclass(frozen=True, slots=True)
class CorporateActions:
    """The splits and dividends of one instrument, each oldest first."""

    splits: tuple[Split, ...]
    dividends: tuple[Dividend, ...]
