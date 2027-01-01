import logging
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import MagicMock

import pandas as pd
import pytest
from yfinance.exceptions import YFRateLimitError

from agora_quotes import ProviderError, RateLimited, SymbolNotFound
from agora_quotes.providers import yahoo
from agora_quotes.providers.yahoo import YahooProvider
from agora_quotes.symbols import Symbol

UTC = timezone.utc
EXAE = Symbol("EXAE", "ATHEX")
AAPL = Symbol("AAPL")
NOPE = Symbol("NOPE", "ATHEX")

INFO = {
    "EXAE.AT": {
        "regularMarketPrice": 10.22,
        "regularMarketTime": 1790950792,
        "currency": "EUR",
        "exchangeDataDelayedBy": 15,
    },
    "AAPL": {
        "regularMarketPrice": 333.69,
        "regularMarketTime": 1790971201,
        "currency": "USD",
        "exchangeDataDelayedBy": 0,
    },
}


def history_frame(rows: list[tuple[str, float, float | None]]) -> pd.DataFrame:
    index = pd.DatetimeIndex([pd.Timestamp(ts) for ts, _, _ in rows], name="Date")
    return pd.DataFrame(
        {
            "Open": [c for _, c, _ in rows],
            "High": [c for _, c, _ in rows],
            "Low": [c for _, c, _ in rows],
            "Close": [c for _, c, _ in rows],
            "Adj Close": [c for _, c, _ in rows],
            "Volume": [v for _, _, v in rows],
        },
        index=index,
    )


def splits_series(rows: list[tuple[str, float]], tz: str = "Europe/Athens") -> pd.Series:
    """Shaped like yfinance's ``Ticker.splits``: stamped at the market open, in the
    exchange's named timezone."""
    index = pd.DatetimeIndex(
        pd.to_datetime([ts for ts, _ in rows], utc=True), name="Date"
    ).tz_convert(tz)
    return pd.Series([r for _, r in rows], index=index, name="Stock Splits", dtype=float)


class FakeTicker:
    """Answers ``history``: ``ranged`` for a range, or the whole history.

    The whole history is built from ``splits``; set ``failure`` to an empty frame or an
    exception for a full history that can't be read.
    """

    def __init__(self, info: dict[str, Any]) -> None:
        self.info = info
        self.ranged = MagicMock(return_value=history_frame([]))
        self.splits = splits_series([])
        self.dividends = pd.Series(dtype=float)
        self.failure: Any = None

    def history(self, **kwargs: Any) -> pd.DataFrame:
        if kwargs.get("period") != "max":
            return self.ranged(**kwargs)
        if isinstance(self.failure, Exception):
            raise self.failure
        if self.failure is not None:
            return self.failure
        frame = self.splits.to_frame()
        frame["Dividends"] = 0.0
        frame.loc[pd.Timestamp("2000-01-03", tz=frame.index.tz)] = 0.0  # a day without a split
        return frame


@pytest.fixture
def tickers(monkeypatch: pytest.MonkeyPatch) -> dict[str, FakeTicker]:
    """Fake yf.Ticker; tests may set ``.ranged.return_value`` per Yahoo symbol."""
    made: dict[str, FakeTicker] = {}

    def ticker(symbol: str) -> Any:
        if symbol not in made:
            made[symbol] = FakeTicker(INFO.get(symbol, {"trailingPegRatio": None}))
        return made[symbol]

    monkeypatch.setattr(yahoo.yf, "Ticker", ticker)
    return made


def exploding(monkeypatch: pytest.MonkeyPatch, exc: Exception) -> None:
    class Exploding:
        @property
        def info(self) -> dict[str, Any]:
            raise exc

        def history(self, **kwargs: Any) -> pd.DataFrame:
            raise exc

    monkeypatch.setattr(yahoo.yf, "Ticker", lambda s: Exploding())


# quotes ------------------------------------------------------------------


def test_greek_quote_is_delayed(tickers: dict[str, FakeTicker]) -> None:
    q = YahooProvider().get_quote(EXAE)
    assert q.symbol == "ATHEX:EXAE"
    assert q.price == 10.22
    assert q.currency == "EUR"
    assert q.delayed is True
    assert q.source == "yahoo"
    assert q.timestamp == datetime.fromtimestamp(1790950792, tz=UTC)
    assert q.retrieved_at.tzinfo is UTC
    assert "EXAE.AT" in tickers  # mapped to Yahoo's format


def test_us_quote_with_zero_delay_is_realtime(tickers: dict[str, FakeTicker]) -> None:
    assert YahooProvider().get_quote(AAPL).delayed is False


