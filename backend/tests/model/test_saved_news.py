"""Backtests can replay the injury news managers saw before a past deadline."""

import json

from app.fpl.models import Bootstrap
from app.model.availability import availability
from app.model.saved_news import load_saved_news, with_saved_news
from tests.conftest import load_fixture


def test_saved_news_replaces_todays_news(tmp_path) -> None:
    bootstrap = Bootstrap.model_validate(load_fixture("bootstrap-static.json"))
    a, b = bootstrap.elements[0], bootstrap.elements[1]
    saved = {"gw": 11, "players": {
        str(a.id): {"status": "i", "news": "Knee injury - Expected back 22 Nov", "news_added": "2026-11-15T10:00:00+00:00",
                    "chance_of_playing_next_round": 0, "chance_of_playing_this_round": 0},
    }}
    (tmp_path / "gw11.json").write_text(json.dumps(saved), encoding="utf-8")
    replayed = with_saved_news(bootstrap, load_saved_news(11, tmp_path))
    ra = next(e for e in replayed.elements if e.id == a.id)
    rb = next(e for e in replayed.elements if e.id == b.id)
    assert ra.status == "i" and ra.chance_of_playing_next_round == 0 and ra.news_added.day == 15
    assert rb.status == "a" and rb.news == "" and rb.chance_of_playing_next_round is None  # not in the file: no news
    assert availability(ra, None, 11, 11) == 0.0
    assert load_saved_news(12, tmp_path) is None
