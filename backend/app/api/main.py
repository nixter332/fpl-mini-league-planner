"""FastAPI app. The frontend calls these routes; the browser never talks to FPL directly."""

import json
import logging
import os
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from app.api import schemas as s
from app.api.limits import RateLimiter, client_key
from app.api.service import InvalidRequestError, NotFoundError, PlannerService
from app.explain.explainer import CHIP_SYSTEM, REPLACEMENT_SYSTEM, Explainer
from app.explain.summary import build_chip_summary, build_replacement_summary, build_summary
from app.fpl.client import FPLClient, FPLError, FPLNotFound
from app.fpl.links import LinkParseError
from app.optimizer.inputs import TeamNotStartedError
from app.news.feeds import NewsFeed

load_dotenv(Path(__file__).resolve().parents[2] / ".env")  # ANTHROPIC_API_KEY; real env vars win

@asynccontextmanager
async def lifespan(_: FastAPI):
    """Load the season's data as soon as the server starts, so the first visitor after a deploy
    doesn't wait for it. WARM_UP=0 switches this off (tests)."""
    if os.environ.get("WARM_UP", "1") == "1":
        threading.Thread(target=lambda: get_service().warm_up(), name="warm-up", daemon=True).start()
    yield


app = FastAPI(title="FPL Mini-League Planner", lifespan=lifespan)
_service: PlannerService | None = None
_explainer: Explainer | None = None

FEEDBACK_PER_HOUR = 20  # per visitor
EXPLAIN_PER_HOUR = 60  # per visitor; a plans page asks for 3
PLANS_PER_HOUR = 120  # per visitor; each plan set is a few seconds of CPU
explain_limiter = RateLimiter(EXPLAIN_PER_HOUR, 3600)
feedback_limiter = RateLimiter(FEEDBACK_PER_HOUR, 3600)
feedback_log = logging.getLogger("feedback")
plans_limiter = RateLimiter(PLANS_PER_HOUR, 3600)


def get_service() -> PlannerService:
    global _service
    if _service is None:
        _service = PlannerService(FPLClient(), news=NewsFeed())  # tests swap in a service without news
    return _service


def set_service(service: PlannerService | None) -> None:
    """For tests: swap in a service backed by saved fixtures."""
    global _service
    _service = service


def get_explainer() -> Explainer:
    global _explainer
    if _explainer is None:
        _explainer = Explainer.from_env()
    return _explainer


def set_explainer(explainer: Explainer | None) -> None:
    """For tests: swap in an explainer with a fake Claude client."""
    global _explainer
    _explainer = explainer


@app.exception_handler(LinkParseError)
def _bad_link(_: Request, exc: LinkParseError) -> JSONResponse:
    return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.exception_handler(FPLNotFound)
def _fpl_not_found(_: Request, exc: FPLNotFound) -> JSONResponse:
    return JSONResponse(status_code=404, content={"detail": "We couldn't find that team or league on FPL. Check the ID or link."})


@app.exception_handler(TeamNotStartedError)
def _not_started(_: Request, exc: TeamNotStartedError) -> JSONResponse:
    """A brand-new team: say when it starts, so the frontend can show the deadline and a sample team."""
    return JSONResponse(status_code=404, content={
        "detail": str(exc), "code": "not_started", "starts_gw": exc.starts_gw,
        "deadline": exc.deadline.isoformat() if exc.deadline else None,
    })


@app.exception_handler(NotFoundError)
def _not_found(_: Request, exc: NotFoundError) -> JSONResponse:
    return JSONResponse(status_code=404, content={"detail": str(exc)})


@app.exception_handler(InvalidRequestError)
def _invalid(_: Request, exc: InvalidRequestError) -> JSONResponse:
    return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.exception_handler(FPLError)
def _fpl_down(_: Request, exc: FPLError) -> JSONResponse:
    return JSONResponse(status_code=503, content={"detail": "FPL isn't responding right now (it may be updating). Try again in a few minutes."})


@app.get("/health")
@app.get("/api/health")  # through the frontend proxy: the start page pings it to wake a sleeping server
def health() -> dict[str, str]:
    """`version` is the deployed commit (Render sets RENDER_GIT_COMMIT), so a deploy can be verified."""
    return {"status": "ok", "version": os.environ.get("RENDER_GIT_COMMIT", "local")[:7]}


@app.get("/api/resolve", response_model=s.ResolveResponse)
def resolve(input: str = Query(..., min_length=1, max_length=300), svc: PlannerService = Depends(get_service)) -> s.ResolveResponse:
    return svc.resolve(input)


