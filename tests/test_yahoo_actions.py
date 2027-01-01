"""Splits and dividends from the Yahoo adapter."""

from datetime import date, datetime, timezone
from typing import Any
from unittest.mock import MagicMock, PropertyMock

import pandas as pd
import pytest
import yfinance.base
import yfinance.data
from yfinance.exceptions import YFRateLimitError

from agora_quotes import Dividend, ProviderError, RateLimited, Split, SymbolNotFound
from agora_quotes.providers import yahoo
from agora_quotes.providers.yahoo import YahooProvider
from agora_quotes.symbols import Symbol

UTC = timezone.utc
EXAE = Symbol("EXAE", "ATHEX")
START = datetime(2020, 1, 1, tzinfo=UTC)
END = datetime(2026, 1, 1, tzinfo=UTC)


def series(rows: list[tuple[str, float]], name: str = "Dividends") -> pd.Series:
    index = pd.DatetimeIndex(pd.to_datetime([ts for ts, _ in rows], utc=True), name="Date")
    return pd.Series(
        [v for _, v in rows], index=index.tz_convert("Europe/Athens"), name=name, dtype=float
    )


class FakeTicker:
    def __init__(self, splits: pd.Series, dividends: Any, price: float | None) -> None:
        self.info = {"regularMarketPrice": price}
        self.splits, self.dividends = splits, dividends
        column = dividends["Dividends"] if isinstance(dividends, pd.DataFrame) else dividends
        prices = series([("2000-01-03", 10.0)], "Close")
        columns = {"Close": prices, "Stock Splits": splits, "Dividends": column}
        self.full = pd.DataFrame(columns).sort_index()
        for name in ("Stock Splits", "Dividends"):
            self.full[name] = self.full[name].fillna(0.0)

    def history(self, **kwargs: Any) -> pd.DataFrame:
        assert kwargs["period"] == "max" and kwargs["actions"] is True
        return self.full


def fake(
    monkeypatch: pytest.MonkeyPatch, splits: Any, dividends: Any, price: float | None = 10.0
) -> FakeTicker:
    ticker = FakeTicker(splits, dividends, price)
    monkeypatch.setattr(yahoo.yf, "Ticker", lambda s: ticker)
    return ticker


def test_dividends_are_unadjusted_by_every_later_split(monkeypatch: pytest.MonkeyPatch) -> None:
    fake(
        monkeypatch,
        splits=series([("2022-03-16 10:30+02:00", 3.0), ("2027-02-01 10:30+02:00", 2.0)]),
        dividends=series(
            [
                ("2021-06-01 10:30+03:00", 0.05),  # before both splits
                ("2022-03-16 10:30+02:00", 0.1),  # on the split day: already per new share
                ("2023-06-01 10:30+03:00", 0.2),
            ]
        ),
    )
    actions = YahooProvider().get_actions(EXAE, START, END)
    # The 2027 split is outside the range but Yahoo already divided by it.
    assert actions.splits == (Split("ATHEX:EXAE", date(2022, 3, 16), 3.0, "yahoo"),)
    assert actions.dividends == (
        Dividend("ATHEX:EXAE", date(2021, 6, 1), 0.3, None, "yahoo"),
        Dividend("ATHEX:EXAE", date(2022, 3, 16), 0.2, None, "yahoo"),
        Dividend("ATHEX:EXAE", date(2023, 6, 1), 0.4, None, "yahoo"),
    )


def test_bounds_are_exchange_dates_with_the_end_excluded(monkeypatch: pytest.MonkeyPatch) -> None:
    # Athens midnight is the previous day in UTC.
    days = ["2019-12-31", "2020-01-01", "2025-12-31", "2026-01-01"]
    rows = [(f"{d} 00:00+02:00", 1.0) for d in days]
    fake(monkeypatch, splits=series(rows, "Stock Splits"), dividends=series(rows))
    actions = YahooProvider().get_actions(EXAE, START, END)
    inside = [date(2020, 1, 1), date(2025, 12, 31)]
    assert [s.ex_date for s in actions.splits] == inside
    assert [d.ex_date for d in actions.dividends] == inside


