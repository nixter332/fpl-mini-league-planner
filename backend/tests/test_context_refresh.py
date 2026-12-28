"""Season data is refreshed in the background instead of making a request wait."""

import time
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

import httpx

from app.api import service as service_mod
from app.api.service import PlannerService
from app.fpl.cache import DiskCache
from app.fpl.client import FPLClient
from tests.fakes import FakeFPL, fixture_routes


def make(manifest: dict[str, Any], now: datetime, tmp_path) -> PlannerService:
    client = FPLClient(
        DiskCache(tmp_path, clock=lambda: now.timestamp()),
        transport=httpx.MockTransport(FakeFPL(fixture_routes(manifest))), sleep=lambda _: None, now=lambda: now,
    )
    return PlannerService(client, now=lambda: now)


def test_stale_data_is_served_while_a_fresh_copy_builds(manifest, snapshot_time, tmp_path) -> None:
    svc = make(manifest, snapshot_time, tmp_path)
    first = svc.context()
    svc._context = replace(first, built_at=first.built_at - service_mod.CONTEXT_TTL - 1)  # a bit stale
    stale = svc._context
    assert svc.context() is stale  # answered at once from the old copy
    deadline = time.monotonic() + 30
    while svc._context is stale and time.monotonic() < deadline:
        time.sleep(0.05)
    assert svc._context is not stale and svc._context.built_at > stale.built_at


def test_very_old_data_is_rebuilt_before_answering(manifest, snapshot_time, tmp_path) -> None:
    svc = make(manifest, snapshot_time, tmp_path)
    first = svc.context()
    svc._context = replace(first, built_at=first.built_at - service_mod.CONTEXT_MAX_AGE - 1)
    assert svc.context().built_at > first.built_at - 1


def test_data_from_before_a_deadline_is_rebuilt(manifest, snapshot_time, tmp_path) -> None:
    svc = make(manifest, snapshot_time, tmp_path)
    ctx = svc.context()
    deadline = ctx.events[ctx.gws[0]].deadline_time
    svc._now = lambda: deadline + timedelta(minutes=1)  # the deadline has just passed
    assert svc._must_rebuild(ctx)


def _count_solves(monkeypatch) -> list[int]:
    calls: list[int] = []
    real = service_mod.make_plans
    monkeypatch.setattr(service_mod, "make_plans", lambda *a, **k: calls.append(1) or real(*a, **k))
    return calls


def test_plans_outlive_a_season_refresh(manifest, snapshot_time, tmp_path, monkeypatch) -> None:
    # The 10-minute background refresh used to throw every solved plan away, so most visits
    # re-solved (Dec 2026 timeouts). Plans for the same gameweek are now kept for PLAN_FRESH.
    svc = make(manifest, snapshot_time, tmp_path)
    calls = _count_solves(monkeypatch)
    team = 5179483
    first = svc.plans(team, 0, "balanced", 2, 0)
    ctx = svc.context()
    svc._context = replace(ctx, built_at=ctx.built_at + 1)  # a refreshed copy of the season data
    assert svc.plans(team, 0, "balanced", 2, 0) is first
    assert len(calls) == 1


def test_old_plans_are_solved_again(manifest, snapshot_time, tmp_path, monkeypatch) -> None:
    svc = make(manifest, snapshot_time, tmp_path)
    calls = _count_solves(monkeypatch)
    svc.plans(5179483, 0, "balanced", 2, 0)
    for key, (response, solved_at) in list(svc._plans.items()):
        svc._plans[key] = (response, solved_at - service_mod.PLAN_FRESH - 1)
    svc.plans(5179483, 0, "balanced", 2, 0)
    assert len(calls) == 2
