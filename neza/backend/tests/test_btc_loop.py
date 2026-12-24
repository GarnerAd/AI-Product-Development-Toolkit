from app.agents.orchestrator import Orchestrator, default_market
from app.schemas.agent import Position, PortfolioSnapshot

portfolio = PortfolioSnapshot(
    nav=100000.0,
    positions=[
        Position(symbol="BTC/USD", sector="Crypto", quantity=0.5, price=60000.0),
        Position(symbol="AAPL", sector="Technology", quantity=100, price=180.0),
    ],
    daily_pnl=0.0, drawdown=0.0, trades_today=0,
)
market = default_market(market_open=False)
orch = Orchestrator()
result = orch.run_loop(portfolio=portfolio, market=market)
print("STATUS:", result.status)
print("TRADES:", result.trades_attempted)
if result.decision:
    print("DECISION:", result.decision.symbol, result.decision.side, round(result.decision.quantity,4), "@", result.decision.price, "stop:", result.decision.stop_loss)
if result.risk:
    print("RISK approved:", result.risk.approved, "reasons:", result.risk.reasons, "halt:", result.risk.halt_trading)
if result.fill:
    print("FILL:", result.fill.status, result.fill.fill_price)