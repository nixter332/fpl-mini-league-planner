"""The week's league preview: a whole league's projections, for a link shared in its group chat."""

from fastapi.testclient import TestClient

TEAM, LEAGUE = 5179483, 1883627


def test_preview_covers_every_member_and_projects_the_table(api: TestClient) -> None:
    r = api.get("/api/league-preview", params={"league": LEAGUE})
    assert r.status_code == 200
    body = r.json()
    assert body["league"]["id"] == LEAGUE and body["league"]["name"]
    rows = body["rows"]
    assert len(rows) >= 2 and "Nikhil" in " ".join(row["name"] for row in rows)
    assert [row["rank"] for row in rows] == sorted(row["rank"] for row in rows)
    assert sorted(row["projected_rank"] for row in rows) == list(range(1, len(rows) + 1))
    for row in rows:
        assert row["projected_total"] == round(row["total"] + row["xpts"], 1)
    leader = min(rows, key=lambda row: row["projected_rank"])
    assert leader["projected_total"] == max(row["projected_total"] for row in rows)
    assert body["captains"] and sum(c["managers"] for c in body["captains"]) <= len(rows)
    assert body["gw"] > body["squads_from_gw"] - 1 and body["deadline"]


def test_preview_differential_is_owned_by_one_manager(api: TestClient) -> None:
    body = api.get("/api/league-preview", params={"league": LEAGUE}).json()
    d = body["differential"]
    if d is not None:
        assert d["owner"] in {row["name"] for row in body["rows"]} and d["xpts"] > 0


def test_preview_is_cached_and_validates_the_league(api: TestClient) -> None:
    first = api.get("/api/league-preview", params={"league": LEAGUE}).json()
    assert api.get("/api/league-preview", params={"league": LEAGUE}).json() == first
    assert api.get("/api/league-preview", params={"league": 0}).status_code == 422
    assert api.get("/api/league-preview", params={"league": 999999999}).status_code == 404
