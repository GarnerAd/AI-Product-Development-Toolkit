"""Portfolio manager (Phase 12): persist, price and analyse portfolios.

Two kinds of portfolio share one analysis path:

* ``@broker`` — the live Alpaca paper account, materialised on demand from the
  broker book (never copied into the DB). This is where the trading bot's
  holdings surface automatically.
* named portfolios — manual/CSV ledgers persisted in `portfolios` + friends.

All risk numbers come from the *actual* held symbols' daily history aligned on
common dates, so a crypto/equity mix is measured on the equity calendar.
"""
from __future__ import annotations

import datetime as dt
import math

import numpy as np
import pandas as pd

from ..market_data.bars import bar_symbol, daily_closes
from ..universe import TRADABLE
from . import coverage
from .var import portfolio_returns, var_methods

BENCHMARK = "SPY"
BROKER_KEY = "@broker"
MIN_OBS = 40  # below this, quantile estimates are noise

# Sector labels feed the allocation donut and the sector-cap limit. Crypto is
# its own sleeve; anything outside the tradable universe is "Other".
_SECTOR: dict[str, str] = {sym: sector for sym, sector in TRADABLE}


def _sector(normalized_symbol: str, asset_class: str | None) -> str:
    if asset_class and asset_class.lower() == "crypto":
        return "Crypto"
    return _SECTOR.get(normalized_symbol, "Other")


def _norm_symbol(symbol: str, asset_class: str | None = None) -> str:
    return bar_symbol(symbol.upper(), asset_class)


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def _analyze(holdings: list[dict], nav: float, cash: float) -> dict:
    """Holdings are {symbol(bars), quantity, avg_price, last_price, market_value,
    asset_class, sector}. Returns everything the Overview tab needs."""
    if nav <= 0:
        return {"empty": True, "note": "No net asset value to measure."}

    closes = daily_closes([h["symbol"] for h in holdings] + [BENCHMARK])
    usable = [h for h in holdings if h["symbol"] in closes and len(closes[h["symbol"]]) >= MIN_OBS]
    # A holding without enough history (a newly listed option, most often) is
    # not measured — say so, with its weight, rather than letting the book read
    # as fully covered.
    left_out = coverage.excluded(
        [(h["symbol"], h["market_value"]) for h in holdings], closes, nav, MIN_OBS
    )
    if not usable or not closes.get(BENCHMARK) is not None:
        note = "No usable price history for the held symbols."
        detail = coverage.excluded_note(left_out)
        return {
            "empty": True,
            "note": f"{note} {detail}".strip(),
            "excluded": left_out,
        }

    frame = pd.DataFrame({h["symbol"]: closes[h["symbol"]] for h in usable})
    frame[BENCHMARK] = closes[BENCHMARK]
    returns = frame.dropna().pct_change().dropna()
    nobs = len(returns)
    if nobs < MIN_OBS:
        detail = coverage.excluded_note(left_out)
        return {
            "empty": True,
            "note": f"Only {nobs} aligned observations — too few. {detail}".strip(),
            "excluded": left_out,
        }

    symbols = [h["symbol"] for h in usable]
    weights = np.array([h["market_value"] / nav for h in usable])
    pr = returns[symbols].values @ weights
    bench = returns[BENCHMARK].values

    # Volatility: straight annualised std and an EWMA (halflife ~ a quarter).
    ann_std = float(pr.std(ddof=1) * math.sqrt(252))
    ann_ewma = float(pd.Series(pr).ewm(halflife=63).std().iloc[-1] * math.sqrt(252)) if nobs else 0.0

    # Beta and tracking error of the portfolio against the benchmark.
    bench_var = float(returns[BENCHMARK].var(ddof=1))
    beta = float(np.cov(pr, bench, ddof=1)[0, 1] / bench_var) if bench_var > 0 else None
    tracking_error = float((pr - bench).std(ddof=1) * math.sqrt(252)) if nobs > 1 else 0.0

    # VaR: reuse the existing parametric / historical machinery.
    methods = var_methods(returns[symbols], weights=weights, nav=nav)
    var95 = {}
    for m in methods:
        if m["confidence"] == 0.95 and m["method"] in ("parametric", "historical"):
            var95[m["method"]] = m

    # Exposure vs NAV.
    long_exp = sum(max(h["market_value"], 0.0) for h in holdings) / nav
    short_exp = sum(min(h["market_value"], 0.0) for h in holdings) / nav
    gross = long_exp + abs(short_exp)
    net = long_exp + short_exp

    # YTD time-weighted return (linked daily returns since Jan 1).
    year_start = pd.Timestamp(dt.date.today().year, 1, 1).tz_localize(None)
    returns.index = pd.to_datetime(returns.index).tz_localize(None)
    ytd = returns[returns.index >= year_start]
    ytd_ret = float(np.prod(1.0 + (returns.loc[ytd.index, symbols].values @ weights))) - 1.0 if len(ytd) else None
    bench_ytd = float(np.prod(1.0 + returns.loc[ytd.index, BENCHMARK].values)) - 1.0 if len(ytd) else None

    # Chart series: cumulative equity, benchmark rebased to the same start.
    eq = nav * np.cumprod(1.0 + pr)
    bench_eq = nav * np.cumprod(1.0 + bench)
    relative = eq / bench_eq * 100.0
    drawdown = eq / np.maximum.accumulate(eq) - 1.0

    return {
        "empty": False,
        "observations": nobs,
        "note": coverage.excluded_note(left_out) or None,
        "excluded": left_out,
        "vol_std": round(ann_std, 4),
        "vol_ewma": round(ann_ewma, 4),
        "beta": round(beta, 3) if beta is not None else None,
        "tracking_error": round(tracking_error, 4),
        "var95": var95,
        "exposure": {
            "gross": round(gross, 4),
            "net": round(net, 4),
            "long": round(long_exp, 4),
            "short": round(short_exp, 4),
        },
        "ytd_return": round(ytd_ret, 4) if ytd_ret is not None else None,
        "bench_ytd": round(bench_ytd, 4) if bench_ytd is not None else None,
        "series": {
            "dates": [d.strftime("%Y-%m-%d") for d in returns.index],
            "equity": [round(float(x), 2) for x in eq],
            "benchmark": [round(float(x), 2) for x in bench_eq],
            "relative": [round(float(x), 2) for x in relative],
            "drawdown": [round(float(x), 4) for x in drawdown],
        },
    }