def test_missing_delay_field_counts_as_delayed(monkeypatch: pytest.MonkeyPatch) -> None:
    info = {k: v for k, v in INFO["AAPL"].items() if k != "exchangeDataDelayedBy"}
    monkeypatch.setattr(yahoo.yf, "Ticker", lambda s: MagicMock(info=info))
    assert YahooProvider().get_quote(AAPL).delayed is True


def test_unknown_symbol_raises_symbol_not_found(tickers: dict[str, FakeTicker]) -> None:
    with pytest.raises(SymbolNotFound) as exc:
        YahooProvider().get_quote(NOPE)
    assert exc.value.symbol == "ATHEX:NOPE"


def test_get_quotes_returns_errors_inline(tickers: dict[str, FakeTicker]) -> None:
    result = YahooProvider().get_quotes([AAPL, NOPE, EXAE])
    assert list(result) == [AAPL, NOPE, EXAE]
    assert isinstance(result[NOPE], SymbolNotFound)
    assert result[EXAE].price == 10.22  # type: ignore[union-attr]


@pytest.mark.parametrize(
    ("vendor_exc", "expected"),
    [(YFRateLimitError(), RateLimited), (ConnectionError("boom"), ProviderError)],
)
def test_vendor_exceptions_are_wrapped(
    monkeypatch: pytest.MonkeyPatch, vendor_exc: Exception, expected: type[Exception]
) -> None:
    exploding(monkeypatch, vendor_exc)
    with pytest.raises(expected) as exc:
        YahooProvider().get_quote(AAPL)
    assert exc.value.__cause__ is vendor_exc
    with pytest.raises(expected):
        YahooProvider().get_history(
            AAPL, datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 2, 1, tzinfo=UTC), "1d"
        )


def test_get_quotes_raises_on_source_wide_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    exploding(monkeypatch, YFRateLimitError())
    with pytest.raises(RateLimited):
        YahooProvider().get_quotes([AAPL, EXAE])


# history -----------------------------------------------------------------

START = datetime(2026, 9, 28, tzinfo=UTC)
END = datetime(2026, 10, 3, tzinfo=UTC)


def test_history_converts_rows_to_utc_bars(tickers: dict[str, FakeTicker]) -> None:
    yahoo.yf.Ticker("EXAE.AT").ranged.return_value = history_frame(
        [
            ("2026-09-28 00:00:00+03:00", 11.3, 99909),
            ("2026-09-29 00:00:00+03:00", float("nan"), 0),  # incomplete row: dropped
            ("2026-09-30 00:00:00+03:00", 10.9, float("nan")),  # unknown volume
        ]
    )
    bars = YahooProvider().get_history(EXAE, START, END, "1d")
    assert [b.timestamp for b in bars] == [
        datetime(2026, 9, 27, 21, 0, tzinfo=UTC),
        datetime(2026, 9, 29, 21, 0, tzinfo=UTC),
    ]
    assert bars[0].symbol == "ATHEX:EXAE"
    assert bars[0].close == 11.3 and bars[0].volume == 99909
    assert bars[1].volume is None
    assert all(b.source == "yahoo" and b.interval == "1d" for b in bars)
    # Daily ranges go to yfinance as dates, which it reads in exchange time.
    tickers["EXAE.AT"].ranged.assert_called_once_with(
        start="2026-09-28", end="2026-10-03", interval="1d", auto_adjust=False, actions=False
    )


@pytest.mark.parametrize(
    ("bar_start", "utc"),
    [
        pytest.param("2018-08-27 00:00:00+03:00", "2018-08-26 21:00", id="summer-21Z"),
        pytest.param("2018-01-15 00:00:00+02:00", "2018-01-14 22:00", id="winter-22Z"),
    ],
)
def test_daily_bounds_are_trading_dates_in_exchange_time(
    tickers: dict[str, FakeTicker], bar_start: str, utc: str
) -> None:
    # An Athens daily bar starts the evening before in UTC, before a UTC-midnight
    # ``start``; it is still the session of the requested date (agora-quotes#11).
    day = pd.Timestamp(bar_start)
    yahoo.yf.Ticker("EXAE.AT").ranged.return_value = history_frame(
        [
            (str(day - pd.Timedelta(days=1)), 1.0, 1),  # outside the dates: dropped
            (bar_start, 2.0, 1),
            (str(day + pd.Timedelta(days=1)), 3.0, 1),  # outside the dates: dropped
        ]
    )
    start = datetime.combine(day.date(), datetime.min.time(), UTC)

    bars = YahooProvider().get_history(EXAE, start, start + timedelta(days=1), "1d")

    assert [b.close for b in bars] == [2.0]
    assert bars[0].timestamp == datetime.fromisoformat(utc).replace(tzinfo=UTC)
    tickers["EXAE.AT"].ranged.assert_called_once_with(
        start=day.date().isoformat(),
        end=(day.date() + timedelta(days=1)).isoformat(),
        interval="1d",
        auto_adjust=False,
        actions=False,
    )


