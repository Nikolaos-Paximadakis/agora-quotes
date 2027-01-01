"""Consistent stock quotes over pluggable data sources.

import agora_quotes as aq
aq.get_quote("EXAE.AT")
aq.get_quotes(["AAPL", "ATHEX:EXAE"])
aq.get_history("AAPL", start="2026-01-01", interval="1d")
aq.get_actions("AAPL", start="2026-01-01")
async for q in aq.stream(["AAPL", "ATHEX:EXAE"]): ...
"""

from __future__ import annotations

from agora_quotes.errors import (
    AgoraQuotesError,
    ConfigurationError,
    InvalidSymbol,
    ProviderError,
    RateLimited,
    SymbolNotFound,
)
from agora_quotes.models import Bar, CorporateActions, Dividend, Interval, Quote, Split
from agora_quotes.registry import configure
from agora_quotes.service import get_actions, get_history, get_quote, get_quotes, stream
from agora_quotes.symbols import Symbol

__all__ = [
    "AgoraQuotesError",
    "Bar",
    "ConfigurationError",
    "CorporateActions",
    "Dividend",
    "Interval",
    "InvalidSymbol",
    "ProviderError",
    "Quote",
    "RateLimited",
    "Split",
    "Symbol",
    "SymbolNotFound",
    "configure",
    "get_actions",
    "get_history",
    "get_quote",
    "get_quotes",
    "stream",
]