# PORT limits, imported from the risk schema so the portfolio screen and the
# RiskAgent share one source of truth (they must never drift apart).
from ...schemas.agent import SECTOR_CAP, SINGLE_NAME_CAP  # noqa: E402


def _normalize(positions: list) -> list[dict]:
    """Broker PositionViews → analysis-ready holding dicts."""
    out: list[dict] = []
    for p in positions:
        asset_class = getattr(p, "asset_class", None)
        symbol = _norm_symbol(p.symbol, asset_class)
        out.append(
            {
                "raw": p.symbol,
                "symbol": symbol,
                "quantity": p.quantity,
                "avg_price": p.avg_entry_price,
                "last_price": p.last_price,
                "market_value": p.market_value,
                "unrealized": getattr(p, "unrealized_pl", 0.0),
                "asset_class": asset_class,
                "sector": _sector(symbol, asset_class),
            }
        )
    return out


def _limits(holdings: list[dict], nav: float) -> list[dict]:
    if nav <= 0:
        return []
    breaches: list[dict] = []
    for h in holdings:
        w = h["market_value"] / nav
        if w > SINGLE_NAME_CAP:
            breaches.append(
                {"limit": "single-name", "symbol": h["raw"], "weight": round(w, 4), "cap": SINGLE_NAME_CAP}
            )
    sectors: dict[str, float] = {}
    for h in holdings:
        sectors[h["sector"]] = sectors.get(h["sector"], 0.0) + h["market_value"]
    for sector, mv in sectors.items():
        w = mv / nav
        if w > SECTOR_CAP:
            breaches.append({"limit": "sector", "sector": sector, "weight": round(w, 4), "cap": SECTOR_CAP})
    return breaches


