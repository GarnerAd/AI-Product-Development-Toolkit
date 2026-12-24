"""RSS news client.

Pulls headlines from a handful of financial feeds for the status-bar LIVE WIRE
and the NEWS screen. Parsing uses the standard library so no extra dependency is
required. Any unreachable feed is skipped; if none resolve, the provider falls
back to synthetic headlines.
"""
from __future__ import annotations

import time
import xml.etree.ElementTree as ET
from collections.abc import Iterable
from email.utils import parsedate_to_datetime

import httpx

from ...schemas.market import NewsItem
from .yfinance_client import ProviderUnavailable

# (source label, RSS URL). All are optional: the provider degrades gracefully.
FEEDS: list[tuple[str, str]] = [
    ("WIRE", "https://news.google.com/rss?hl=en-US&gl=US&ceid=US:en"),
    ("MARKETS", "https://feeds.a.dj.com/rss/RSSMarketsMain.xml"),
    ("CNBC", "https://www.cnbc.com/id/100003114/device/rss/rss.html"),
    ("MKTS", "https://feeds.marketwatch.com/marketwatch/topstories/"),
]

USER_AGENT = "Neza/0.1 (+market terminal)"

# Validated market-focused feeds for the analyst. Kept separate from FEEDS so the
# NEWS screen keeps its broader mix: WIRE is general Google News (crime,
# geopolitics) and MW topstories is personal-finance columns, both of which make
# keyword sentiment meaningless ("0 bullish vs 0 bearish").
MARKET_FEEDS: list[tuple[str, str]] = [
    ("MARKETS", "https://feeds.a.dj.com/rss/RSSMarketsMain.xml"),
    ("CNBC", "https://www.cnbc.com/id/20910258/device/rss/rss.html"),
    ("MKTS", "https://feeds.marketwatch.com/marketwatch/marketpulse/"),
]


class NewsClient:
    def __init__(self, timeout: float = 12.0) -> None:
        self.timeout = timeout

    def headlines(
        self, count: int = 10, feeds: Iterable[tuple[str, str]] | None = None
    ) -> list[NewsItem]:
        """Return the newest headlines, optionally from a specific feed set."""
        items: list[NewsItem] = []
        for source, url in (feeds or FEEDS):
            root = self._fetch(url)
            if root is None:
                continue
            for node in root.iter("item"):
                title = (node.findtext("title") or "").strip()
                if not title:
                    continue
                ts = time.time()
                published = node.findtext("pubDate")
                if published:
                    try:
                        ts = parsedate_to_datetime(published).timestamp()
                    except (TypeError, ValueError, OverflowError):
                        pass
                link_node = node.find("link")
                link = (link_node.text or "").strip() if link_node is not None else ""
                items.append(NewsItem(headline=title, source=source, ts=ts, link=link or None))

        if not items:
            raise ProviderUnavailable("no news feeds reachable")
        items.sort(key=lambda it: it.ts, reverse=True)
        return items[:count]

    def _fetch(self, url: str) -> ET.Element | None:
        try:
            resp = httpx.get(
                url,
                timeout=self.timeout,
                follow_redirects=True,
                headers={"User-Agent": USER_AGENT},
            )
            resp.raise_for_status()
            return ET.fromstring(resp.content)
        except Exception:  # noqa: BLE001 - a failed feed is non-fatal
            return None