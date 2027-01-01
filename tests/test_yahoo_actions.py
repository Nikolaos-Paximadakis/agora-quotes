"""Splits and dividends from the Yahoo adapter."""

from datetime import date, datetime, timezone
from typing import Any
from unittest.mock import MagicMock, PropertyMock

import pandas as pd
import pytest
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


def fake(
    monkeypatch: pytest.MonkeyPatch, splits: Any, dividends: Any, price: float | None = 10.0
) -> None:
    ticker = MagicMock(info={"regularMarketPrice": price}, splits=splits, dividends=dividends)
    monkeypatch.setattr(yahoo.yf, "Ticker", lambda s: ticker)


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
    frame = series([("2024-11-24", 0.05), ("2025-11-24", 0.06)]).to_frame()
    frame["currency"] = ["USD", ""]
    fake(monkeypatch, splits=series([]), dividends=frame)
    dividends = YahooProvider().get_actions(EXAE, START, END).dividends
    assert [(d.amount, d.currency) for d in dividends] == [(0.05, "USD"), (0.06, None)]


def test_zero_and_missing_amounts_are_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [("2024-01-02", 0.0), ("2024-01-03", float("nan")), ("2024-01-04", 0.5)]
    fake(monkeypatch, splits=series([]), dividends=series(rows))
    dividends = YahooProvider().get_actions(EXAE, START, END).dividends
    assert [d.amount for d in dividends] == [0.5]


def test_a_known_stock_without_actions_is_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    fake(monkeypatch, splits=pd.Series(dtype=float), dividends=pd.Series(dtype=float))
    actions = YahooProvider().get_actions(EXAE, START, END)
    assert actions.splits == () and actions.dividends == ()


@pytest.mark.parametrize("unread", [None, pd.Series(dtype=float)], ids=["none", "empty"])
def test_an_unknown_symbol_is_not_found(monkeypatch: pytest.MonkeyPatch, unread: Any) -> None:
    fake(monkeypatch, splits=unread, dividends=unread, price=None)
    with pytest.raises(SymbolNotFound):
        YahooProvider().get_actions(EXAE, START, END)


@pytest.mark.parametrize("missing", ["splits", "dividends"])
def test_unreadable_actions_raise_instead_of_reading_as_none(
    monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    parts: dict[str, Any] = {
        "splits": series([("2022-03-16", 3.0)]),
        "dividends": series([("2022-03-16", 0.1)]),
    }
    fake(monkeypatch, **{**parts, missing: None})
    with pytest.raises(ProviderError, match="unavailable"):
        YahooProvider().get_actions(EXAE, START, END)


@pytest.mark.parametrize(
    ("vendor_exc", "expected"),
    [(YFRateLimitError(), RateLimited), (ConnectionError("boom"), ProviderError)],
)
def test_vendor_exceptions_are_wrapped(
    monkeypatch: pytest.MonkeyPatch, vendor_exc: Exception, expected: type[Exception]
) -> None:
    class Exploding:
        splits = PropertyMock(side_effect=vendor_exc)

    monkeypatch.setattr(yahoo.yf, "Ticker", lambda s: Exploding())
    with pytest.raises(expected) as exc:
        YahooProvider().get_actions(EXAE, START, END)
    assert exc.value.__cause__ is vendor_exc