def _allocation(holdings: list[dict], nav: float) -> dict:
    if nav <= 0:
        return {"group": "sector", "by": []}
    by_sector: dict[str, float] = {}
    by_class: dict[str, float] = {}
    by_currency: dict[str, float] = {}
    for h in holdings:
        w = h["market_value"] / nav
        by_sector[h["sector"]] = by_sector.get(h["sector"], 0.0) + w
        by_class[h["asset_class"] or "Other"] = by_class.get(h["asset_class"] or "Other", 0.0) + w
        by_currency["USD" if (h["asset_class"] != "crypto") else "CRYPTO-USD"] = by_currency.get(
            "USD" if (h["asset_class"] != "crypto") else "CRYPTO-USD", 0.0
        ) + w
    return {
        "group": "sector",
        "by": [
            {"name": k, "weight": round(v, 4)}
            for k, v in sorted(by_sector.items(), key=lambda kv: -kv[1])
        ],
        "by_class": [
            {"name": k, "weight": round(v, 4)}
            for k, v in sorted(by_class.items(), key=lambda kv: -kv[1])
        ],
        "by_currency": [
            {"name": k, "weight": round(v, 4)}
            for k, v in sorted(by_currency.items(), key=lambda kv: -kv[1])
        ],
    }


def _assemble(key: str, name: str, source: str, account, holdings: list[dict], nav: float, cash: float, analysis: dict, realized: float = 0.0) -> dict:
    from ..market_data.calendar import session_countdowns

    unrealized = sum(h["unrealized"] for h in holdings)
    classes = sorted({h["asset_class"] or "Other" for h in holdings})
    cds = session_countdowns()

    return {
        "key": key,
        "name": name,
        "source": source,
        "currency": getattr(account, "currency", "USD") or "USD",
        "as_of": now_iso(),
        "empty": analysis.get("empty", False),
        "note": analysis.get("note"),
        "kpis": {
            "nav": {"value": round(nav, 2), "holdings": round(nav - cash, 2), "cash": round(cash, 2)},
            "today": {"abs": account.day_pl, "pct": account.day_pl_pct},
            "unrealized": {"abs": round(unrealized, 2), "pct": round(unrealized / nav, 4) if nav else 0.0},
            "realized_ytd": {"abs": round(realized, 2), "dividends": 0.0},
            "ytd_return": {"value": analysis.get("ytd_return"), "benchmark": analysis.get("bench_ytd")},
            "volatility": {"ewma": analysis.get("vol_ewma"), "std": analysis.get("vol_std")},
            "var_95": analysis.get("var95", {}),
            "beta": analysis.get("beta"),
            "tracking_error": analysis.get("tracking_error"),
            "exposure": analysis.get("exposure"),
            "positions": {
                "count": len(holdings),
                "asset_classes": classes,
                "currencies": ["USD"] + (["CRYPTO-USD"] if "crypto" in classes else []),
            },
        },
        "limits": _limits(holdings, nav),
        "allocation": _allocation(holdings, nav),
        "status": {"feeds_open": sum(1 for c in cds if c.is_open), "markets_closed": sum(1 for c in cds if not c.is_open)},
        "series": analysis.get("series", {"dates": [], "equity": [], "benchmark": [], "relative": [], "drawdown": []}),
        "positions": [
            {
                "symbol": h["raw"],
                "quantity": round(h["quantity"], 6),
                "avg_price": round(h["avg_price"], 4),
                "last_price": round(h["last_price"], 4),
                "market_value": round(h["market_value"], 2),
                "weight": round(h["market_value"] / nav, 4) if nav else 0.0,
                "unrealized": round(h["unrealized"], 2),
                "sector": h["sector"],
                "asset_class": h["asset_class"] or "Other",
            }
            for h in holdings
        ],
        "observations": analysis.get("observations"),
        "excluded": analysis.get("excluded", []),
    }


