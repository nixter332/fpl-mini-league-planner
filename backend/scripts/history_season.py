"""A past season, rebuilt in the FPL API's shapes from a public dataset, for offline backtests.

The FPL API only serves the current season. vaastav/Fantasy-Premier-League on GitHub (MIT
licence, copyright Vaastav Anand) keeps every gameweek of past seasons as CSVs. This module turns
one season into the same Bootstrap / Fixture / EventLive objects the app reads, so the model, the
planner and the scoring run on it unchanged. Nothing here is served to users; the files stay in
the git-ignored cache (data/cache/history/{season}/), with the dataset's LICENSE.txt.

2025-26 is the only past season with defensive contribution points, so it's the comparable one.
`rescore_check` confirms its points follow today's scoring rules.

Differences from a live season (see docs/backtest-plans.md):
- Prices: each player's price that gameweek (`value`), so buys and sell prices follow real rises.
- No injury news: every player counts as available (as in the current-season runs before GW11).
- Deadlines are 90 minutes before each gameweek's first kick-off.
- Game rules and chip windows are this season's (same chips in each half in both seasons).

Usage (from backend/):  python -m scripts.history_season --download   # ~40 CSVs from GitHub
                        python -m scripts.history_season --check      # points vs today's rules
"""

import argparse
import json
import sys
import urllib.request
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

import pandas as pd

from app.fpl.models import Bootstrap, EventLive, Fixture
from app.model.history import SeasonData
from app.model.scoring import DC_THRESHOLDS, GOALS_CONCEDED_PER_POINT, LONG_PLAY_MINUTES, SAVES_PER_POINT

SEASON = "2025-26"
ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / "data" / "cache" / "history"
SOURCE = "https://raw.githubusercontent.com/vaastav/Fantasy-Premier-League/master"
POSITIONS = {"GK": 1, "GKP": 1, "DEF": 2, "MID": 3, "FWD": 4}
N_GWS = 38


@dataclass(frozen=True)
class PastSeason:
    data: SeasonData  # bootstrap prices are each player's start price
    prices: dict[int, dict[int, int]]  # gw -> element -> price that gameweek (tenths)
    exists: dict[int, frozenset[int]]  # gw -> players in the game at that deadline
    points: dict[int, dict[int, int]]  # gw -> element -> real points (all fixtures that GW)
    minutes: dict[int, dict[int, int]]  # gw -> element -> minutes


def folder(season: str = SEASON) -> Path:
    return CACHE / season


def download(season: str = SEASON) -> None:
    out = folder(season)
    (out / "gws").mkdir(parents=True, exist_ok=True)
    names = ["fixtures.csv", "teams.csv", "players_raw.csv"] + [f"gws/gw{g}.csv" for g in range(1, N_GWS + 1)]
    for name in names:
        urllib.request.urlretrieve(f"{SOURCE}/data/{season}/{name}", out / name)
    urllib.request.urlretrieve(f"{SOURCE}/LICENSE", out / "LICENSE.txt")
    print(f"Saved {len(names)} files to {out}")


def _template() -> dict[str, Any]:
    """This season's game rules, scoring, positions and chips (from the saved test fixture)."""
    return json.loads((ROOT / "tests" / "fixtures" / "bootstrap-static.json").read_text(encoding="utf-8"))


