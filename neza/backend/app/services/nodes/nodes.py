"""Node type library.

Each node type declares its label, default params, a modelled latency, and an
`execute(inputs, params, ctx)` function. `inputs` is the merged output of all
upstream nodes; `ctx` carries the workflow-level symbol and NAV.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .. import universe
from ..indicators.technical import rsi
from ..regime.hmm import detect_regime
from .expr import safe_eval


def _market_data(inputs, params, ctx):  # noqa: ARG001
    symbol = params.get("symbol") or ctx["symbol"]
    close = universe.close_series(symbol)
    returns = close.pct_change().dropna()
    return {
        "symbol": symbol,
        "price": round(float(close.iloc[-1]), 2),
        "close": [round(float(x), 4) for x in close.tail(200)],
        "returns": [round(float(x), 6) for x in returns.tail(200)],
    }


def _indicator(inputs, params, ctx):  # noqa: ARG002
    kind = params.get("kind", "momentum")
    window = int(params.get("window", 63))
    close = inputs.get("close")
    if not close:
        return {"value": 0.0}
    series = pd.Series(close, dtype=float)
    if kind == "momentum":
        value = float(series.iloc[-1] / series.iloc[-1 - window] - 1.0) if len(series) > window else 0.0
    elif kind == "rsi":
        value = float(rsi(series, 14).iloc[-1]) if len(series) > 20 else 50.0
    elif kind == "sma_slope":
        ma = series.rolling(window).mean().dropna()
        value = float((ma.iloc[-1] - ma.iloc[-window]) / window) if len(ma) >= window else 0.0
    else:
        value = 0.0
    return {"value": round(value, 6), "kind": kind}


def _python_code(inputs, params, ctx):  # noqa: ARG002
    expression = params.get("expression", "value > 0")
    namespace = dict(inputs)
    namespace.setdefault("value", 0.0)
    return {"value": round(safe_eval(expression, namespace), 6)}


def _regime(inputs, params, ctx):  # noqa: ARG002
    returns = inputs.get("returns")
    if not returns:
        return {"risk_on": 0.5, "regime": "unknown"}
    reg = detect_regime(np.asarray(returns, dtype=float))
    label = f"{'risk-on' if reg['risk_on'] >= 0.5 else 'risk-off'} · {reg.get('vol_level', '?')} vol"
    return {"risk_on": reg["risk_on"], "regime": label}


def _ai_brief(inputs, params, ctx):  # noqa: ARG002
    from ..llm.deepseek import market_brief

    brief = market_brief(
        {
            "symbol": params.get("symbol") or ctx.get("symbol"),
            "risk_on": inputs.get("risk_on", 0.5),
            "value": inputs.get("value", 0.0),
            "regime": inputs.get("regime", ""),
        }
    )
    return {"summary": brief["text"], "source": brief["source"]}


def _stage_order(inputs, params, ctx):
    signal = float(inputs.get("value", 0.0))
    symbol = params.get("symbol") or ctx["symbol"]
    size_pct = float(params.get("size_pct", 0.05))
    price = round(float(universe.close_series(symbol).iloc[-1]), 2)
    if signal > 0.05:
        side = "buy"
    elif signal < -0.05:
        side = "sell"
    else:
        side = "flat"
    if side == "flat":
        return {"signal": round(signal, 4), "side": "flat"}
    # Crypto units are fractions of a coin: integer sizing would round $44 of
    # BTC up to one whole coin, which is $48,000.
    if "/" in symbol:
        quantity = round(size_pct * ctx["nav"] / price, 6)
    else:
        quantity = float(max(1, int(size_pct * ctx["nav"] / price)))
    if quantity <= 0:
        return {"signal": round(signal, 4), "side": "flat"}
    return {
        "signal": round(signal, 4),
        "side": side,
        "ticket": {"symbol": symbol, "side": side, "quantity": quantity, "price": price, "size_pct": size_pct},
    }


NODE_LIBRARY: dict[str, dict] = {
    "market_data": {"label": "Market Data", "category": "MARKET DATA", "icon": "$", "description": "Price / volume history for a symbol", "modeled_ms": 150.0, "default_params": {"symbol": "KO"}, "execute": _market_data},
    "indicator": {"label": "Indicator", "category": "SIGNALS", "icon": "∿", "description": "Momentum / RSI / SMA-slope over the series", "modeled_ms": 6.0, "default_params": {"kind": "momentum", "window": 63}, "execute": _indicator},
    "python_code": {"label": "Python Code", "category": "SIGNALS", "icon": "⌗", "description": "Safe arithmetic expression over upstream values", "modeled_ms": 4.0, "default_params": {"expression": "value > 0"}, "execute": _python_code},
    "regime": {"label": "Regime (HMM)", "category": "SIGNALS", "icon": "∧", "description": "Hidden-Markov risk-on / risk-off regime", "modeled_ms": 90.0, "default_params": {}, "execute": _regime},
    "ai_brief": {"label": "AI Brief", "category": "AI & EXEC", "icon": "✛", "description": "Natural-language summary of the signal", "modeled_ms": 120.0, "default_params": {}, "execute": _ai_brief},
    "stage_order": {"label": "Stage Order", "category": "AI & EXEC", "icon": "→", "description": "Size and stage an order ticket", "modeled_ms": 25.0, "default_params": {"size_pct": 0.05}, "execute": _stage_order},
}