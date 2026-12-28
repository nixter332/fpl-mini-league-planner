"""The top-managers template: the saved summary and the This week section built from it."""

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.fpl.models import EntryPicks
from app.fpl.template import load_latest, owned_shares, summarise
from tests.conftest import load_fixture

TEAM, LEAGUE = 5179483, 1883627


@pytest.fixture(scope="module")
def squads(manifest: dict[str, Any]) -> list[EntryPicks]:
    """Saved squads standing in for the top managers' (Nikhil's and his rivals')."""
    files = [manifest["files"]["picks"], *manifest["files"]["rival_picks"].values()]
    return [EntryPicks.model_validate(load_fixture(f)) for f in files]


def test_summary_shares(squads: list[EntryPicks], manifest: dict[str, Any]) -> None:
    summary = summarise(squads, manifest["latest_started_gw"], "2026-11-29T00:00:00+00:00")
    n = len(squads)
    assert summary["n"] == n and summary["gw"] == manifest["latest_started_gw"]
    owners = {}
    for sq in squads:
        for p in sq.picks:
            owners[p.element] = owners.get(p.element, 0) + 1
    for element, (own, start, cap) in summary["players"].items():
        assert own == round(owners[int(element)] / n, 3)
        assert 0 <= cap <= start <= own <= 1
    assert sum(v[2] for v in summary["players"].values()) == pytest.approx(1.0, abs=0.01)  # one captain each


def test_load_latest_takes_the_newest_up_to_the_gameweek(tmp_path) -> None:
    for gw in (10, 11, 13):
        (tmp_path / f"gw{gw}.json").write_text(json.dumps({"gw": gw}), encoding="utf-8")
    (tmp_path / "notes.json").write_text("{}", encoding="utf-8")
    assert load_latest(12, tmp_path)["gw"] == 11
    assert load_latest(13, tmp_path)["gw"] == 13
    assert load_latest(9, tmp_path) is None


def test_week_shows_your_squad_against_the_template(api: TestClient, squads, manifest, monkeypatch) -> None:
    from app.api import service as service_module
    from app.api.main import get_service

    summary = summarise(squads[1:], manifest["latest_started_gw"], "2026-11-29T00:00:00+00:00")  # the rivals only
    monkeypatch.setattr(service_module, "load_template", lambda gw: summary)
    get_service()._template_files.clear()
    try:
        body = api.get("/api/week", params={"team": TEAM, "league": LEAGUE}).json()
    finally:
        get_service()._template_files.clear()
    t = body["template"]
    assert t["n"] == len(squads) - 1 and 0 <= t["overlap"] <= 15
    mine = {p["element"] for p in load_fixture(manifest["files"]["picks"])["picks"]}
    assert t["most_owned"] and all(str(p["player"]) in body["players"] for p in t["most_owned"])
    assert all(p["player"] not in mine and p["own"] >= 0.4 for p in t["you_lack"])
    assert all(p["player"] in mine and p["own"] < 0.1 for p in t["your_differentials"])
    owns = [p["own"] for p in t["most_owned"]]
    assert owns == sorted(owns, reverse=True)


def test_week_has_no_template_until_one_is_saved(api: TestClient, monkeypatch) -> None:
    from app.api import service as service_module
    from app.api.main import get_service

    monkeypatch.setattr(service_module, "load_template", lambda gw: None)
    get_service()._template_files.clear()
    try:
        assert api.get("/api/week", params={"team": TEAM, "league": LEAGUE}).json()["template"] is None
    finally:
        get_service()._template_files.clear()


def test_owned_shares() -> None:
    assert owned_shares({"players": {"7": [0.5, 0.4, 0.1]}}) == {7: 0.5}
    assert owned_shares({}) == {} and owned_shares(None) == {}


def test_plans_use_the_template_for_the_crowd_bonus(api: TestClient, squads, manifest, monkeypatch) -> None:
    """Plans steer toward what the top managers own, from the latest saved summary."""
    from app.api import service as service_module
    from app.api.main import get_service

    summary = summarise(squads, manifest["latest_started_gw"], "2026-11-29T00:00:00+00:00")
    seen: list[dict[int, float]] = []
    real = service_module.with_crowd

    def spy(pool, shares, *a, **kw):
        seen.append(shares)
        return real(pool, shares, *a, **kw)

    monkeypatch.setattr(service_module, "load_template", lambda gw: summary)
    monkeypatch.setattr(service_module, "with_crowd", spy)
    svc = get_service()
    svc._template_files.clear()
    svc._plans.clear()
    try:
        r = api.get("/api/plans", params={"team": TEAM, "league": LEAGUE, "strategy": "protect"})
    finally:
        svc._template_files.clear()
        svc._plans.clear()
    assert r.status_code == 200, r.text
    assert seen and seen[-1] == owned_shares(summary) and seen[-1]
    assert r.json()["plans"]