def load(season: str = SEASON, src: Path | None = None, n_gws: int = N_GWS) -> PastSeason:
    src = src or folder(season)
    template = _template()
    players = pd.read_csv(src / "players_raw.csv")
    teams = pd.read_csv(src / "teams.csv")
    fixtures = pd.read_csv(src / "fixtures.csv")
    rows = pd.concat([pd.read_csv(src / "gws" / f"gw{g}.csv").assign(gw=g) for g in range(1, n_gws + 1)], ignore_index=True)
    position = {int(r.id): int(r.element_type) for r in players.itertuples()}

    kickoffs = pd.to_datetime(fixtures["kickoff_time"], utc=True)
    first_kickoff = kickoffs.groupby(fixtures["event"]).min()
    events = [
        {"id": g, "name": f"Gameweek {g}", "deadline_time": (first_kickoff[g] - timedelta(minutes=90)).isoformat(),
         "finished": True, "data_checked": True, "is_current": g == n_gws, "is_next": False, "is_previous": g == n_gws - 1}
        for g in range(1, n_gws + 1)
    ]
    team_list = [
        {"id": int(t.id), "code": int(t.code), "name": t.name, "short_name": t.short_name,
         "strength_overall_home": int(t.strength_overall_home), "strength_overall_away": int(t.strength_overall_away)}
        for t in teams.itertuples()
    ]
    start_price = {int(r.id): int(r.now_cost - r.cost_change_start) for r in players.itertuples()}
    elements = [
        {"id": int(r.id), "web_name": r.web_name, "first_name": r.first_name, "second_name": r.second_name,
         "team": int(r.team), "element_type": int(r.element_type), "now_cost": start_price[int(r.id)], "cost_change_start": 0,
         "can_transact": True, "status": "a", "chance_of_playing_next_round": None, "news": "", "news_added": None,
         "selected_by_percent": 0.0, "ep_next": None, "form": 0.0, "total_points": 0, "minutes": 0, "starts": 0,
         "goals_scored": 0, "assists": 0, "clean_sheets": 0, "goals_conceded": 0, "saves": 0, "bonus": 0, "bps": 0,
         "expected_goals": 0.0, "expected_assists": 0.0, "expected_goals_conceded": 0.0, "defensive_contribution": 0,
         "expected_goals_per_90": 0.0, "expected_assists_per_90": 0.0, "defensive_contribution_per_90": 0.0}
        for r in players.itertuples()
    ]
    bootstrap = Bootstrap.model_validate({
        "events": events, "teams": team_list, "element_types": template["element_types"], "elements": elements,
        "game_config": template["game_config"], "chips": template["chips"],
    })
    fixture_list = [
        Fixture.model_validate({
            "id": int(f.id), "event": int(f.event), "kickoff_time": f.kickoff_time, "team_h": int(f.team_h), "team_a": int(f.team_a),
            "team_h_difficulty": int(f.team_h_difficulty), "team_a_difficulty": int(f.team_a_difficulty),
            "started": True, "finished": True, "finished_provisional": True,
            "team_h_score": int(f.team_h_score), "team_a_score": int(f.team_a_score),
        })
        for f in fixtures.itertuples()
    ]

    live: dict[int, EventLive] = {}
    prices: dict[int, dict[int, int]] = {}
    points: dict[int, dict[int, int]] = {}
    minutes: dict[int, dict[int, int]] = {}
    for gw, week in rows.groupby("gw"):
        elems = []
        for element, matches in week.groupby("element"):
            element = int(element)
            pos = position[element]
            explain = []
            for m in matches.itertuples():
                threshold = DC_THRESHOLDS[pos]
                dc_points = 2 if threshold is not None and m.defensive_contribution >= threshold else 0
                explain.append({"fixture": int(m.fixture), "stats": [
                    {"identifier": "minutes", "points": 0, "value": int(m.minutes)},
                    {"identifier": "defensive_contribution", "points": dc_points, "value": int(m.defensive_contribution)},
                ]})
            s = matches.sum(numeric_only=True)
            elems.append({"id": element, "explain": explain, "stats": {
                "minutes": int(s.minutes), "starts": int(s.starts), "total_points": int(s.total_points),
                "goals_scored": int(s.goals_scored), "assists": int(s.assists), "clean_sheets": int(s.clean_sheets),
                "goals_conceded": int(s.goals_conceded), "saves": int(s.saves), "bonus": int(s.bonus), "bps": int(s.bps),
                "yellow_cards": int(s.yellow_cards), "defensive_contribution": int(s.defensive_contribution),
                "expected_goals": float(s.expected_goals), "expected_assists": float(s.expected_assists),
                "expected_goals_conceded": float(s.expected_goals_conceded),
            }})
        live[int(gw)] = EventLive.model_validate({"elements": elems})
        prices[int(gw)] = {int(e): int(v) for e, v in week.groupby("element")["value"].first().items()}
        points[int(gw)] = {int(e): int(v) for e, v in week.groupby("element")["total_points"].sum().items()}
        minutes[int(gw)] = {int(e): int(v) for e, v in week.groupby("element")["minutes"].sum().items()}

    # A player is in the game from his first gameweek in the files to his last (players whose
    # team blanks are missing from that week's file, but can still be bought).
    seen = rows.groupby("element")["gw"].agg(["min", "max"])
    exists = {g: frozenset(int(e) for e, r in seen.iterrows() if r["min"] <= g <= r["max"]) for g in range(1, n_gws + 1)}
    # Prices in weeks a player is missing (a blank): carry his last known price forward.
    last: dict[int, int] = dict(start_price)
    for g in range(1, n_gws + 1):
        last.update(prices.get(g, {}))
        prices[g] = {e: last[e] for e in exists[g] if e in last}
    return PastSeason(SeasonData(bootstrap, fixture_list, live), prices, exists, points, minutes)