@app.get("/api/team/{entry_id}", response_model=s.TeamResponse)
def team(
    entry_id: int,
    league: int | None = Query(None, ge=0, description="0 = no league"),
    wait_rivals: bool = Query(False, description="false: answer now and load rivals in the background"),
    svc: PlannerService = Depends(get_service),
) -> s.TeamResponse:
    return svc.team(entry_id, league, wait_rivals)


@app.get("/api/rivals", response_model=s.RivalsProgress)
def rivals(
    team: int = Query(..., gt=0),
    league: int | None = Query(None, ge=0, description="0 = no league"),
    svc: PlannerService = Depends(get_service),
) -> s.RivalsProgress:
    """How many rivals' squads are loaded (and start loading them). Poll until ready."""
    return svc.rivals_progress(team, league)


@app.get("/api/plans", response_model=s.PlansResponse)
def plans(
    request: Request,
    team: int = Query(..., gt=0),
    league: int | None = Query(None, ge=0, description="0 = no league"),
    strategy: Literal["protect", "balanced", "risky"] = "balanced",
    horizon: int = Query(4, ge=1, le=5),
    max_hits: int = Query(0, ge=0, le=4, description="Most -4 hits over the whole horizon"),
    wildcard: int | None = Query(None, ge=1, le=38, description="Play your Wildcard in this GW"),
    freehit: int | None = Query(None, ge=1, le=38, description="Play your Free Hit in this GW"),
    bboost: int | None = Query(None, ge=1, le=38, description="Play your Bench Boost in this GW (the plan builds the bench)"),
    tcap: int | None = Query(None, ge=1, le=38, description="Play your Triple Captain in this GW"),
    # Off by default: the chip backtest found projected chip weeks no better than random ones.
    chips: bool = Query(False, description="Let the planner play Bench Boost / Triple Captain when worth it"),
    keep: str = Query("", pattern=r"^(\d{1,6}(,\d{1,6}){0,2})?$", description="Your players the plan must not sell (up to 3 IDs)"),
    ban: str = Query("", pattern=r"^(\d{1,6}(,\d{1,6}){0,2})?$", description="Players the plan must not buy (up to 3 IDs)"),
    svc: PlannerService = Depends(get_service),
) -> s.PlansResponse:
    if horizon < 1:
        raise HTTPException(400, "Horizon must be at least 1 gameweek.")
    if not _allowed("plans", plans_limiter, request):
        raise HTTPException(429, "You've built a lot of plans in the last hour. Try again in a bit.")
    ids = lambda text: [int(x) for x in text.split(",") if x]
    return svc.plans(team, league, strategy, horizon, max_hits, wildcard=wildcard, freehit=freehit, bboost=bboost, tcap=tcap,
                     chips=chips, keep=ids(keep), ban=ids(ban))


@app.get("/api/week", response_model=s.WeekResponse)
def week(
    request: Request,
    team: int = Query(..., gt=0),
    league: int | None = Query(None, ge=0, description="0 = no league"),
    svc: PlannerService = Depends(get_service),
) -> s.WeekResponse:
    """This week's news: top transfers, fixture ticker, flagged players, team of the week."""
    if not _allowed("analysis", analysis_limiter, request):
        raise HTTPException(429, "That's a lot of requests in the last hour. Try again in a bit.")
    return svc.week(team, league)


@app.get("/api/league", response_model=s.LeagueViewResponse)
def league_view(
    request: Request,
    team: int = Query(..., gt=0),
    league: int | None = Query(None, ge=0, description="0 = no league"),
    svc: PlannerService = Depends(get_service),
) -> s.LeagueViewResponse:
    """The league table with projections for the coming gameweek and what separates you from each rival."""
    if not _allowed("analysis", analysis_limiter, request):
        raise HTTPException(429, "That's a lot of requests in the last hour. Try again in a bit.")
    return svc.league_view(team, league)


@app.get("/api/league-preview", response_model=s.LeaguePreviewResponse)
def league_preview(
    league: int = Query(..., gt=0),
    svc: PlannerService = Depends(get_service),
) -> s.LeaguePreviewResponse:
    """The coming gameweek for a whole league, for a shared link and its preview image. It's
    usually asked for by the frontend's server (one address for every visitor), so only the
    overall cap applies; the service caches each league's preview."""
    if not overall_limiter["analysis"].allow("all"):
        raise HTTPException(429, "That's a lot of requests in the last hour. Try again in a bit.")
    return svc.league_preview(league)


