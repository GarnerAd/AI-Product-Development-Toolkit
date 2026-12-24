# Ensure the backend package is importable when pytest runs from `backend/`.
import os
import sys
import tempfile

# Tests must never write to the trading ledger. `database_url` defaults to the
# real SQLite file, and a route test that flips a flag persists into the account
# the bot trades from — one such test wrote the live-trading switch straight in.
# Set before `app` is imported, because Settings() reads the environment when it
# is constructed.
os.environ.setdefault(
    "DATABASE_URL",
    f"sqlite:///{os.path.join(tempfile.mkdtemp(prefix='neza-test-'), 'neza.db')}",
)

sys.path.insert(0, os.path.dirname(__file__))

import pytest  # noqa: E402

from types import SimpleNamespace  # noqa: E402

from app.brokers import PaperBroker  # noqa: E402


@pytest.fixture(autouse=True)
def _force_paper_broker(monkeypatch):
    """Never let unit tests reach a live broker (Alpaca/IBKR).

    The broker factory is read at runtime by `ExecutionAgent` and the kill-switch
    service, so patch those module-level references back to the in-process paper
    broker — regardless of any real API keys present in `.env`.
    """
    import app.agents.execution as execution_module
    import app.agents.manager as manager_module
    import app.services.broker_book as broker_book_module
    import app.services.control as control_module
    import app.services.market_data.bars as bars_module

    monkeypatch.setattr(execution_module, "get_broker", lambda: PaperBroker())
    # The position manager builds its own broker reference, so patching only the
    # execution agent left the live account reachable from any test that ran a
    # loop with the default manager — it would read real positions and try to arm
    # real stops.
    monkeypatch.setattr(manager_module, "get_broker", lambda: PaperBroker())
    monkeypatch.setattr(control_module, "get_broker", lambda: PaperBroker())
    monkeypatch.setattr(broker_book_module, "get_broker", lambda: PaperBroker())
    # Real bars need the network and change every day; tests keep the seeded
    # synthetic series so results stay reproducible. Empty keys make the bar
    # client a no-op even if something reaches it.
    monkeypatch.setattr(
        bars_module,
        "get_settings",
        lambda: SimpleNamespace(
            use_real_bars=False,
            alpaca_api_key="",
            alpaca_secret_key="",
            alpaca_market_data_feed="iex",
            alpaca_bars_feed="iex",
        ),
    )
    # Flags live in SQLite; tests must not read or write the real table.
    import app.services.flags as flags_module

    monkeypatch.setattr(flags_module, "get_flag", lambda name: None)
    monkeypatch.setattr(flags_module, "set_flag", lambda name, value: None)
    yield


@pytest.fixture(autouse=True)
def _force_offline_news(monkeypatch):
    """Never let unit tests depend on live RSS feeds.

    `MarketAnalystAgent` defaults to live headlines. Making every feed look
    unreachable keeps the suite offline and deterministic, and exercises the
    same synthetic fallback production uses when the network is down.
    """
    import app.agents.market_analyst as market_analyst
    import app.services.market_data.equity_research as equity_research_module
    import app.services.market_data.news_client as news_module
    from app.services.market_data.yfinance_client import ProviderUnavailable

    class _OfflineNews:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def headlines(self, count: int = 10, feeds=None):
            raise ProviderUnavailable("news feeds disabled in tests")

    monkeypatch.setattr(news_module, "NewsClient", _OfflineNews)
    monkeypatch.setattr(market_analyst, "_news_cache", None)
    # The analyst also reads per-symbol headlines from Alpaca; empty keys make
    # that a no-op whatever `.env` holds, and a fresh cache keeps one test's
    # headlines out of the next.
    monkeypatch.setattr(
        equity_research_module,
        "get_settings",
        lambda: SimpleNamespace(
            alpaca_api_key="",
            alpaca_secret_key="",
            alpaca_bars_feed="iex",
            alpaca_market_data_feed="iex",
        ),
    )
    monkeypatch.setattr(market_analyst, "_symbol_news_cache", {})
    # A configured FinBERT backend must not leak a model into the suite: force
    # the keyword path the same way an unconfigured install sees it.
    import app.services.market_data.news_signal as news_signal_module
    import app.services.market_data.news_sentiment as news_sentiment_module

    monkeypatch.setattr(news_signal_module, "_get_model_scorer", lambda: None)
    monkeypatch.setattr(news_sentiment_module, "get_scorer", lambda: None)
    yield