def _broker_display_name() -> str:
    """'Alpaca Paper' or 'Alpaca Live' — the venue the broker is on right now."""
    from ...brokers.base import get_broker

    try:
        live = bool(getattr(get_broker(), "live_enabled", False))
    except Exception:
        live = False
    return "Alpaca Live" if live else "Alpaca Paper"


def broker_overview() -> dict:
    """The live Alpaca account, materialised on demand."""
    from .. import broker_book
    from ...brokers.base import BrokerUnavailable

    try:
        book = broker_book.snapshot()
    except BrokerUnavailable:
        return {"key": BROKER_KEY, "name": _broker_display_name(), "source": "broker", "empty": True, "error": "broker unavailable"}
    account = book["account"]
    # `owned`: the portfolio is the account's, not the close-button's list.
    holdings = _normalize(book["owned"])
    nav = float(account.equity or 0.0)
    cash = float(account.cash or 0.0)
    analysis = _analyze(holdings, nav, cash)
    return _assemble(BROKER_KEY, _broker_display_name(), "broker", account, holdings, nav, cash, analysis)


def list_portfolios() -> list[dict]:
    """The reserved broker portfolio plus every persisted one."""
    from ...db import get_session
    from ...db.models import Portfolio, PortfolioPosition

    rows = [{"key": BROKER_KEY, "name": _broker_display_name(), "source": "broker", "currency": "USD", "positions": None}]
    session = get_session()
    try:
        for p in session.query(Portfolio).order_by(Portfolio.name).all():
            n = session.query(PortfolioPosition).filter_by(portfolio_id=p.id).count()
            rows.append({"key": p.name, "name": p.name, "source": "manual", "currency": p.currency, "positions": n})
    finally:
        session.close()
    return rows


def create_portfolio(name: str) -> dict:
    from ...db import get_session
    from ...db.models import Portfolio

    name = (name or "").strip()
    if not name or name == BROKER_KEY:
        return {"error": "invalid name"}
    session = get_session()
    try:
        if session.query(Portfolio).filter_by(name=name).one_or_none():
            return {"error": "already exists"}
        session.add(Portfolio(name=name, created_at=dt.datetime.now(dt.timezone.utc)))
        session.commit()
        return {"key": name, "name": name, "source": "manual"}
    finally:
        session.close()


def delete_portfolio(name: str) -> dict:
    from ...db import get_session
    from ...db.models import CashEntry, Portfolio, PortfolioPosition, PortfolioTransaction, TaxLot

    if name == BROKER_KEY:
        return {"error": "the broker account cannot be deleted"}
    session = get_session()
    try:
        row = session.query(Portfolio).filter_by(name=name).one_or_none()
        if row is None:
            return {"error": "not found"}
        for model in (PortfolioPosition, TaxLot, PortfolioTransaction, CashEntry):
            session.query(model).filter_by(portfolio_id=row.id).delete()
        session.delete(row)
        session.commit()
        return {"deleted": name}
    finally:
        session.close()


def import_csv(name: str, csv_text: str) -> dict:
    """`symbol,quantity[,avg_price]` rows → positions + FIFO lots. Atomic."""
    from ...db import get_session
    from ...db.models import Portfolio, PortfolioPosition, TaxLot

    session = get_session()
    try:
        row = session.query(Portfolio).filter_by(name=name).one_or_none()
        if row is None:
            return {"error": "not found"}
        parsed: list[tuple[str, float, float]] = []
        for line_no, line in enumerate(csv_text.splitlines(), start=1):
            line = line.strip()
            if not line or line.startswith("#") or line.lower().startswith("symbol"):
                continue
            parts = [p.strip() for p in line.split(",")]
            if len(parts) < 2:
                return {"error": f"line {line_no}: expected symbol,quantity"}
            try:
                qty = float(parts[1])
                avg = float(parts[2]) if len(parts) > 2 and parts[2] else 0.0
                if qty <= 0:
                    return {"error": f"line {line_no}: quantity must be positive"}
                parsed.append((parts[0].upper(), qty, avg))
            except ValueError:
                return {"error": f"line {line_no}: bad number"}
        session.query(PortfolioPosition).filter_by(portfolio_id=row.id).delete()
        session.query(TaxLot).filter_by(portfolio_id=row.id).delete()
        for symbol, qty, avg in parsed:
            session.add(PortfolioPosition(portfolio_id=row.id, symbol=symbol, quantity=qty, avg_price=avg))
            session.add(TaxLot(portfolio_id=row.id, symbol=symbol, quantity=qty, cost_price=avg, acquired_at=dt.datetime.now(dt.timezone.utc)))
        session.commit()
        return {"imported": len(parsed), "portfolio": name}
    finally:
        session.close()