def test_daily_end_mid_day_includes_that_days_session(tickers: dict[str, FakeTicker]) -> None:
    # end defaults to now: today's bar (started at local midnight) is included.
    yahoo.yf.Ticker("EXAE.AT").ranged.return_value = history_frame(
        [("2026-10-02 00:00:00+03:00", 10.0, 1)]
    )
    end = datetime(2026, 10, 2, 14, 0, tzinfo=UTC)

    bars = YahooProvider().get_history(EXAE, START, end, "1d")

    assert [b.close for b in bars] == [10.0]
    assert tickers["EXAE.AT"].ranged.call_args.kwargs["end"] == "2026-10-03"


def test_monthly_bar_of_the_month_containing_start_is_kept(
    tickers: dict[str, FakeTicker],
) -> None:
    yahoo.yf.Ticker("AAPL").ranged.return_value = history_frame(
        [("2026-01-01 00:00:00-05:00", 1.0, 1), ("2026-02-01 00:00:00-05:00", 2.0, 1)]
    )
    start, end = datetime(2026, 1, 15, tzinfo=UTC), datetime(2026, 3, 1, tzinfo=UTC)

    bars = YahooProvider().get_history(AAPL, start, end, "1mo")

    assert [b.close for b in bars] == [1.0, 2.0]
    assert tickers["AAPL"].ranged.call_args.kwargs["start"] == "2026-01-01"


def test_history_strips_float32_noise(tickers: dict[str, FakeTicker]) -> None:
    yahoo.yf.Ticker("EXAE.AT").ranged.return_value = history_frame(
        [
            ("2026-09-28 00:00:00+03:00", 340.3699951171875, 1),  # float32 of 340.37
            ("2026-09-29 00:00:00+03:00", 12345.669921875, 1),  # float32 of 12345.67
            ("2026-09-30 00:00:00+03:00", 0.1 + 0.2, 1),  # not a float32: kept as is
        ]
    )
    bars = YahooProvider().get_history(EXAE, START, END, "1d")
    assert [b.close for b in bars] == [340.37, 12345.67, 0.1 + 0.2]
    assert bars[0].open == bars[0].high == bars[0].low == 340.37


def test_history_undoes_a_later_split(tickers: dict[str, FakeTicker]) -> None:
    # AAPL's 4:1 split of 2020-08-31, as Yahoo serves it: the 08-28 close and
    # volume are already divided/multiplied by 4, the split day's are real.
    yahoo.yf.Ticker("AAPL").ranged.return_value = history_frame(
        [
            ("2020-08-28 00:00:00-04:00", 124.807503, 187630000),
            ("2020-08-31 00:00:00-04:00", 129.039993, 225702700),
        ]
    )
    tickers["AAPL"].splits = splits_series(
        [("2020-08-31 09:30:00-04:00", 4.0)], tz="America/New_York"
    )
    start, end = datetime(2020, 8, 28, tzinfo=UTC), datetime(2020, 9, 1, tzinfo=UTC)

    bars = YahooProvider().get_history(AAPL, start, end, "1d")

    assert [b.close for b in bars] == [499.230012, 129.039993]
    assert [b.volume for b in bars] == [46907500, 225702700]
    assert bars[0].open == bars[0].high == bars[0].low == bars[0].close


def test_split_day_bar_is_not_undone_though_stamped_before_the_split(
    tickers: dict[str, FakeTicker],
) -> None:
    # ETE's 1:10 reverse split of 2018-08-29. The daily bar is stamped at Athens
    # midnight, the split at the 10:30 open: comparing instants would undo the
    # split on the split day's own (already post-split) bar.
    yahoo.yf.Ticker("EXAE.AT").ranged.return_value = history_frame(
        [
            ("2018-08-28 00:00:00+03:00", 2.448, 111246),
            ("2018-08-29 00:00:00+03:00", 2.35, 1482195),
        ]
    )
    tickers["EXAE.AT"].splits = splits_series([("2018-08-29 10:30:00+03:00", 0.1)])
    start, end = datetime(2018, 8, 27, tzinfo=UTC), datetime(2018, 8, 30, tzinfo=UTC)

    bars = YahooProvider().get_history(EXAE, start, end, "1d")

    assert [b.close for b in bars] == [0.2448, 2.35]
    assert [b.volume for b in bars] == [1112460, 1482195]