@app.get("/api/review", response_model=s.ReviewResponse)
def review(
    request: Request,
    team: int = Query(..., gt=0),
    league: int | None = Query(None, ge=0, description="0 = no league"),
    svc: PlannerService = Depends(get_service),
) -> s.ReviewResponse:
    """How the last finished gameweek went against the model's projection and against your rivals."""
    if not _allowed("analysis", analysis_limiter, request):
        raise HTTPException(429, "That's a lot of requests in the last hour. Try again in a bit.")
    return svc.review(team, league)


def _missing(explainer: Explainer) -> Literal["paused", "unavailable"]:
    """Why a reason didn't come back: today's Claude cap ("paused", try tomorrow) or anything else."""
    return "paused" if explainer.at_cap else "unavailable"


@app.get("/api/explain", response_model=s.ExplainResponse)
async def explain(
    request: Request,
    team: int = Query(..., gt=0),
    league: int | None = Query(None, ge=0, description="0 = no league"),
    strategy: Literal["protect", "balanced", "risky"] = "balanced",
    horizon: int = Query(4, ge=1, le=5),
    max_hits: int = Query(0, ge=0, le=4),
    wildcard: int | None = Query(None, ge=1, le=38),
    freehit: int | None = Query(None, ge=1, le=38),
    bboost: int | None = Query(None, ge=1, le=38),
    tcap: int | None = Query(None, ge=1, le=38),
    chips: bool = Query(False),
    rank: int = Query(..., ge=1, le=3),
    svc: PlannerService = Depends(get_service),
    explainer: Explainer = Depends(get_explainer),
) -> s.ExplainResponse:
    """A Claude-written reason for one plan. The plan itself comes from the (cached) optimizer run."""
    if not explainer.enabled:
        return s.ExplainResponse(rank=rank, status="off")
    if not explain_limiter.allow(client_key(request)):
        return s.ExplainResponse(rank=rank, status="paused")  # the plan still shows, without a reason
    resp, plan = await run_in_threadpool(
        lambda: svc.plan(team, league, strategy, horizon, max_hits, rank, wildcard=wildcard, freehit=freehit,
                         bboost=bboost, tcap=tcap, chips=chips)
    )
    known = await run_in_threadpool(svc.known_names)
    result = await explainer.explain(build_summary(resp, plan), known)
    if result is None:
        return s.ExplainResponse(rank=rank, status=_missing(explainer))
    return s.ExplainResponse(rank=rank, status="ok", why=result.why, watch_out=result.watch_out)


analysis_limiter = RateLimiter(240, 3600)  # cheap, but each call scores ~200 lineups
what_if_limiter = RateLimiter(600, 3600)  # one call per change in the sandbox
# Overall caps (all visitors together). The per-visitor limits key on X-Forwarded-For, which a
# caller hitting the backend directly could fake; these bound the solver's CPU regardless.
overall_limiter = {
    "plans": RateLimiter(1500, 3600), "analysis": RateLimiter(3000, 3600), "what-if": RateLimiter(8000, 3600),
    "chips": RateLimiter(3000, 3600),
}


def _allowed(kind: str, limiter: RateLimiter, request: Request) -> bool:
    return limiter.allow(client_key(request)) and overall_limiter[kind].allow("all")


@app.get("/api/analysis", response_model=s.AnalysisResponse)
def analysis(
    request: Request,
    team: int = Query(..., gt=0),
    league: int | None = Query(None, ge=0, description="0 = no league"),
    strategy: Literal["protect", "balanced", "risky"] = "protect",
    horizon: int = Query(4, ge=1, le=5),
    svc: PlannerService = Depends(get_service),
) -> s.AnalysisResponse:
    """Weak spots in the squad and the best legal replacements for each player."""
    if not _allowed("analysis", analysis_limiter, request):
        raise HTTPException(429, "That's a lot of analysis in an hour. Try again in a bit.")
    return svc.analysis(team, league, strategy, horizon)


@app.get("/api/analysis/explain", response_model=s.ReplacementExplainResponse)
async def analysis_explain(
    request: Request,
    team: int = Query(..., gt=0),
    player: int = Query(..., gt=0),
    league: int | None = Query(None, ge=0),
    strategy: Literal["protect", "balanced", "risky"] = "protect",
    horizon: int = Query(4, ge=1, le=5),
    svc: PlannerService = Depends(get_service),
    explainer: Explainer = Depends(get_explainer),
) -> s.ReplacementExplainResponse:
    """A Claude-written reason for the top replacement of one squad player (numbers from the analysis)."""
    if not explainer.enabled:
        return s.ReplacementExplainResponse(player=player, status="off")
    if not explain_limiter.allow(client_key(request)):
        return s.ReplacementExplainResponse(player=player, status="paused")
    resp = await run_in_threadpool(svc.analysis, team, league, strategy, horizon)
    spot = next((sp for sp in resp.spots if sp.player == player), None)
    if spot is None:
        raise HTTPException(404, "That player isn't in your squad.")
    if not spot.replacements:
        return s.ReplacementExplainResponse(player=player, status="unavailable")
    known = await run_in_threadpool(svc.known_names)
    result = await explainer.explain(build_replacement_summary(resp, spot), known, REPLACEMENT_SYSTEM)
    if result is None:
        return s.ReplacementExplainResponse(player=player, status=_missing(explainer))
    return s.ReplacementExplainResponse(player=player, status="ok", why=result.why, watch_out=result.watch_out)


