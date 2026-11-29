"""News headlines for This week: parsing the feeds, tagging players and clubs, and the panel.

The feeds here are made up (real headlines aren't copied into the repo), with real FPL names
from the saved bootstrap so the matcher is tested on the names it will meet.
"""

import unicodedata
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app.fpl.models import Bootstrap, Element, EntryPicks
from app.news.feeds import BBC_FEED, NewsFeed, NewsItem, parse_guardian, parse_rss
from app.news.match import Matcher
from tests.conftest import load_fixture

TEAM, LEAGUE = 5179483, 1883627


@pytest.fixture(scope="module")
def bootstrap(manifest: dict[str, Any]) -> Bootstrap:
    return Bootstrap.model_validate(load_fixture(manifest["files"]["bootstrap"]))


@pytest.fixture(scope="module")
def squad(manifest: dict[str, Any]) -> list[int]:
    return [p.element for p in EntryPicks.model_validate(load_fixture(manifest["files"]["picks"])).picks]


def club(bootstrap: Bootstrap, e: Element) -> str:
    return next(t.name for t in bootstrap.teams if t.id == e.team)


def short(e: Element) -> str:
    return e.web_name.split(".")[-1]


def rss(items: list[tuple[str, str, str, datetime]]) -> str:
    body = "".join(
        f"<item><title><![CDATA[{t}]]></title><description><![CDATA[{d}]]></description><link>{u}</link>"
        f"<pubDate>{format_datetime(when)}</pubDate></item>"
        for t, d, u, when in items
    )
    return f'<?xml version="1.0"?><rss version="2.0"><channel><title>Feed</title>{body}</channel></rss>'


NOW = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)


def item(title: str, summary: str = "") -> NewsItem:
    return NewsItem("BBC Sport", title, summary, "https://www.bbc.co.uk/sport/x", NOW)


def test_parse_rss_keeps_https_links_and_plain_text() -> None:
    xml = rss([
        ("Keeper <b>doubt</b> for &amp; derby", "<p>Short summary</p>", "https://example.org/a?at_medium=RSS", NOW),
        ("No link", "", "http://example.org/insecure", NOW),
    ])
    [one] = parse_rss(xml, "BBC Sport")
    assert one.title == "Keeper doubt for & derby" and one.summary == "Short summary"
    assert one.url == "https://example.org/a" and one.published == NOW and one.source == "BBC Sport"


def test_parse_guardian() -> None:
    data = {"response": {"results": [{"webTitle": "Title", "webUrl": "https://www.theguardian.com/x",
                                      "webPublicationDate": "2026-11-29T10:00:00Z", "fields": {"trailText": "<p>Trail</p>"}}]}}
    [one] = parse_guardian(data)
    assert one.source == "The Guardian" and one.summary == "Trail" and one.published.tzinfo is not None


def test_full_name_tags_a_player_and_a_bare_surname_needs_his_club(bootstrap: Bootstrap) -> None:
    m = Matcher(bootstrap.elements, bootstrap.teams)
    e = next(e for e in bootstrap.elements if e.status == "a" and len(short(e)) >= 4 and e.minutes > 500)
    assert e.id in m.tag(item(f"{e.first_name} {e.second_name} back in training")).players
    assert e.id not in m.tag(item(f"{short(e)} back in training")).players  # no club: could be anyone
    tagged = m.tag(item(f"{club(bootstrap, e)} boost as {short(e)} returns"))
    assert e.id in tagged.players and e.team in tagged.clubs and tagged.availability


def test_stadiums_and_other_clubs_dont_tag(bootstrap: Bootstrap) -> None:
    m = Matcher(bootstrap.elements, bootstrap.teams)
    villa = next(t.id for t in bootstrap.teams if t.name == "Aston Villa")
    assert villa not in m.tag(item("Brentford win at Villa Park")).clubs
    e = next(e for e in bootstrap.elements if e.status == "a" and e.minutes > 500 and len(short(e)) >= 4)
    other = next(t for t in bootstrap.teams if t.id != e.team)
    assert e.id not in m.tag(item(f"{other.name} sign a new {short(e)}")).players


