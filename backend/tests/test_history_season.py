"""A past season rebuilt from the public dataset's CSVs (made-up 2-gameweek season here)."""

import pandas as pd

from app.model.history import player_gameweeks
from scripts.history_season import load, with_prices

GW_COLUMNS = ["element", "fixture", "minutes", "starts", "total_points", "goals_scored", "assists", "clean_sheets",
              "goals_conceded", "saves", "bonus", "bps", "yellow_cards", "red_cards", "own_goals", "penalties_saved",
              "penalties_missed", "defensive_contribution", "expected_goals", "expected_assists",
              "expected_goals_conceded", "value", "position", "selected"]


def _row(element, fixture, minutes, points, dc, value, position):
    return dict(zip(GW_COLUMNS, [element, fixture, minutes, int(minutes > 0), points, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
                                 0, dc, 0.1, 0.1, 1.0, value, position, 1000]))


def _season(tmp_path):
    (tmp_path / "gws").mkdir()
    pd.DataFrame([
        {"id": i, "code": i, "name": f"Club {i}", "short_name": f"C{i}", "strength_overall_home": 3, "strength_overall_away": 3}
        for i in (1, 2, 3, 4)
    ]).to_csv(tmp_path / "teams.csv", index=False)
    pd.DataFrame([
        {"id": 1, "code": 1, "web_name": "Defender", "first_name": "A", "second_name": "D", "team": 1, "element_type": 2, "now_cost": 46, "cost_change_start": 1},
        {"id": 2, "code": 2, "web_name": "Mid", "first_name": "B", "second_name": "M", "team": 3, "element_type": 3, "now_cost": 80, "cost_change_start": 0},
    ]).to_csv(tmp_path / "players_raw.csv", index=False)
    fixtures = [  # GW1: clubs 1-2 play twice (a double), 3-4 once; GW2: club 3 blanks
        (1, 1, 1, 2, "2025-08-15T19:00:00Z"), (2, 1, 2, 1, "2025-08-18T19:00:00Z"), (3, 1, 3, 4, "2025-08-16T14:00:00Z"),
        (4, 2, 1, 4, "2025-08-23T14:00:00Z"),
    ]
    pd.DataFrame([
        {"id": i, "event": gw, "team_h": h, "team_a": a, "kickoff_time": k, "team_h_difficulty": 3, "team_a_difficulty": 3,
         "team_h_score": 1, "team_a_score": 0} for i, gw, h, a, k in fixtures
    ]).to_csv(tmp_path / "fixtures.csv", index=False)
    pd.DataFrame([_row(1, 1, 90, 8, 11, 45, "DEF"), _row(1, 2, 90, 6, 4, 45, "DEF"), _row(2, 3, 70, 3, 13, 80, "MID")],
                 columns=GW_COLUMNS).to_csv(tmp_path / "gws" / "gw1.csv", index=False)
    pd.DataFrame([_row(1, 4, 90, 2, 3, 46, "DEF")], columns=GW_COLUMNS).to_csv(tmp_path / "gws" / "gw2.csv", index=False)
    return load(src=tmp_path, n_gws=2)


def test_doubles_add_up_and_defensive_points_follow_the_threshold(tmp_path) -> None:
    past = _season(tmp_path)
    defender = next(e for e in past.data.live[1].elements if e.id == 1)
    assert defender.stats.minutes == 180 and defender.stats.total_points == 14 and len(defender.explain) == 2
    dc_points = [next(s.points for s in fx.stats if s.identifier == "defensive_contribution") for fx in defender.explain]
    assert dc_points == [2, 0]  # 11 reaches a defender's 10; 4 doesn't
    mid = next(e for e in past.data.live[1].elements if e.id == 2)
    assert [next(s.points for s in fx.stats if s.identifier == "defensive_contribution") for fx in mid.explain] == [2]
    history = player_gameweeks(past.data)
    assert history[(history.element == 1) & (history.gw == 1)]["n_fix"].item() == 2
    assert past.points[1] == {1: 14, 2: 3} and past.minutes[2] == {1: 90}


def test_prices_follow_the_season_and_blanks_keep_players_buyable(tmp_path) -> None:
    past = _season(tmp_path)
    assert past.data.bootstrap.elements[0].now_cost == 45  # start price = final price - change since start
    assert past.prices[2][1] == 46
    assert 2 in past.exists[1] and 2 not in past.exists[2]  # last seen in GW1
    repriced = with_prices(past.data.bootstrap, past.prices[2])
    defender = next(e for e in repriced.elements if e.id == 1)
    assert defender.now_cost == 46 and defender.start_cost == 45
    assert past.data.bootstrap.events[0].deadline_time.isoformat().startswith("2025-08-15T17:30")