def test_every_later_split_is_undone_and_earlier_ones_are_not(
    tickers: dict[str, FakeTicker],
) -> None:
    # Yahoo adjusts to today, so a split after the requested range still counts.
    yahoo.yf.Ticker("EXAE.AT").ranged.return_value = history_frame(
        [("2020-06-01 00:00:00+03:00", 10.0, 100)]
    )
    tickers["EXAE.AT"].splits = splits_series(
        [
            ("2019-01-10 10:30:00+02:00", 5.0),  # before the bar: already in its price
            ("2021-03-01 10:30:00+02:00", 2.0),
            ("2024-05-02 10:30:00+03:00", 0.5),
            ("2025-07-01 10:30:00+03:00", 3.0),
        ]
    )

    bars = YahooProvider().get_history(EXAE, START - timedelta(days=3000), START, "1d")

    assert bars[0].close == 30.0
    assert bars[0].volume == 33


def test_intraday_bars_on_the_split_day_are_post_split(tickers: dict[str, FakeTicker]) -> None:
    yahoo.yf.Ticker("EXAE.AT").ranged.return_value = history_frame(
        [
            ("2026-09-28 16:30:00+03:00", 4.0, 10),  # the day before the split
            ("2026-09-29 10:30:00+03:00", 2.0, 10),  # the split day, at the open
        ]
    )
    tickers["EXAE.AT"].splits = splits_series([("2026-09-29 10:30:00+03:00", 2.0)])
    now = datetime.now(UTC)

    bars = YahooProvider().get_history(EXAE, now - timedelta(days=5), now, "1h")

    assert [b.close for b in bars] == [8.0, 2.0]


@pytest.mark.parametrize(
    ("failure", "error"),
    [
        pytest.param(pd.DataFrame(), ProviderError, id="no-split-history"),
        pytest.param(KeyError("chart"), ProviderError, id="split-fetch-raises"),
        pytest.param(YFRateLimitError(), RateLimited, id="split-fetch-rate-limited"),
    ],
)
def test_unreadable_split_history_fails_instead_of_returning_adjusted_prices(
    tickers: dict[str, FakeTicker], failure: Any, error: type
) -> None:
    yahoo.yf.Ticker("EXAE.AT").ranged.return_value = history_frame(
        [("2026-09-28 00:00:00+03:00", 11.3, 99909)]
    )
    tickers["EXAE.AT"].failure = failure

    with pytest.raises(error):
        YahooProvider().get_history(EXAE, START, END, "1d")


def test_empty_history_for_existing_symbol_is_empty_list(tickers: dict[str, FakeTicker]) -> None:
    assert YahooProvider().get_history(AAPL, START, END, "1d") == []


def test_empty_history_for_unknown_symbol_raises(tickers: dict[str, FakeTicker]) -> None:
    with pytest.raises(SymbolNotFound):
        YahooProvider().get_history(NOPE, START, END, "1d")


def test_intraday_range_too_old_is_rejected_without_calling_yahoo(
    tickers: dict[str, FakeTicker],
) -> None:
    old = datetime.now(UTC) - timedelta(days=31)
    with pytest.raises(ProviderError, match="last 30 days"):
        YahooProvider().get_history(AAPL, old, datetime.now(UTC), "1m")
    assert tickers == {}


# yfinance log noise ------------------------------------------------------


class NoisyTicker:
    """Logs like yfinance does for an unknown ticker, then returns nothing."""

    @property
    def info(self) -> dict[str, Any]:
        logging.getLogger("yfinance").error('HTTP Error 404: {"quoteSummary": "Quote not found"}')
        return {"trailingPegRatio": None}

    def history(self, **kwargs: Any) -> pd.DataFrame:
        logging.getLogger("yfinance").error("$NOPE: possibly delisted; no price data found")
        return pd.DataFrame()


def test_yfinance_errors_are_silenced_during_adapter_calls(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(yahoo.yf, "Ticker", lambda s: NoisyTicker())
    with pytest.raises(SymbolNotFound):
        YahooProvider().get_quote(NOPE)
    with pytest.raises(SymbolNotFound):
        YahooProvider().get_history(NOPE, START, END, "1d")
    assert caplog.records == []


def test_yfinance_logs_outside_adapter_calls_are_untouched(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(yahoo.yf, "Ticker", lambda s: NoisyTicker())
    with pytest.raises(SymbolNotFound):
        YahooProvider().get_quote(NOPE)
    _ = NoisyTicker().info
    assert [r.levelno for r in caplog.records] == [logging.ERROR]


def test_yfinance_debug_logging_disables_silencing(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger="yfinance")
    monkeypatch.setattr(yahoo.yf, "Ticker", lambda s: NoisyTicker())
    with pytest.raises(SymbolNotFound):
        YahooProvider().get_quote(NOPE)
    assert "Quote not found" in caplog.text