def test_accents_match(bootstrap: Bootstrap) -> None:
    m = Matcher(bootstrap.elements, bootstrap.teams)
    accented = [e for e in bootstrap.elements if e.status != "u" and any(ord(c) > 127 for c in short(e))]
    if not accented:
        pytest.skip("no accented names in this snapshot")
    e = accented[0]
    plain = short(e).replace("ø", "o").replace("Ø", "O").replace("ß", "ss")
    plain = "".join(c for c in unicodedata.normalize("NFKD", plain) if not unicodedata.combining(c))
    assert e.id in m.tag(item(f"{club(bootstrap, e)}'s {plain} scores")).players


def _feed(xml: str, now: datetime = NOW, guardian: dict | None = None) -> NewsFeed:
    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url).startswith(BBC_FEED):
            return httpx.Response(200, text=xml)
        if guardian is not None and request.url.host == "content.guardianapis.com":
            return httpx.Response(200, json=guardian)
        return httpx.Response(404)
    return NewsFeed(transport=httpx.MockTransport(handler), guardian_key="k" if guardian is not None else "", now=lambda: now)


def test_feed_keeps_a_week_newest_first_without_duplicates() -> None:
    xml = rss([
        ("Old news", "", "https://x.org/old", NOW - timedelta(days=9)),
        ("Newer", "", "https://x.org/b", NOW - timedelta(hours=1)),
        ("Newest", "", "https://x.org/a", NOW),
        ("Newest again", "", "https://x.org/a?x=1", NOW),
    ])
    guardian = {"response": {"results": [{"webTitle": "G", "webUrl": "https://www.theguardian.com/g",
                                          "webPublicationDate": (NOW - timedelta(hours=2)).isoformat()}]}}
    feed = _feed(xml, guardian=guardian)
    feed.refresh()
    assert [i.title for i in feed._items] == ["Newest", "Newer", "G"]
    assert feed.sources == ["BBC Sport", "The Guardian"]


def test_a_failed_refresh_keeps_the_last_headlines() -> None:
    feed = _feed(rss([("Kept", "", "https://x.org/k", NOW)]))
    feed.refresh()
    feed._http = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(503)))
    feed.refresh()
    assert [i.title for i in feed._items] == ["Kept"]


def test_week_panel_lists_news_about_your_players_first(api: TestClient, bootstrap: Bootstrap, squad: list[int], snapshot_time) -> None:
    from app.api.main import get_service

    svc = get_service()
    mine = next(e for e in bootstrap.elements if e.id in squad and e.status != "u")
    stranger = next(e for e in bootstrap.elements if e.id not in squad and e.status == "a" and e.minutes > 500)
    when = snapshot_time - timedelta(hours=3)
    feed = _feed(rss([
        (f"{mine.first_name} {mine.second_name} faces a fitness test", "", "https://x.org/mine", when),
        (f"{stranger.first_name} {stranger.second_name} ruled out for a month", "", "https://x.org/injury", when - timedelta(hours=1)),
        (f"{stranger.first_name} {stranger.second_name} scores a screamer", "", "https://x.org/goal", when),
        ("A story about nobody", "", "https://x.org/nobody", when),
    ]), now=snapshot_time)
    feed.refresh()
    svc.news = feed
    try:
        news = api.get("/api/week", params={"team": TEAM, "league": LEAGUE}).json()["news"]
    finally:
        svc.news = None
    assert [i["url"] for i in news["yours"]] == ["https://x.org/mine"]
    assert news["yours"][0]["players"][0] == mine.id and news["yours"][0]["availability"]
    assert [i["url"] for i in news["availability"]] == ["https://x.org/injury"]  # the screamer isn't injury news
    assert news["sources"] == ["BBC Sport"]


def test_no_news_panel_without_a_feed(api: TestClient) -> None:
    assert api.get("/api/week", params={"team": TEAM, "league": LEAGUE}).json()["news"] is None
