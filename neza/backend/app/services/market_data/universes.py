"""Instrument universes and display metadata for the MKTS screen."""
from __future__ import annotations

# (region code, name, yahoo symbol for the representative ETF/index)
REGIONS: list[tuple[str, str, str]] = [
    ("US", "United States", "SPY"),
    ("CA", "Canada", "EWC"),
    ("UK", "United Kingdom", "EWU"),
    ("EZ", "Eurozone", "EZU"),
    ("JP", "Japan", "EWJ"),
    ("CN", "China", "FXI"),
    ("KR", "South Korea", "EWY"),
    ("AU", "Australia", "EWA"),
]

# (symbol, name, unit) — "bps" is used for yield levels.
INDICES: list[tuple[str, str, str]] = [
    ("^GSPC", "S&P 500", "pct"),
    ("^NDX", "NASDAQ 100", "pct"),
    ("^DJI", "Dow Jones", "pct"),
    ("^RUT", "Russell 2000", "pct"),
    ("^STOXX50E", "STOXX 50", "pct"),
    ("^FTSE", "FTSE 100", "pct"),
    ("^N225", "Nikkei 225", "pct"),
    ("^HSI", "Hang Seng", "pct"),
    ("^AXJO", "ASX 200", "pct"),
    ("^TNX", "US 10Y Yield", "bps"),
    ("^VIX", "VIX", "pct"),
]

FX: list[tuple[str, str]] = [
    ("EUR/USD", "EURUSD=X"),
    ("USD/JPY", "JPY=X"),
    ("GBP/USD", "GBPUSD=X"),
    ("USD/CHF", "CHF=X"),
    ("AUD/USD", "AUDUSD=X"),
    ("USD/CAD", "CAD=X"),
    ("NZD/USD", "NZDUSD=X"),
    ("EUR/GBP", "EURGBP=X"),
    ("USD/CNY", "CNY=X"),
    ("USD/SEK", "SEK=X"),
    ("USD/NOK", "NOK=X"),
    ("USD/MXN", "MXN=X"),
]

COMMODITIES: list[tuple[str, str]] = [
    ("GC=F", "Gold"),
    ("CL=F", "WTI Crude"),
    ("BZ=F", "Brent Crude"),
    ("NG=F", "Natural Gas"),
    ("HG=F", "Copper"),
    ("SI=F", "Silver"),
    ("PL=F", "Platinum"),
    ("PA=F", "Palladium"),
    ("ZC=F", "Corn"),
    ("ZW=F", "Wheat"),
    ("KC=F", "Coffee"),
    ("SB=F", "Sugar"),
]

# (Yahoo symbol, display name) — cryptocurrencies trade continuously and are
# presented separately from commodity futures in the MKTS overview.
CRYPTO: list[tuple[str, str]] = [
    ("BTC-USD", "Bitcoin"),
    ("ETH-USD", "Ethereum"),
    ("SOL-USD", "Solana"),
    ("XRP-USD", "XRP"),
    ("BNB-USD", "BNB"),
    ("ADA-USD", "Cardano"),
    ("DOGE-USD", "Dogecoin"),
    ("AVAX-USD", "Avalanche"),
]

# (tenor, yahoo yield symbol) for the US Treasury curve.
CURVE: list[tuple[str, str]] = [
    ("3M", "^IRX"),
    ("5Y", "^FVX"),
    ("10Y", "^TNX"),
    ("30Y", "^TYX"),
]

# Constant-maturity yields from FRED, one series per tenor. Preferred over the
# yahoo symbols because they all arrive with the same observation date, so the
# curve cannot end up stitched from two different days (and ^IRX is a discount
# rate, not a CMT, so it sits a few bp off the true 3M yield).
CURVE_FRED: dict[str, str] = {
    "3M": "DGS3MO",
    "2Y": "DGS2",
    "5Y": "DGS5",
    "7Y": "DGS7",
    "10Y": "DGS10",
    "30Y": "DGS30",
}

_TENOR_ORDER = {"3M": 0, "2Y": 1, "5Y": 2, "7Y": 3, "10Y": 4, "30Y": 5}

# (display symbol, name, Yahoo symbol) for the top-bar ticker chips.  These are
# US-listed instruments so Alpaca's IEX stream can replace the fallback close
# with a live trade during market hours.
CHIPS: list[tuple[str, str, str]] = [
    ("SPY", "SPDR S&P 500 ETF", "SPY"),
    ("QQQ", "Invesco QQQ Trust", "QQQ"),
    ("AAPL", "Apple", "AAPL"),
    ("MSFT", "Microsoft", "MSFT"),
    ("NVDA", "NVIDIA", "NVDA"),
    ("TSLA", "Tesla", "TSLA"),
]

# (display symbol, name, Yahoo symbol) for crypto chips. The display form keeps
# Alpaca's PAIR/USD spelling so a tape cell maps 1:1 to the streamed symbol, and
# the Yahoo form is only the fallback used when the crypto stream is offline.
CRYPTO_CHIPS: list[tuple[str, str, str]] = [
    ("BTC/USD", "Bitcoin", "BTC-USD"),
    ("ETH/USD", "Ethereum", "ETH-USD"),
    ("SOL/USD", "Solana", "SOL-USD"),
    ("XRP/USD", "XRP", "XRP-USD"),
]

# (series id, name, unit, kind) — kind "yoy" adds a 12-month % change.
MACRO: list[tuple[str, str, str, str]] = [
    ("UNRATE", "Unemployment Rate", "%", "level"),
    ("CPIAUCSL", "Consumer Price Index", "index", "yoy"),
    ("GDPC1", "Real GDP", "USD bn", "level"),
    ("FEDFUNDS", "Fed Funds Target", "%", "level"),
    ("DGS10", "10Y Treasury", "%", "level"),
    ("PAYEMS", "Nonfarm Payrolls", "000s", "level"),
]