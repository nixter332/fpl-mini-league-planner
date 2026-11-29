"""Fetch football headlines from sources that publish them for other sites to show.

Sources (checked 29 Nov 2026; keep this list to sources whose terms allow it):
- BBC Sport's Premier League RSS feed. The BBC offers its feeds for other websites to display,
  with attribution and without BBC logos. We show the headline, the source and a link.
- The Guardian's Open Platform API, only when GUARDIAN_API_KEY is set (a free developer key from
  https://open-platform.theguardian.com/access/). Its terms allow headlines used as links.
Left out on purpose: Sky Sports (no licence to redisplay its feed), paywalled FPL sites, and
anything that would need scraping web pages.

Headlines are for reading only. The xPts model never uses them (CLAUDE.md rule 1): FPL's own
injury flags already feed the projections.
"""

import html
import logging
import os
import re
import threading
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

import httpx

log = logging.getLogger(__name__)

USER_AGENT = "fpl-mini-league-planner/0.1 (headlines with links; https://fpl-mini-league-planner.vercel.app)"
BBC_FEED = "https://feeds.bbci.co.uk/sport/football/premier-league/rss.xml"
GUARDIAN_API = "https://content.guardianapis.com/search"
REFRESH_EVERY = 30 * 60  # seconds
KEEP_DAYS = 7


@dataclass(frozen=True)
class NewsItem:
    source: str  # shown next to every headline (attribution)
    title: str
    summary: str  # the feed's own short description, used for matching only
    url: str
    published: datetime


def _text(s: str | None) -> str:
    """Plain text: HTML tags removed, entities decoded, spaces tidied."""
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def parse_rss(xml_text: str, source: str) -> list[NewsItem]:
    items = []
    for it in ET.fromstring(xml_text).iter("item"):
        title, link, date = _text(it.findtext("title")), (it.findtext("link") or "").strip(), it.findtext("pubDate")
        if not title or not link.startswith("https://"):
            continue
        try:
            published = parsedate_to_datetime(date) if date else None
        except (TypeError, ValueError):
            published = None
        if published is None:
            continue
        if published.tzinfo is None:
            published = published.replace(tzinfo=timezone.utc)
        items.append(NewsItem(source, title, _text(it.findtext("description")), link.split("?")[0], published))
    return items


def parse_guardian(data: dict) -> list[NewsItem]:
    items = []
    for r in data.get("response", {}).get("results", []):
        url = r.get("webUrl", "")
        if not url.startswith("https://"):
            continue
        published = datetime.fromisoformat(r["webPublicationDate"].replace("Z", "+00:00"))
        items.append(NewsItem("The Guardian", _text(r.get("webTitle")), _text((r.get("fields") or {}).get("trailText")), url, published))
    return items


class NewsFeed:
    """The latest headlines, refreshed in the background every REFRESH_EVERY seconds.

    `items()` never waits for the network: it returns what's cached (empty at first) and starts a
    refresh when the cache is old, so a slow feed never slows a page."""

    def __init__(
        self,
        transport: httpx.BaseTransport | None = None,
        guardian_key: str | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        self._http = httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=10.0, transport=transport, follow_redirects=True)
        self._guardian_key = guardian_key if guardian_key is not None else os.environ.get("GUARDIAN_API_KEY", "").strip()
        self._now = now
        self._items: list[NewsItem] = []
        self._fetched_at = 0.0  # monotonic; 0 = never
        self._lock = threading.Lock()
        self._refreshing = False

    @property
    def sources(self) -> list[str]:
        return ["BBC Sport"] + (["The Guardian"] if self._guardian_key else [])

    def items(self) -> list[NewsItem]:
        if time.monotonic() - self._fetched_at > REFRESH_EVERY or not self._fetched_at:
            self._refresh_in_background()
        return self._items

    def refresh(self) -> None:
        """Fetch every source now (one failing source doesn't lose the others)."""
        fetched: list[NewsItem] = []
        try:
            r = self._http.get(BBC_FEED)
            r.raise_for_status()
            fetched += parse_rss(r.text, "BBC Sport")
        except (httpx.HTTPError, ET.ParseError) as e:
            log.warning("BBC feed failed: %s", e)
        if self._guardian_key:
            try:
                r = self._http.get(GUARDIAN_API, params={
                    "tag": "football/premierleague", "order-by": "newest", "page-size": 50,
                    "show-fields": "trailText", "api-key": self._guardian_key,
                })
                r.raise_for_status()
                fetched += parse_guardian(r.json())
            except (httpx.HTTPError, ValueError, KeyError) as e:
                log.warning("Guardian feed failed: %s", e)
        cutoff = self._now() - timedelta(days=KEEP_DAYS)
        seen: set[str] = set()
        fresh = []
        for item in sorted(fetched, key=lambda i: i.published, reverse=True):
            if item.published >= cutoff and item.url not in seen:
                seen.add(item.url)
                fresh.append(item)
        with self._lock:
            if fresh or not self._items:  # keep the old headlines if every source failed
                self._items = fresh
            self._fetched_at = time.monotonic()

    def _refresh_in_background(self) -> None:
        with self._lock:
            if self._refreshing:
                return
            self._refreshing = True

        def run() -> None:
            try:
                self.refresh()
            except Exception as e:  # never let a feed break the app
                log.warning("News refresh failed: %s", e)
            finally:
                with self._lock:
                    self._refreshing = False

        threading.Thread(target=run, name="news-refresh", daemon=True).start()
