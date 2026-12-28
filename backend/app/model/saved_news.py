"""Replay the injury news managers saw before a past deadline (for backtests).

FPL only shows today's news, so scripts/archive_news.py saves it before every deadline
(data/news/gw{N}.json, from GW11 of 2026/27). `with_saved_news` puts a gameweek's saved news onto
the season's bootstrap, so a backtest can project with exactly what was known at that deadline
instead of with no news at all.
"""

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from app.fpl.models import Bootstrap

NEWS_DIR = Path(__file__).resolve().parents[2] / "data" / "news"
NO_NEWS = {"status": "a", "news": "", "news_added": None, "chance_of_playing_next_round": None, "chance_of_playing_this_round": None}


def load_saved_news(gw: int, folder: Path = NEWS_DIR) -> dict[str, Any] | None:
    """The news saved before GW{gw}'s deadline, or None if none was saved."""
    path = folder / f"gw{gw}.json"
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def with_saved_news(bootstrap: Bootstrap, saved: dict[str, Any]) -> Bootstrap:
    """A copy of the bootstrap whose players carry the saved news (players saved without any, or
    added to the game later, count as available with no news)."""
    players = saved["players"]
    elements = []
    for e in bootstrap.elements:
        row = {**NO_NEWS, **players.get(str(e.id), {})}
        added = row["news_added"]
        row["news_added"] = datetime.fromisoformat(added) if isinstance(added, str) else added
        elements.append(e.model_copy(update=row))
    return bootstrap.model_copy(update={"elements": elements})