def test_a_dividend_in_another_currency_keeps_it(monkeypatch: pytest.MonkeyPatch) -> None:
    frame = series([("2023-11-24", 0.04), ("2024-11-24", 0.05), ("2025-11-24", 0.06)]).to_frame()
    frame["currency"] = ["USD", "", float("nan")]
    fake(monkeypatch, splits=series([]), dividends=frame)
    dividends = YahooProvider().get_actions(EXAE, START, END).dividends
    assert [(d.amount, d.currency) for d in dividends] == [
        (0.04, "USD"),
        (0.05, None),
        (0.06, None),
    ]


def test_zero_and_missing_amounts_are_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [("2024-01-02", 0.0), ("2024-01-03", float("nan")), ("2024-01-04", 0.5)]
    fake(monkeypatch, splits=series([]), dividends=series(rows))
    dividends = YahooProvider().get_actions(EXAE, START, END).dividends
    assert [d.amount for d in dividends] == [0.5]


def test_a_known_stock_without_actions_is_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    fake(monkeypatch, splits=series([]), dividends=series([]))
    actions = YahooProvider().get_actions(EXAE, START, END)
    assert actions.splits == () and actions.dividends == ()


def test_an_unknown_symbol_is_not_found(monkeypatch: pytest.MonkeyPatch) -> None:
    fake(monkeypatch, splits=series([]), dividends=series([]), price=None).full = pd.DataFrame()
    with pytest.raises(SymbolNotFound):
        YahooProvider().get_actions(EXAE, START, END)


def test_an_unread_history_raises_instead_of_reading_as_no_actions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake(monkeypatch, splits=series([]), dividends=series([])).full = pd.DataFrame()
    with pytest.raises(ProviderError, match="corporate actions unavailable"):
        YahooProvider().get_actions(EXAE, START, END)


@pytest.mark.parametrize("part", ["splits", "dividends"])
@pytest.mark.parametrize("unread", [None, pd.Series(dtype=float)], ids=["none", "empty"])
def test_events_the_history_shows_but_the_list_lacks_raise(
    monkeypatch: pytest.MonkeyPatch, part: str, unread: Any
) -> None:
    rows = [("2024-01-04", 0.5)]
    setattr(fake(monkeypatch, splits=series(rows), dividends=series(rows)), part, unread)
    with pytest.raises(ProviderError, match="corporate actions unavailable"):
        YahooProvider().get_actions(EXAE, START, END)


@pytest.mark.parametrize("part", ["history", "splits", "dividends"])
@pytest.mark.parametrize(
    ("vendor_exc", "expected"),
    [(YFRateLimitError(), RateLimited), (ConnectionError("boom"), ProviderError)],
)
def test_vendor_exceptions_are_wrapped(
    monkeypatch: pytest.MonkeyPatch, part: str, vendor_exc: Exception, expected: type[Exception]
) -> None:
    class Exploding:
        splits = dividends = pd.Series(dtype=float)

        def history(self, **kwargs: Any) -> pd.DataFrame:
            return pd.DataFrame({"Stock Splits": [0.0], "Dividends": [0.0]})

    monkeypatch.setattr(Exploding, part, PropertyMock(side_effect=vendor_exc))
    monkeypatch.setattr(yahoo.yf, "Ticker", lambda s: Exploding())
    with pytest.raises(expected) as exc:
        YahooProvider().get_actions(EXAE, START, END)
    assert exc.value.__cause__ is vendor_exc


