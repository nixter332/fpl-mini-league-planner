"""Which FPL players and clubs a headline is about. Pure functions, tuned to miss rather than
mis-tag: a wrong name on a headline would mislead, a missed one just isn't shown.

A player is tagged when the headline or its summary has:
- his full name ("David Raya"), or
- his FPL name ("Raya"; "N.Jackson" -> "Jackson") together with his club ("Arsenal keeper
  Raya ..."). Surnames alone are too often someone else's (a coach, a stadium, another player).
Stadium names are removed first, so "Old Trafford" never tags a player called Trafford and
"Villa Park" never tags Aston Villa.
"""

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass

from app.fpl.models import Element, Team
from app.news.feeds import NewsItem

# How newspapers name clubs that FPL shortens (FPL name -> more ways to write it).
CLUB_ALIASES: dict[str, list[str]] = {
    "Man City": ["Manchester City"],
    "Man Utd": ["Manchester United", "Man United"],
    "Spurs": ["Tottenham", "Tottenham Hotspur"],
    "Nott'm Forest": ["Nottingham Forest", "Forest"],
    "Wolves": ["Wolverhampton"],
    "Newcastle": ["Newcastle United"],
    "Brighton": ["Brighton & Hove Albion", "Brighton and Hove Albion"],
    "Leeds": ["Leeds United"],
    "West Ham": ["West Ham United"],
    "Coventry City": ["Coventry"],
    "Hull City": ["Hull"],
    "Ipswich Town": ["Ipswich"],
    "Leicester": ["Leicester City"],
    "Crystal Palace": ["Palace"],
    "Aston Villa": ["Villa"],
    "Sheffield Utd": ["Sheffield United"],
}

VENUES = re.compile(
    r"\b(Old Trafford|Villa Park|Selhurst Park|Craven Cottage|Stamford Bridge|St James'? Park|Goodison Park|Anfield|"
    r"Etihad|Emirates|Elland Road|Portman Road|Molineux|Turf Moor|City Ground|Amex|Gtech|Vitality|London Stadium|"
    r"Tottenham Hotspur Stadium|Stadium of Light|Bramall Lane|MKM Stadium|Coventry Building Society Arena|Hill Dickinson)\b"
)

AVAILABILITY = re.compile(
    r"\b(injur\w*|fitness|fit to|ruled out|out for|doubt\w*|hamstring|groin|calf|knee|ankle|knock|scan|setback|"
    r"suspen\w*|banned?|red card|return\w*|comeback|back in training|team news|press conference|available|"
    r"illness|surgery|sidelined|miss(es|ing)?)\b",
    re.IGNORECASE,
)


def _fold(s: str) -> str:
    """Accents removed and apostrophes unified, so "Ødegaard" matches "Odegaard", "Groß" "Gross"."""
    s = s.replace("’", "'").replace("‘", "'").replace("ß", "ss").replace("Ø", "O").replace("ø", "o")
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


def _word(name: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![\w'-]){re.escape(_fold(name))}(?![\w-])")


@dataclass(frozen=True)
class Tags:
    players: tuple[int, ...]
    clubs: tuple[int, ...]  # team ids
    availability: bool  # mentions injuries, bans, returns or team news


class Matcher:
    def __init__(self, elements: Iterable[Element], teams: Iterable[Team]) -> None:
        self._clubs = [(t.id, [_word(n) for n in [t.name, *CLUB_ALIASES.get(t.name, [])]]) for t in teams]
        self._players = []
        for e in elements:
            if e.status == "u":  # left the club
                continue
            name = e.web_name.split(".")[-1].strip()
            self._players.append((e.id, e.team, _word(f"{e.first_name} {e.second_name}"), _word(name) if len(name) >= 3 else None))

    def tag(self, item: NewsItem) -> Tags:
        text = VENUES.sub(" ", _fold(f"{item.title} {item.summary}"))
        clubs = tuple(team for team, patterns in self._clubs if any(p.search(text) for p in patterns))
        players = tuple(
            pid for pid, team, full, short in self._players
            if full.search(text) or (short is not None and team in clubs and short.search(text))
        )
        return Tags(players, clubs, bool(AVAILABILITY.search(text)))