def _persisted_holdings(session, portfolio_id: int) -> list[dict]:
    from ...db.models import PortfolioPosition

    rows = session.query(PortfolioPosition).filter_by(portfolio_id=portfolio_id).all()
    closes = daily_closes([_norm_symbol(r.symbol) for r in rows])
    holdings: list[dict] = []
    for r in rows:
        symbol = _norm_symbol(r.symbol)
        close = closes.get(symbol)
        last = float(close.iloc[-1]) if close is not None and len(close) else r.avg_price
        holdings.append(
            {
                "raw": r.symbol,
                "symbol": symbol,
                "quantity": r.quantity,
                "avg_price": r.avg_price,
                "last_price": last,
                "market_value": last * r.quantity,
                "unrealized": (last - r.avg_price) * r.quantity,
                "asset_class": None,
                "sector": _sector(symbol, None),
            }
        )
    return holdings


def persisted_overview(name: str) -> dict:
    from ...db import get_session
    from ...db.models import CashEntry, Portfolio

    session = get_session()
    try:
        row = session.query(Portfolio).filter_by(name=name).one_or_none()
        if row is None:
            return {"key": name, "source": "manual", "empty": True, "error": "not found"}
        cash = float(sum(e.amount for e in session.query(CashEntry).filter_by(portfolio_id=row.id).all()) or 0.0)
        holdings = _persisted_holdings(session, row.id)
        nav = sum(h["market_value"] for h in holdings) + cash
        realized = _realized(session, row.id)
        account = type(
            "Account", (), {"equity": nav, "cash": cash, "day_pl": None, "day_pl_pct": None, "currency": row.currency}
        )()
        analysis = _analyze(holdings, nav, cash)
        return _assemble(name, name, "manual", account, holdings, nav, cash, analysis, realized=realized)
    finally:
        session.close()


def _realized(session, portfolio_id: int) -> float:
    """FIFO realised P&L replayed from the transaction ledger (migration-free)."""
    from ...db.models import PortfolioTransaction

    txs = (
        session.query(PortfolioTransaction)
        .filter_by(portfolio_id=portfolio_id)
        .order_by(PortfolioTransaction.ts, PortfolioTransaction.id)
        .all()
    )
    lots: dict[str, list[tuple[float, float]]] = {}
    realized = 0.0
    for t in txs:
        stack = lots.setdefault(t.symbol, [])
        if t.side == "buy":
            stack.append((t.quantity, t.price))
            continue
        remaining = t.quantity
        while remaining > 1e-12 and stack:
            lot_q, lot_px = stack[0]
            take = min(lot_q, remaining)
            realized += take * (t.price - lot_px)
            remaining -= take
            if lot_q - take <= 1e-12:
                stack.pop(0)
            else:
                stack[0] = (lot_q - take, lot_px)
    return realized


