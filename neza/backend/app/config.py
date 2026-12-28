"""Application settings.

`Settings` is the single place that reads process configuration. Everything in
the codebase — the API, the data providers, the brokers, and the agents — reads
from this typed object rather than calling `os.getenv` directly, which keeps
key loading auditable and testable.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from .schemas.agent import DEFAULT_OPTION_PREMIUM_PCT, DEFAULT_OPTIONS_EXPOSURE_PCT


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(Path(__file__).resolve().parents[2] / ".env"),  # neza/.env (CWD-independent)
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- product -------------------------------------------------------
    app_name: str = "Neza"
    app_version: str = "0.1.0"
    environment: str = "development"

    # --- server --------------------------------------------------------
    api_host: str = "127.0.0.1"
    api_port: int = 8000
    # Shared secret for /api and /ws. The server binds 0.0.0.0 so a phone can
    # load the built dashboard from it, which also puts the order-placing routes
    # on the Wi-Fi; this is what stands between the two. Empty means the API
    # answers anyone (the pre-token behaviour) and the startup log warns about
    # it. Generate one with `make token`, or:
    #   python3 -c "import secrets; print(secrets.token_urlsafe(32))"
    api_token: str = ""
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    # The `app.*` logger tree. INFO is the level the loop's own diagnostics are
    # written at — a skipped tick, a re-armed stop, a dropped audit write — and
    # with no handler configured none of them were ever printed, which is how a
    # nine-hour gap in the loop left no line in any log. Set DEBUG for the
    # per-position detail, WARNING to quieten it.
    log_level: str = "INFO"

    # --- persistence ---------------------------------------------------
    # Absolute on purpose. It used to be `sqlite:///./neza.db`, which is resolved
    # against the working directory — so `make serve` (cwd=backend) and a manual
    # `uvicorn` from the project root wrote to *different* files. Two trade
    # histories, two kill switches, and a halt set in one was invisible to the
    # other. The default points at backend/neza.db, where the live ledger already
    # lives, and DATABASE_URL still overrides it.
    database_url: str = f"sqlite:///{Path(__file__).resolve().parents[1] / 'neza.db'}"

    # --- scheduler ------------------------------------------------------
    enable_scheduler: bool = False
    # Minutes between autonomous loop cycles. The old cadence was three fixed
    # times a day (open, midday, close), which meant a 2.5R target could be
    # reached and given back without the system ever looking. 0 disables the
    # recurring tick and leaves only the fixed open/close jobs.
    loop_interval_minutes: int = 15
    # Restrict the recurring tick to US equity hours. Off by default: crypto
    # trades 24/7, and the risk gate already refuses an equity order outside a
    # session, so a weekend tick is how the book keeps being managed.
    loop_market_hours_only: bool = False
    # Minutes between exit-only reviews of the open book. The manager is cheap —
    # marks from the quotes that are already streaming plus one chain read per
    # option expiry — while a full cycle re-runs every strategy backtest and the
    # news model. So the premium stop and the +1R bank run on this cadence, and
    # the entry search stays on `loop_interval_minutes`. 0 disables the fast tick
    # and leaves exits on the loop cadence alone.
    exit_interval_minutes: int = 1
    # Drive price series from real Alpaca daily bars instead of the
    # deterministic synthetic generator. Off only in tests, where
    # reproducibility matters more than realism.
    use_real_bars: bool = True

    # --- safety --------------------------------------------------------
    # PAPER | BACKTEST | LIVE. LIVE additionally requires ENABLE_LIVE=true
    # and a minimum number of paper-trading days in the database (enforced
    # later by the broker/risk layer, not here).
    trading_mode: Literal["PAPER", "BACKTEST", "LIVE"] = "PAPER"
    enable_live: bool = False
    # Minutes the loop stands down from a symbol the operator closed by hand on
    # the dashboard (services/overrides). Without it the next cycle reads the
    # same signal, finds nothing held and buys the name straight back. 0 turns
    # the stand-down off; the close itself still happens.
    manual_close_block_minutes: int = 480

    @field_validator("trading_mode", mode="before")
    @classmethod
    def _normalize_trading_mode(cls, value: object) -> object:
        """Accept 'paper' or ' Live ' but still reject anything unknown."""
        return value.strip().upper() if isinstance(value, str) else value

    # --- data providers (filled in later phases) -----------------------
    fred_api_key: str = ""
    news_api_key: str = ""

    # --- LLM (advisory only: summaries and briefs) ----------------------
    # Any OpenAI-compatible /chat/completions endpoint works. The defaults
    # point at DeepSeek; set LLM_BASE_URL + LLM_MODEL + LLM_API_KEY to use
    # OpenAI, Together, Groq, a local Ollama/vLLM server, etc.
    # `llm_api_key` falls back to `deepseek_api_key`, so existing installs
    # keep working with only DEEPSEEK_API_KEY set. A loopback endpoint
    # (Ollama, vLLM, LM Studio) needs no key at all.
    llm_api_key: str = ""
    llm_base_url: str = "https://api.deepseek.com"
    llm_model: str = "deepseek-chat"
    # Seconds to wait. Local servers get a floor of LOCAL_TIMEOUT because a
    # cold model load takes ~30s and a shorter timeout guarantees a fallback.
    llm_timeout: float = 15.0
    deepseek_api_key: str = ""

    # --- news sentiment -------------------------------------------------
    # "" or "keyword" keeps the deterministic keyword counter (offline-safe).
    # "finbert-onnx" loads an ONNX FinBERT from `news_sentiment_model_dir`
    # (default backend/.cache/finbert-onnx) via onnxruntime — no torch.
    # "finbert-torch" loads a transformers pipeline from the same directory,
    # or from `news_sentiment_model_id` when the directory has no weights.
    # Any load failure degrades to keyword counting automatically.
    news_sentiment_backend: str = ""
    news_sentiment_model_dir: str = ""
    news_sentiment_model_id: str = "ProsusAI/finbert"

    # Sharpe and alpha are computed against cash-as-risk-free unless this is
    # set. Kept at 0.0 by default because the gate's thresholds (Sharpe >= 1.0,
    # deflated > 1.0) were calibrated on the raw ratio; raising it is a
    # deliberate tightening of every backtest, not a formatting change.
    backtest_risk_free_rate: float = 0.0

    # Gate thresholds. `backtest_min_deflated_sharpe` is the excess over the
    # best-of-N luck bar and carries the strictness the gate had before the
    # probability was introduced; `backtest_min_dsr` is the same statistic as a
    # probability (BTST's "Deflated Sharpe"), so both screens reject on
    # identical evidence. At the default 1.0 excess the probability test never
    # binds, which is why enabling it changed no decisions.
    backtest_min_deflated_sharpe: float = 1.0
    backtest_min_dsr: float = 0.95

    # Screens shared by every gate verdict. The equity defaults are the
    # original hardcoded values, so nothing changes unless deliberately set.
    backtest_max_drawdown: float = 0.20
    backtest_min_oos_sharpe: float = 0.0
    backtest_min_wf_ratio: float = 0.50

    # --- crypto gate (day-trading tolerance) ---------------------------
    # Crypto moves several times an equity's vol, so the equity-calibrated
    # screens can never pass on a crypto breakout (BTC failed on the drawdown
    # screen alone: -27% vs the -20% cap) and the only 24/7 asset class sat
    # idle. Looser per-class bars on purpose: live positions are still
    # stop-sized (~0.25% NAV per 1R), so a loose backtest screen is not a
    # loose position.
    backtest_crypto_min_deflated_sharpe: float = 0.25
    backtest_crypto_min_dsr: float = 0.60
    backtest_crypto_max_drawdown: float = 0.45  # fraction; 0.45 = 45%
    backtest_crypto_min_oos_sharpe: float = -0.05
    backtest_crypto_min_wf_ratio: float = 0.33

    # A candidate may only be approved on real Alpaca daily bars. `universe`
    # falls back to a seeded random walk when bars are unavailable, and a
    # random walk can pass a momentum gate by luck; the gate therefore refuses
    # to approve anything whose history was not real.
    backtest_require_real_data: bool = True

    # Round-trip cost per unit traded, in basis points (slippage; Alpaca charges
    # no equity commission, crypto's cost is the spread). One number per asset
    # class instead of a single global constant, because crypto's spread is
    # several times an equity's.
    backtest_equity_cost_bps: float = 5.0
    backtest_crypto_cost_bps: float = 25.0

    # Basket (multi-symbol) strategies trade several legs per cycle. Off until
    # the first basket strategy clears the gate on real data.
    basket_enabled: bool = True

    # --- qlib research model --------------------------------------------
    # Microsoft qlib runs from its own virtualenv (`make qlib-venv` builds
    # backend/.venv-qlib): its dependency list — mlflow, jupyter, cvxpy — would
    # otherwise fight the versions the API is pinned to. The API never imports
    # qlib; it runs a script in that interpreter as a subprocess. With no venv
    # the Model endpoint answers `ready: false` with the command to run, rather
    # than the API failing to boot.
    qlib_enabled: bool = True
    qlib_python: str = ""            # default: backend/.venv-qlib/bin/python
    qlib_cache_dir: str = ""         # default: backend/.cache/qlib
    qlib_horizon_days: int = 5       # label: forward return over this many sessions
    # A cross-section thinner than this is not a panel: eight names is already
    # the floor below which a rank correlation is a coin toss.
    qlib_min_names: int = 8
    qlib_train_days: int = 252       # walk-forward training window, sessions
    qlib_retrain_every: int = 21     # sessions between refits
    qlib_timeout_seconds: float = 600.0

    # Selection pressure, as a bankroll in R per rule (`services/stake`): a rule
    # that loses its stake is switched off, one that doubles it can fund a
    # challenger, and the stake scales the size of every bet it takes. Off
    # returns the loop to "approved once, trades forever at the same size".
    stake_enforce: bool = True

    # Options (long calls and puts). On: the loop may express a long idea in a
    # contract, and RiskLimits.options_enabled is on too. The pair is kept as two
    # switches so an account can still be taken out of options from either end —
    # this flag per deployment, the limits block per risk profile — without a
    # code change. Both must be true for a single option order to be sent.
    options_enabled: bool = True

    # The two money caps on the option sleeve, as fractions of NAV, read into
    # `RiskLimits.max_option_premium_pct` / `.max_options_exposure_pct`. They are
    # settings and not just schema defaults because they are the one pair of
    # option numbers an operator has a reason to move: a per-idea budget is a
    # *percentage* of NAV, so on a small account 2% is less than the price of any
    # listed contract and the sleeve is silent by arithmetic, not by refusal.
    # Setting `OPTIONS_MAX_PREMIUM_PCT` higher is therefore how a small book arms
    # options without a code edit — and it is also the real money at risk on one
    # idea, since a long option can lose the whole debit. The confidence factor
    # in `exit_plan.option_premium_budget` means the debit actually spent is
    # 0.6–1.0 of this cap, so a contract needs the cap to clear it by that much.
    options_max_premium_pct: float = DEFAULT_OPTION_PREMIUM_PCT
    options_max_exposure_pct: float = DEFAULT_OPTIONS_EXPOSURE_PCT

    # --- alerts (email + Telegram) --------------------------------------
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    alert_email_to: str = ""
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""

    # --- brokers -------------------------------------------------------
    alpaca_api_key: str = ""
    alpaca_secret_key: str = ""
    # Alpaca issues keys per venue: a paper key answers 401 on the live host and
    # a live key answers 401 on the paper host. Moving the bot between accounts
    # therefore has to move the key pair too, or the switch breaks the venue it
    # leaves behind. ALPACA_API_KEY/SECRET_KEY stay the default pair; these two
    # pairs, when both halves are set, override for the venue in use.
    alpaca_paper_api_key: str = ""
    alpaca_paper_secret_key: str = ""
    alpaca_live_api_key: str = ""
    alpaca_live_secret_key: str = ""
    alpaca_paper: bool = True
    alpaca_market_data_feed: str = "iex"
    # Historical bars feed. SIP is the consolidated tape, so volume and prices
    # are market-wide. The IEX feed only sees one venue: JNJ shows ~322k shares
    # a day on IEX against ~7.85M consolidated, which is enough to fail a
    # liquidity screen that is calibrated in consolidated shares.
    alpaca_bars_feed: str = "sip"
    # The streamed tape covers the whole equity-side tradable universe (equities
    # plus the index, commodity, FX and region ETFs the loop trades as macro
    # proxies), so `live_market` sizes every order off a live price instead of
    # yesterday's close. 28 symbols: Alpaca Basic caps a stream at 30.
    alpaca_market_data_symbols: str = (
        "SPY,QQQ,AAPL,MSFT,NVDA,TSLA,DIA,IWM,GLD,SLV,USO,UNG,DBC,DBA,"
        "UUP,FXE,FXY,FXB,FXF,FXA,FXC,EWC,EWU,EZU,EWJ,FXI,EWY,EWA"
    )
    # Crypto trades 24/7, so these keep the tape moving outside US hours.
    # Alpaca's crypto symbol format is PAIR/USD.
    alpaca_crypto_symbols: str = "BTC/USD,ETH/USD,SOL/USD,XRP/USD,ADA/USD,DOGE/USD,AVAX/USD"

    ibkr_host: str = "127.0.0.1"
    ibkr_port: int = 7497
    ibkr_client_id: int = 1

    @property
    def cors_origin_list(self) -> list[str]:
        """Parse the comma-separated CORS origins into a list."""
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    def alpaca_keys(self, live: bool) -> tuple[str, str]:
        """The Alpaca key pair for the venue the runtime switch is pointed at.

        The override pair only applies when both halves are set: a half-filled
        override would pair a live key with a paper secret and produce a 401
        that looks like a bad account rather than a bad `.env`.
        """
        override = (
            (self.alpaca_live_api_key.strip(), self.alpaca_live_secret_key.strip())
            if live
            else (self.alpaca_paper_api_key.strip(), self.alpaca_paper_secret_key.strip())
        )
        if override[0] and override[1]:
            return override
        return self.alpaca_api_key.strip(), self.alpaca_secret_key.strip()

    @property
    def alpaca_market_data_symbol_list(self) -> list[str]:
        """Return a unique, upper-case watchlist suitable for Alpaca Basic's limit."""
        symbols = [symbol.strip().upper() for symbol in self.alpaca_market_data_symbols.split(",")]
        return list(dict.fromkeys(symbol for symbol in symbols if symbol))[:30]

    @property
    def alpaca_crypto_symbol_list(self) -> list[str]:
        """Return the crypto pairs to stream, keeping the PAIR/USD form intact."""
        pairs = [pair.strip().upper() for pair in self.alpaca_crypto_symbols.split(",")]
        return list(dict.fromkeys(pair for pair in pairs if "/" in pair))


@lru_cache
def get_settings() -> Settings:
    """Return a process-wide cached Settings instance."""
    return Settings()


def option_limit_overrides() -> dict[str, float]:
    """The option money caps as `RiskLimits` keyword arguments.

    One function so the risk gate and the manual-order gate cannot disagree
    about the number: both build their `RiskLimits` through it, and the value
    they get is the environment's, not a literal. Read once at agent
    construction, so a change to `OPTIONS_MAX_PREMIUM_PCT` in `.env` lands on
    the next restart rather than on the next cycle.
    """
    settings = get_settings()
    return {
        "max_option_premium_pct": settings.options_max_premium_pct,
        "max_options_exposure_pct": settings.options_max_exposure_pct,
    }