def with_prices(bootstrap: Bootstrap, prices: dict[int, int]) -> Bootstrap:
    """The bootstrap with each player's price for one gameweek (start price unchanged)."""
    def priced(e):
        now = prices.get(e.id, e.now_cost)
        return e.model_copy(update={"now_cost": now, "cost_change_start": now - e.start_cost})
    return bootstrap.model_copy(update={"elements": [priced(e) for e in bootstrap.elements]})


def rescore_check(season: str = SEASON) -> pd.DataFrame:
    """Rescore every player-match from its stats with today's rules (from game_config) and
    compare with the points FPL gave. Penalties, own goals and red cards are in the CSVs too."""
    scoring = _template()["game_config"]["scoring"]
    codes = {1: "GKP", 2: "DEF", 3: "MID", 4: "FWD"}
    rows = pd.concat([pd.read_csv(folder(season) / "gws" / f"gw{g}.csv") for g in range(1, N_GWS + 1)], ignore_index=True)
    pos = rows["position"].map(POSITIONS)
    code = pos.map(codes)
    pts = (
        rows["minutes"].gt(0) * scoring["short_play"] + rows["minutes"].ge(LONG_PLAY_MINUTES) * (scoring["long_play"] - scoring["short_play"])
        + rows["goals_scored"] * code.map(scoring["goals_scored"]) + rows["assists"] * scoring["assists"]
        + rows["clean_sheets"] * rows["minutes"].ge(LONG_PLAY_MINUTES) * code.map(scoring["clean_sheets"])
        + (rows["goals_conceded"] // GOALS_CONCEDED_PER_POINT) * code.map(scoring["goals_conceded"])
        + (rows["saves"] // SAVES_PER_POINT) * scoring["saves"] + rows["bonus"] * scoring["bonus"]
        + rows["yellow_cards"] * scoring["yellow_cards"] + rows["red_cards"] * scoring["red_cards"]
        + rows["own_goals"] * scoring["own_goals"] + rows["penalties_saved"] * scoring["penalties_saved"]
        + rows["penalties_missed"] * scoring["penalties_missed"]
        + pos.map(DC_THRESHOLDS).fillna(10**9).le(rows["defensive_contribution"]) * code.map(scoring["defensive_contribution"])
    )
    rows["rescored"] = pts
    return rows[["element", "name", "position", "minutes", "total_points", "rescored"]]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--season", default=SEASON)
    ap.add_argument("--download", action="store_true")
    ap.add_argument("--check", action="store_true", help="rescore every match with today's rules")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    if args.download:
        download(args.season)
    if args.check:
        r = rescore_check(args.season)
        same = (r["rescored"] == r["total_points"]).mean()
        print(f"{len(r)} player-matches; {same:.2%} score the same under today's rules")
        off = r[r["rescored"] != r["total_points"]]
        print(off.assign(diff=off["total_points"] - off["rescored"])["diff"].value_counts().head(8).to_string())


if __name__ == "__main__":
    main()