def record_transaction(name: str, side: str, symbol: str, quantity, price) -> dict:
    from ...db import get_session
    from ...db.models import CashEntry, Portfolio, PortfolioPosition, PortfolioTransaction, TaxLot

    if name == BROKER_KEY:
        return {"error": "the broker book is traded by the agent, not edited here"}
    try:
        qty = float(quantity)
        px = float(price)
    except (TypeError, ValueError):
        return {"error": "quantity and price must be numbers"}
    sym = (symbol or "").strip().upper()
    side = (side or "").lower()
    if side not in ("buy", "sell") or qty <= 0 or px <= 0 or not sym:
        return {"error": "invalid order"}

    session = get_session()
    try:
        row = session.query(Portfolio).filter_by(name=name).one_or_none()
        if row is None:
            return {"error": "not found"}
        ts = dt.datetime.now(dt.timezone.utc)

        pos = session.query(PortfolioPosition).filter_by(portfolio_id=row.id, symbol=sym).one_or_none()
        if side == "buy":
            session.add(PortfolioTransaction(portfolio_id=row.id, ts=ts, symbol=sym, side="buy", quantity=qty, price=px))
            session.add(TaxLot(portfolio_id=row.id, symbol=sym, quantity=qty, cost_price=px, acquired_at=ts))
            session.add(CashEntry(portfolio_id=row.id, amount=-qty * px, ts=ts, note=f"buy {sym}"))
            if pos is None:
                session.add(PortfolioPosition(portfolio_id=row.id, symbol=sym, quantity=qty, avg_price=px))
            else:
                pos.avg_price = (pos.quantity * pos.avg_price + qty * px) / (pos.quantity + qty)
                pos.quantity += qty
        else:
            lots = (
                session.query(TaxLot)
                .filter_by(portfolio_id=row.id, symbol=sym)
                .order_by(TaxLot.acquired_at, TaxLot.id)
                .all()
            )
            available = sum(l.quantity for l in lots)
            if available < qty - 1e-9:
                return {"error": f"shortfall: hold {available:g} {sym}, selling {qty:g}"}
            session.add(PortfolioTransaction(portfolio_id=row.id, ts=ts, symbol=sym, side="sell", quantity=qty, price=px))
            remaining = qty
            for lot in lots:
                take = min(lot.quantity, remaining)
                lot.quantity -= take
                remaining -= take
                if lot.quantity <= 1e-9:
                    session.delete(lot)
            session.add(CashEntry(portfolio_id=row.id, amount=qty * px, ts=ts, note=f"sell {sym}"))
            if pos is not None:
                pos.quantity -= qty
                if pos.quantity <= 1e-9:
                    session.delete(pos)
        session.commit()
        return {"ok": True, "side": side, "symbol": sym, "quantity": qty, "price": px}
    finally:
        session.close()


def lots(name: str) -> dict:
    from ...db import get_session
    from ...db.models import Portfolio, TaxLot

    session = get_session()
    try:
        row = session.query(Portfolio).filter_by(name=name).one_or_none()
        if row is None:
            return {"error": "not found"}
        rows = session.query(TaxLot).filter_by(portfolio_id=row.id).order_by(TaxLot.acquired_at).all()
        return {
            "portfolio": name,
            "lots": [
                {
                    "symbol": l.symbol,
                    "quantity": round(l.quantity, 6),
                    "cost_price": round(l.cost_price, 4),
                    "acquired_at": l.acquired_at.isoformat() if l.acquired_at else None,
                }
                for l in rows
                if l.quantity > 1e-9
            ],
        }
    finally:
        session.close()


def transactions(name: str) -> dict:
    from ...db import get_session
    from ...db.models import Portfolio, PortfolioTransaction

    session = get_session()
    try:
        row = session.query(Portfolio).filter_by(name=name).one_or_none()
        if row is None:
            return {"error": "not found"}
        rows = (
            session.query(PortfolioTransaction)
            .filter_by(portfolio_id=row.id)
            .order_by(PortfolioTransaction.ts.desc(), PortfolioTransaction.id.desc())
            .all()
        )
        return {
            "portfolio": name,
            "transactions": [
                {
                    "ts": t.ts.isoformat() if t.ts else None,
                    "symbol": t.symbol,
                    "side": t.side,
                    "quantity": round(t.quantity, 6),
                    "price": round(t.price, 4),
                }
                for t in rows
            ],
        }
    finally:
        session.close()


def overview(key: str | None = None) -> dict:
    """`@broker` → the live account; otherwise a persisted portfolio."""
    if key in (None, "", BROKER_KEY):
        return broker_overview()
    return persisted_overview(key)