chips_limiter = RateLimiter(240, 3600)  # cheap: 9 one-week solves, cached per team


@app.get("/api/chips", response_model=s.ChipsResponse)
def chips(
    request: Request,
    team: int = Query(..., gt=0),
    league: int | None = Query(None, ge=0, description="0 = no league"),
    svc: PlannerService = Depends(get_service),
) -> s.ChipsResponse:
    """Chip planner: what each chip left adds in every week to the end of its window, and when to play it."""
    if not _allowed("chips", chips_limiter, request):
        raise HTTPException(429, "That's a lot of chip plans in an hour. Try again in a bit.")
    return svc.chips(team, league)


@app.get("/api/chips/bench", response_model=s.BenchBuildResponse)
def chips_bench(
    request: Request,
    team: int = Query(..., gt=0),
    gw: int = Query(..., ge=1, le=38),
    league: int | None = Query(None, ge=0, description="0 = no league"),
    strategy: Literal["protect", "balanced", "risky"] = "balanced",
    svc: PlannerService = Depends(get_service),
) -> s.BenchBuildResponse:
    """A Bench Boost in `gw` with the bench built for it (a plan set, so it shares the plans limit)."""
    if not _allowed("plans", plans_limiter, request):
        raise HTTPException(429, "You've built a lot of plans in the last hour. Try again in a bit.")
    return svc.bench_boost_build(team, league, strategy, gw)


@app.get("/api/chips/explain", response_model=s.ChipExplainResponse)
async def chips_explain(
    request: Request,
    team: int = Query(..., gt=0),
    chip: Literal["bboost", "3xc", "freehit"] = Query(...),
    league: int | None = Query(None, ge=0),
    svc: PlannerService = Depends(get_service),
    explainer: Explainer = Depends(get_explainer),
) -> s.ChipExplainResponse:
    """A Claude-written reason for one chip's ranking (numbers from the chip planner)."""
    if not explainer.enabled:
        return s.ChipExplainResponse(chip=chip, status="off")
    if not explain_limiter.allow(client_key(request)):
        return s.ChipExplainResponse(chip=chip, status="paused")
    resp = await run_in_threadpool(svc.chips, team, league)
    outlook = next((c for c in resp.chips if c.name == chip and c.ranked and c.best_gw is not None), None)
    if outlook is None:
        return s.ChipExplainResponse(chip=chip, status="unavailable")
    known = await run_in_threadpool(svc.known_names)
    result = await explainer.explain(build_chip_summary(resp, outlook), known, CHIP_SYSTEM)
    if result is None:
        return s.ChipExplainResponse(chip=chip, status=_missing(explainer))
    return s.ChipExplainResponse(chip=chip, status="ok", why=result.why, watch_out=result.watch_out)


@app.post("/api/what-if", response_model=s.WhatIfResponse)
def what_if(body: s.WhatIfRequest, request: Request, svc: PlannerService = Depends(get_service)) -> s.WhatIfResponse:
    """Score the user's own transfers (and captains, chips) with the planner's rules and points."""
    if not _allowed("what-if", what_if_limiter, request):
        raise HTTPException(429, "That's a lot of changes in an hour. Try again in a bit.")
    return svc.what_if(body)


@app.get("/api/players", response_model=s.PlayersResponse)
def players(
    team: int = Query(..., gt=0),
    league: int | None = Query(None, ge=0),
    svc: PlannerService = Depends(get_service),
) -> s.PlayersResponse:
    """Every player with projections, for the what-if player search."""
    return svc.all_players(team, league)


@app.post("/api/feedback")
def feedback(body: s.Feedback, request: Request) -> dict[str, bool]:
    """Logged as one JSON line (Render keeps the logs; no database yet, see docs/SPEC.md phase 6)."""
    if not feedback_limiter.allow(client_key(request)):
        raise HTTPException(429, "Thanks! That's plenty of feedback for now.")
    feedback_log.warning("FEEDBACK %s", json.dumps(body.model_dump(), ensure_ascii=False))
    return {"ok": True}
