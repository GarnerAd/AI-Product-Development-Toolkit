"""Market data layer.

A thin `MarketDataProvider` composes the raw providers below and guarantees
that every public shape is always populated (live data when reachable, else a
deterministic synthetic fallback) so tests and the UI never depend on network.
"""