@pytest.mark.parametrize("method", ["get_actions", "get_history"])
def test_a_failed_full_history_request_raises_with_the_real_yfinance(
    monkeypatch: pytest.MonkeyPatch, method: str
) -> None:
    """Drives yfinance itself: what its attributes hold after a failure varies by version."""
    day = pd.DatetimeIndex([pd.Timestamp("2024-01-04", tz="Europe/Athens")])
    prices = {c: [10.0] for c in ("Open", "High", "Low", "Close", "Volume")}

    class HalfDown(yahoo.yf.Ticker):  # type: ignore[misc]
        info = property(lambda self: {"regularMarketPrice": 10.0})

        def history(self, *args: Any, **kwargs: Any) -> pd.DataFrame:
            if "start" in kwargs:
                return pd.DataFrame(prices, index=day)
            return super().history(*args, **kwargs)

    requests: list[str] = []

    def down(self: Any, url: str, *args: Any, **kwargs: Any) -> Any:
        # Refused here: yfinance's HTTP client (libcurl) bypasses conftest's socket block.
        requests.append(url)
        raise ConnectionError("down")

    for name in ("get", "cache_get"):
        monkeypatch.setattr(yfinance.data.YfData, name, down)
    monkeypatch.setattr(yahoo.yf, "Ticker", HalfDown)
    provider = YahooProvider()
    error = "unavailable"  # recognised as unread, not an accident inside yfinance
    with pytest.raises(ProviderError, match=error):
        if method == "get_actions":
            provider.get_actions(EXAE, START, END)
        else:
            provider.get_history(EXAE, START, END, "1d")
    assert requests


def chart(days: list[str], closes: list[float], splits: dict[str, tuple[int, int]]) -> Any:
    """A Yahoo chart response for an Athens stock, with splits stamped at the open."""

    def at(day: str, hour: int) -> int:
        return int(pd.Timestamp(f"{day} {hour:02}:00", tz="Europe/Athens").timestamp())

    events = {
        str(at(d, 10)): {"date": at(d, 10), "numerator": n, "denominator": m}
        for d, (n, m) in splits.items()
    }
    quote = {c: closes for c in ("open", "high", "low", "close")}
    result = {
        "meta": {
            "currency": "EUR",
            "exchangeTimezoneName": "Europe/Athens",
            "instrumentType": "EQUITY",
            "regularMarketPrice": closes[-1],
            "regularMarketTime": at(days[-1], 17),
            "priceHint": 2,
            "dataGranularity": "1d",
            "range": "max",
            "validRanges": ["max"],
        },
        "timestamp": [at(d, 10) for d in days],
        "events": {"splits": events},
        "indicators": {
            "quote": [{**quote, "volume": [100] * len(days)}],
            "adjclose": [{"adjclose": closes}],
        },
    }
    response = MagicMock(status_code=200, text="{}")
    response.json.return_value = {"chart": {"result": [result], "error": None}}
    return response


def test_a_split_on_a_day_without_a_price_keeps_its_date_with_the_real_yfinance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # yfinance's history() moves such a split onto the bar before it, which then
    # looks post-split already (NVDA 2001-09-12, PUM.DE 2019-06-10). Two splits
    # in one suspension would also become one.
    answer = chart(
        ["2024-01-02", "2024-01-03", "2024-01-10"],
        [10.0, 11.0, 12.0],
        {"2024-01-05": (2, 1), "2024-01-08": (1, 10)},
    )
    for name in ("get", "cache_get"):
        monkeypatch.setattr(yfinance.data.YfData, name, lambda *a, **k: answer)
    monkeypatch.setattr(yfinance.base.TickerBase, "_get_ticker_tz", lambda *a, **k: "Europe/Athens")
    provider = YahooProvider()
    start, end = datetime(2024, 1, 1, tzinfo=UTC), datetime(2024, 2, 1, tzinfo=UTC)

    splits = provider.get_actions(EXAE, start, end).splits
    bars = provider.get_history(EXAE, start, end, "1d")

    assert [(s.ex_date, s.ratio) for s in splits] == [
        (date(2024, 1, 5), 2.0),
        (date(2024, 1, 8), 0.1),
    ]
    assert [b.close for b in bars] == [2.0, 2.2, 12.0]  # before both: times 2, divided by 10
