import pytest

from agora_quotes import InvalidSymbol
from agora_quotes.providers import eodhd, twelvedata
from agora_quotes.providers.yahoo import yahoo_symbol
from agora_quotes.symbols import YAHOO_SUFFIXES, Symbol, parse


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("ATHEX:EXAE", Symbol("EXAE", "ATHEX")),
        ("athex:exae", Symbol("EXAE", "ATHEX")),
        ("EXAE.AT", Symbol("EXAE", "ATHEX")),
        (" exae.at ", Symbol("EXAE", "ATHEX")),
        ("NASDAQ:AAPL", Symbol("AAPL", "NASDAQ")),
        ("AAPL", Symbol("AAPL")),
        ("BRK.B", Symbol("BRK.B")),  # unknown suffix: stays a plain ticker
        ("VOD.L", Symbol("VOD", "LSE")),
        ("SAP.DE", Symbol("SAP", "XETRA")),
        ("VOLV-B.ST", Symbol("VOLV-B", "STO")),
        ("MC.PA", Symbol("MC", "PAR")),
        ("NOVO-B.CO", Symbol("NOVO-B", "CPH")),
        ("EQNR.OL", Symbol("EQNR", "OSL")),
    ],
)
def test_parse(raw: str, expected: Symbol) -> None:
    assert parse(raw) == expected


@pytest.mark.parametrize("raw", ["", "  ", "FOO:BAR", "ATHEX:", ".AT", "AA PL", "A$"])
def test_parse_rejects(raw: str) -> None:
    with pytest.raises(InvalidSymbol):
        parse(raw)


def test_invalid_symbol_is_also_value_error() -> None:
    with pytest.raises(ValueError):
        parse("FOO:BAR")


@pytest.mark.parametrize(
    ("symbol", "canonical", "yahoo"),
    [
        (Symbol("EXAE", "ATHEX"), "ATHEX:EXAE", "EXAE.AT"),
        (Symbol("AAPL", "NASDAQ"), "NASDAQ:AAPL", "AAPL"),
        (Symbol("AAPL"), "AAPL", "AAPL"),
        (Symbol("VOD", "LSE"), "LSE:VOD", "VOD.L"),
        (Symbol("VOLV-B", "STO"), "STO:VOLV-B", "VOLV-B.ST"),
        (Symbol("MC", "PAR"), "PAR:MC", "MC.PA"),
        (Symbol("NOVO-B", "CPH"), "CPH:NOVO-B", "NOVO-B.CO"),
        (Symbol("EQNR", "OSL"), "OSL:EQNR", "EQNR.OL"),
    ],
)
def test_formatting(symbol: Symbol, canonical: str, yahoo: str) -> None:
    assert str(symbol) == canonical
    assert yahoo_symbol(symbol) == yahoo


def test_every_exchange_is_mapped_by_every_provider() -> None:
    """An exchange added to the parser but not to an adapter fails only when that adapter runs."""
    known = set(YAHOO_SUFFIXES)
    assert set(twelvedata.MIC_CODES) == known
    assert set(eodhd.EXCHANGE_CODES) == known
    assert set(eodhd.TIMEZONES) == set(eodhd.EXCHANGE_CODES.values())
