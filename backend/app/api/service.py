"""Builds API responses from the FPL client, the xPts model and the optimizer.

Season-wide work (live history, projections) is done once and kept in memory for a few
minutes; computed plan sets are kept too, so switching screens is instant. Every FPL request
still goes through the cached, throttled client.
"""

import logging
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone

import pandas as pd

from app.api import schemas as s
from app.api.kits import GOALKEEPER, kit_for
from app.fpl.client import FPLClient, FPLNotFound
from app.fpl.gameweeks import latest_finished_gameweek, latest_started_gameweek, next_actionable_gameweek
from app.fpl.links import parse_link
from app.fpl.template import load_latest as load_template, owned_shares
from app.news.feeds import NewsFeed
from app.news.match import Matcher
from app.fpl.models import Bootstrap, Element, Entry, EntryPicks, Event, EventLive, Fixture, LeagueStandings, Team
from app.model.history import SeasonData
from app.model.project import project
from app.model.scoring import GKP, POSITION_CODES
from app.optimizer.inputs import build_pool, load_state, with_crowd
from app.optimizer.lineup import Lineup, best_lineup
from app.optimizer.ownership import NO_RIVALS, LeagueOwnership, league_ownership
from app.optimizer.plans import Plan as OptPlan
from app.optimizer.chips import (
    AUTO_CHIPS, BENCH_BOOST, CHIP_LABELS, FREE_HIT, TRIPLE_CAPTAIN, WILDCARD, ChipWindow, window_for,
)
from app.optimizer.analysis import analyse
from app.optimizer.chipplan import ADVISED, CLOSE, FREE_HIT_BUY_DISCOUNT, LOOKAHEAD as CHIP_LOOKAHEAD, ChipOutlook
from app.optimizer.chipplan import chip_outlook, fixture_counts
from app.optimizer.plans import make_plans, paired_transfers
from app.optimizer.solver import PoolPlayer
from app.optimizer.whatif import Move as WhatIfMove
from app.optimizer.whatif import Swap as WhatIfSwap
from app.optimizer.whatif import build_plan, week_points
from app.optimizer.solver import Settings
from app.optimizer.state import SquadState

log = logging.getLogger(__name__)

TEAM_VIEW_GWS = 5
CONTEXT_TTL = 10 * 60  # older than this: answer from it, refresh in the background
CONTEXT_MAX_AGE = 60 * 60  # older than this (or past a deadline): rebuild before answering
PREFETCH_FRESH = 10 * 60  # a finished rival prefetch counts for this long; after that, fetch again
PLAN_CACHE_SIZE = 32
# A solved plan set is reused for this long, across the 10-minute season refreshes, as long as it
# targets the same gameweek. Keying it on each refresh meant nearly every visit re-solved (6-8 s
# each on Render) and the Plans page's 3 solves at once timed out for visitors (Dec 2026).
PLAN_FRESH = 30 * 60
# Solves run one at a time: on half a CPU, solves in parallel only slow each other down past
# their time limits (worse plans) and past the browser's 90 s wait.
SOLVE_GATE = threading.BoundedSemaphore(1)
N_RIVALS = 20
MIN_DEFAULT_LEAGUE = 5  # managers; smaller leagues are only the default when there's no bigger one
TEMPLATE_TOP = 8  # most-owned players shown from the top-1k template
TEMPLATE_CORE = 0.4  # "the top managers have, you don't": owned by at least this share
TEMPLATE_RARE = 0.1  # "your differentials vs the top": owned by less than this share
NEWS_SHOWN = 6  # headlines per list on This week
DOUBT_STATUSES = {"d", "i", "s", "u"}
WEEK_TOP_N = 5  # most transferred in / out shown
CAPTAIN_OPTIONS = 4
REVIEW_MOVERS = 3  # biggest over- and under-performers shown
WEEK_RIVAL_FLAGS = 6  # flagged players only your rivals own, most-owned first
BLANK_DIFFICULTY = 5  # a blank gameweek counts as the hardest fixture when ranking clubs
# Premier League yellow-card bans: 5 before a club's 19th league match is a one-match ban, 10
# before its 32nd is two. Gameweeks stand in for league matches (close enough for a warning).
YELLOW_BANS = ((5, 19), (10, 32))


def ban_threshold(yellow_cards: int, gw: int) -> int | None:
    """The ban total a player is one yellow card away from, if that rule still applies in `gw`."""
    for total, last_gw in YELLOW_BANS:
        if gw <= last_gw and yellow_cards == total - 1:
            return total
    return None


def _private_leagues(entry: Entry) -> list[s.LeagueInfo]:
    """The user's private classic leagues, smallest first (the likeliest mini-league)."""
    private = [l for l in entry.leagues.classic if l.league_type == "x"]
    private.sort(key=lambda l: (l.rank_count is None, l.rank_count or 0, l.id))
    return [s.LeagueInfo(id=l.id, name=l.name, size=l.rank_count) for l in private]


class NotFoundError(LookupError):
    """Something the user asked for doesn't exist (message is safe to show)."""


class InvalidRequestError(ValueError):
    """The request can't be planned as asked, e.g. a chip that's already used (safe to show)."""


def _chips_left(chips: tuple[ChipWindow, ...]) -> list[s.ChipLeft]:
    return [s.ChipLeft(name=c.name, label=CHIP_LABELS[c.name], start=c.start, stop=c.stop) for c in chips]


def _chip_lines(o: ChipOutlook, first: int, advised: bool) -> list[str]:
    """The chip planner's verdict in plain English, filled from its numbers (no LLM)."""
    expires = f"It's lost after GW{o.window.stop}."
    if not o.weeks:
        return [
            "Not ranked. A Wildcard's value lasts for weeks after you play it, and in our tests the planner's "
            "Wildcard advice lost points, so the timing is your call.",
            expires,
        ]
    best = o.best
    if best is None:
        return ["It's projected to add nothing in any of these weeks.", expires]
    now = next((w for w in o.weeks if w.gw == first), None)
    lines = []
    if not advised:
        lines.append(f"Its best projected week is GW{best.gw} (+{best.xpts:.1f}). In our backtest, picking the best "
                     "projected week didn't reliably beat picking a week at random, so treat this as a guide.")
    elif o.play_now:
        lines.append(f"Play it this week: GW{first} is its best week (+{best.xpts:.1f}).")
    else:
        this_week = f", against +{now.xpts:.1f} this week" if now else ""
        lines.append(f"Hold it: its best week is GW{best.gw} (+{best.xpts:.1f}){this_week}.")
    values = [w.xpts for w in o.weeks]
    if len(values) > 1 and max(values) - min(values) <= CLOSE:
        lines.append("Every week is within a point of the others, so no week stands out yet.")
    elif o.close:
        weeks = ", ".join(f"GW{g}" for g in o.close)
        lines.append(f"{weeks} {'is' if len(o.close) == 1 else 'are'} within a point of it, so it's a close call.")
    if o.chip == BENCH_BOOST:
        # docs/chip-planner.md: 70 managers who played it in GW5-10, their boost week vs their other weeks.
        lines.append("This counts the bench you have now. Building the bench matters more than the week: managers who "
                     "played it in GW5-10 got 20.8 points from their bench that week, against 11.7 in their other weeks. "
                     "Plan around it and the planner builds the bench for that week.")
    elif o.chip == FREE_HIT:
        if FREE_HIT_BUY_DISCOUNT:
            lines.append(f"Players you'd bring in are projected {FREE_HIT_BUY_DISCOUNT:.0%} lower, because players the "
                         "planner buys have scored below their projections.")
        lines.append("Treat these numbers as a best case: in our backtest, Free Hit squads scored well below their "
                     "projections. A Free Hit usually pays most in a blank or double gameweek.")
    lines.append(expires)
    return lines


@dataclass(frozen=True)
class SeasonContext:
    data: SeasonData
    now: datetime
    finished_gw: int
    gws: tuple[int, ...]  # the next actionable GW and the ones after it
    chip_gws: tuple[int, ...]  # the weeks the chip planner ranks: the next actionable GW and up to 8 more
    events: dict[int, Event]
    xpts: dict[int, dict[int, float]]  # element -> gw -> xPts
    projection: pd.DataFrame
    elements: dict[int, Element]
    teams: dict[int, Team]
    fixture_labels: dict[tuple[int, int], str]
    fixture_difficulty: dict[tuple[int, int], list[int]]  # FPL's 1-5 rating per fixture, same order as the label
    built_at: float


@dataclass(frozen=True)
class LeagueBundle:
    standing: s.Standing
    ownership: LeagueOwnership
    rival_picks: dict[int, EntryPicks]  # empty while the rivals are still loading
    rows: list  # StandingRow, sorted by rank
    progress: s.RivalsProgress


class PlannerService:
    def __init__(
        self, client: FPLClient, now: Callable[[], datetime] = lambda: datetime.now(timezone.utc), news: NewsFeed | None = None,
    ) -> None:
        """news: the headlines feed for This week (None: no news panel, as in tests)."""
        self.client = client
        self._now = now
        self.news = news
        self._matchers: dict[float, Matcher] = {}  # season build -> player/club name matcher
        self._lock = threading.Lock()
        self._build_lock = threading.Lock()  # one season build at a time
        self._refreshing = False
        self._context: SeasonContext | None = None
        self._plans: OrderedDict[tuple, tuple[s.PlansResponse, float]] = OrderedDict()  # -> (plans, solved at)
        # Rivals' picks are fetched in the background, one league at a time, through the same
        # throttled client, so the team screen can show while they load.
        self._prefetcher = ThreadPoolExecutor(max_workers=1, thread_name_prefix="rivals")
        self._jobs: dict[int, tuple[Future, float]] = {}  # league -> (job, started at)
        self._plan_locks: dict[tuple, threading.Lock] = {}  # one solve per plan set at a time
        self._past: dict[tuple, dict[int, float]] = {}  # last gameweek's projection, for the review
        self._chips: OrderedDict[tuple, s.ChipsResponse] = OrderedDict()
        self._previews: OrderedDict[tuple, s.LeaguePreviewResponse] = OrderedDict()
        self._template_files: dict[int, dict] = {}  # gw -> the template summary ({} = none yet)

    # ---- season-wide data ------------------------------------------------------------------

    def context(self) -> SeasonContext:
        """Season-wide data. A fresh copy is built at most every CONTEXT_TTL; until then (and up to
        CONTEXT_MAX_AGE) requests are answered from the current copy while a new one is built in the
        background, so nobody waits for a rebuild. Past a deadline it's rebuilt first, so plans
        never target a gameweek that has already started."""
        ctx = self._context
        if ctx is None or self._must_rebuild(ctx):
            with self._build_lock:
                ctx = self._context
                if ctx is None or self._must_rebuild(ctx):
                    ctx = self._context = self._build_context()
            return ctx
        if time.monotonic() - ctx.built_at > CONTEXT_TTL:
            self._refresh_in_background()
        return ctx

    def _must_rebuild(self, ctx: SeasonContext) -> bool:
        if time.monotonic() - ctx.built_at > CONTEXT_MAX_AGE:
            return True
        deadline = ctx.events[ctx.gws[0]].deadline_time
        return deadline <= self._now()

    def _refresh_in_background(self) -> None:
        with self._lock:
            if self._refreshing:
                return
            self._refreshing = True

        def run() -> None:
            try:
                with self._build_lock:
                    self._context = self._build_context()
            except Exception as e:  # keep serving the old copy; the next request tries again
                log.warning("Background season refresh failed: %s", e)
            finally:
                with self._lock:
                    self._refreshing = False

        threading.Thread(target=run, name="season-refresh", daemon=True).start()

    def warm_up(self) -> None:
        """Build the season data now (call in a background thread at start-up)."""
        if self.news is not None:
            self.news.items()  # starts the first fetch in the background
        try:
            self.context()
        except Exception as e:
            log.warning("Warm-up failed (the first request will try again): %s", e)

    def _build_context(self) -> SeasonContext:
        now = self._now()
        bootstrap = Bootstrap.model_validate(self.client.bootstrap())
        finished = latest_finished_gameweek(bootstrap.events)
        finished_gw = finished.id if finished else 0
        actionable = next_actionable_gameweek(bootstrap.events, now)
        if actionable is None:
            raise NotFoundError("The season's last deadline has passed. See you next season!")
        gws = tuple(g for g in range(actionable.id, actionable.id + TEAM_VIEW_GWS) if g <= len(bootstrap.events))
        chip_gws = tuple(g for g in range(actionable.id, actionable.id + CHIP_LOOKAHEAD) if g <= len(bootstrap.events))
        live = {gw: EventLive.model_validate(self.client.event_live(gw)) for gw in range(1, finished_gw + 1)}
        fixtures = [Fixture.model_validate(f) for f in self.client.fixtures()]
        data = SeasonData(bootstrap, fixtures, live)

        # Projected out to the chip planner's lookahead (~0.1 s more); other screens use `gws`.
        projection = project(data, train_through=finished_gw, target_gws=sorted(set(gws) | set(chip_gws)))
        xpts: dict[int, dict[int, float]] = {}
        for (element, gw), value in projection["xpts"].items():
            xpts.setdefault(int(element), {})[int(gw)] = round(float(value), 2)

        teams = {t.id: t for t in bootstrap.teams}
        labels: dict[tuple[int, int], list[str]] = {}
        difficulty: dict[tuple[int, int], list[int]] = {}
        for f in sorted(fixtures, key=lambda f: (f.kickoff_time is None, f.kickoff_time)):
            if f.event in gws or f.event in chip_gws:
                labels.setdefault((f.team_h, f.event), []).append(f"{teams[f.team_a].short_name} (H)")
                labels.setdefault((f.team_a, f.event), []).append(f"{teams[f.team_h].short_name} (A)")
                difficulty.setdefault((f.team_h, f.event), []).append(f.team_h_difficulty)
                difficulty.setdefault((f.team_a, f.event), []).append(f.team_a_difficulty)
        return SeasonContext(
            data=data, now=now, finished_gw=finished_gw, gws=gws, chip_gws=chip_gws,
            events={e.id: e for e in bootstrap.events}, xpts=xpts, projection=projection,
            elements={e.id: e for e in bootstrap.elements}, teams=teams,
            fixture_labels={k: ", ".join(v) for k, v in labels.items()},
            fixture_difficulty=difficulty,
            built_at=time.monotonic(),
        )

    # ---- resolve ---------------------------------------------------------------------------

    def resolve(self, raw: str) -> s.ResolveResponse:
        link = parse_link(raw)  # LinkParseError -> 400
        if link.type == "number":
            # A bare number can be a team ID or a league ID (often both exist): look up both.
            entry = self._maybe(lambda: Entry.model_validate(self.client.entry(link.id)))
            page = self._maybe(lambda: LeagueStandings.model_validate(self.client.league_standings(link.id)))
            if entry and page:
                return s.ResolveResponse(
                    type="choice", id=link.id, team_name=entry.name,
                    manager_name=f"{entry.player_first_name} {entry.player_last_name}", league_name=page.league.name,
                    members=self._members(page), more_members=page.standings.has_next,
                )
            if page:
                return self._league_response(link.id, page)
            if not entry:
                raise FPLNotFound(f"No team or league {link.id}")
            return self._team_response(entry)
        if link.type == "team":
            return self._team_response(Entry.model_validate(self.client.entry(link.id)))  # 404 if it doesn't exist
        return self._league_response(link.id, LeagueStandings.model_validate(self.client.league_standings(link.id)))

    @staticmethod
    def _maybe(fetch: Callable[[], object]):
        try:
            return fetch()
        except FPLNotFound:
            return None

    @staticmethod
    def _members(page: LeagueStandings) -> list[s.Member]:
        return [
            s.Member(entry=r.entry, player_name=r.player_name, entry_name=r.entry_name, rank=r.rank, total=r.total)
            for r in page.standings.results
        ]

    def _team_response(self, entry: Entry) -> s.ResolveResponse:
        league_id = self._pick_league(None, _private_leagues(entry))
        if league_id:
            self._submit(league_id, lambda: self._prefetch(league_id, entry.id))
        return s.ResolveResponse(type="team", id=entry.id)

    def _league_response(self, league_id: int, page: LeagueStandings) -> s.ResolveResponse:
        # Start loading rivals while the user finds themselves in the list.
        self._submit(league_id, lambda: self._prefetch(league_id, None))
        return s.ResolveResponse(
            type="league", id=league_id, league_name=page.league.name, members=self._members(page),
            more_members=page.standings.has_next,
        )

    # ---- team screen -----------------------------------------------------------------------

    def team(self, entry_id: int, league_id: int | None, wait_rivals: bool = False) -> s.TeamResponse:
        """With wait_rivals=False, rivals not yet loaded are fetched in the background and the
        response says how far along that is (`rivals`); ask again when it's ready."""
        ctx = self.context()
        entry = Entry.model_validate(self.client.entry(entry_id))
        state = load_state(self.client, entry_id, ctx.data.bootstrap, ctx.now)
        leagues = _private_leagues(entry)
        league_id = self._pick_league(league_id, leagues)
        bundle = self._league(league_id, entry, state.picks_gw, wait=wait_rivals) if league_id else None
        ownership = bundle.ownership if bundle else NO_RIVALS

        lineups = []
        for gw in ctx.gws:
            lineup = self._lineup(state.element_ids, gw, ctx)
            rivals_avg = self._rivals_avg(bundle, gw, ctx) if bundle else None
            lineups.append(self._lineup_gw(gw, lineup, rivals_avg))

        squad = sorted(state.element_ids, key=lambda p: (ctx.elements[p].element_type, p))
        return s.TeamResponse(
            entry=entry_id,
            team_name=entry.name,
            manager_name=f"{entry.player_first_name} {entry.player_last_name}",
            picks_gw=state.picks_gw,
            free_transfers=state.free_transfers,
            bank=state.bank,
            leagues=leagues,
            standing=bundle.standing if bundle else None,
            rivals=bundle.progress if bundle else None,
            gameweeks=[s.Gameweek(id=g, name=ctx.events[g].name, deadline=ctx.events[g].deadline_time) for g in ctx.gws],
            lineups=lineups,
            squad=squad,
            players=self._players(squad, ctx, ownership, state),
            clubs=self._clubs(ctx),
            facts=self._facts(state, bundle),
            chips_left=_chips_left(state.chips),
        )

    # ---- plans -----------------------------------------------------------------------------

    def plans(
        self, entry_id: int, league_id: int | None, strategy: str, horizon: int, max_hits: int,
        *, wildcard: int | None = None, freehit: int | None = None, bboost: int | None = None, tcap: int | None = None,
        chips: bool = True, keep: Sequence[int] = (), ban: Sequence[int] = (),
    ) -> s.PlansResponse:
        """wildcard / freehit / bboost / tcap: the GW the user chose to play that chip in (a chosen
        Bench Boost week counts the bench fully, so the plan builds it). chips: whether the
        planner may play Bench Boost and Triple Captain when they're worth it. keep: players of
        theirs the plan must not sell; ban: players it must not buy (both for "what if" questions)."""
        ctx = self.context()
        horizon = max(1, min(horizon, len(ctx.gws)))
        keep, ban = tuple(sorted(set(keep))), tuple(sorted(set(ban)))
        chosen = (wildcard, freehit, bboost, tcap)
        key = (entry_id, league_id, strategy, horizon, max_hits, chosen, chips, keep, ban, ctx.gws[0])
        with self._lock:
            hit = self._cached_plans(key)
            if hit is not None:
                return hit
            key_lock = self._plan_locks.setdefault(key, threading.Lock())
        # Identical requests arriving together (plans page, chip advice, reasons) wait for one solve.
        with key_lock:
            with self._lock:
                hit = self._cached_plans(key)
                if hit is not None:
                    return hit
            try:
                with SOLVE_GATE:
                    return self._solve_plans(key, entry_id, league_id, strategy, horizon, max_hits, chosen, chips, ctx, keep, ban)
            finally:
                with self._lock:
                    self._plan_locks.pop(key, None)

    def _cached_plans(self, key: tuple) -> s.PlansResponse | None:
        """A plan set solved for the same request and gameweek within PLAN_FRESH (call under _lock)."""
        found = self._plans.get(key)
        if found is None:
            return None
        response, solved_at = found
        if time.monotonic() - solved_at > PLAN_FRESH:
            del self._plans[key]
            return None
        self._plans.move_to_end(key)
        return response

    def _solve_plans(self, key, entry_id, league_id, strategy, horizon, max_hits, chosen, chips, ctx, keep=(), ban=()) -> s.PlansResponse:
        wildcard, freehit, bboost, tcap = chosen
        entry = Entry.model_validate(self.client.entry(entry_id))
        leagues = _private_leagues(entry)
        league_id = self._pick_league(league_id, leagues)
        state = load_state(self.client, entry_id, ctx.data.bootstrap, ctx.now)
        bundle = self._league(league_id, entry, state.picks_gw) if league_id else None
        ownership = bundle.ownership if bundle else NO_RIVALS

        gws = ctx.gws[:horizon]
        forced = []
        for name, gw in ((WILDCARD, wildcard), (FREE_HIT, freehit), (BENCH_BOOST, bboost), (TRIPLE_CAPTAIN, tcap)):
            if gw is None:
                continue
            if gw not in gws:
                raise InvalidRequestError(f"GW{gw} isn't in this plan (GW{gws[0]} to GW{gws[-1]}).")
            if window_for(state.chips, name, gw) is None:
                raise InvalidRequestError(f"You don't have a {CHIP_LABELS[name]} to play in GW{gw}.")
            forced.append((gw, name))
        if len({gw for gw, _ in forced}) < len(forced):
            raise InvalidRequestError("Only one chip can be played per gameweek.")
        settings = Settings(
            gws, strategy=strategy, max_hits=max_hits, chips=state.chips,
            auto_chips=AUTO_CHIPS if chips else frozenset(), forced_chips=tuple(forced),
            keep=frozenset(keep),
        )
        owned = set(state.element_ids)
        if not set(keep) <= owned:
            raise InvalidRequestError("You can only keep players who are in your squad.")
        pool = [p for p in build_pool(ctx.data.bootstrap, ctx.projection, state, gws) if p.element in owned or p.element not in ban]
        pool = with_crowd(pool, owned_shares(self._template_file(state.picks_gw)))
        plan_set = make_plans(pool, state, settings, ownership)
        g0 = gws[0]
        rivals_avg = self._rivals_avg(bundle, g0, ctx) if bundle else None
        before = self._lineup_gw(g0, self._lineup(state.element_ids, g0, ctx), rivals_avg)

        sell = {p.element: p.sell_price for p in state.players}
        pool_by_id = {p.element: p for p in pool}
        plans = [self._plan(p, ctx, state, bundle, before, rivals_avg, sell, pool_by_id, horizon) for p in plan_set.plans]

        referenced = set(state.element_ids)
        for plan in plans:
            for gw in plan.gameweeks:
                referenced.update(m.player_in for m in gw.moves)
            referenced.update(t.player for t in plan.threats)
            if plan.head_to_head:
                referenced.update(plan.head_to_head.their_differentials)
                referenced.add(plan.head_to_head.their_captain)

        response = s.PlansResponse(
            entry=entry_id, strategy=strategy, horizon=horizon, max_hits=max_hits, gws=list(gws),
            deadline=ctx.events[gws[0]].deadline_time,
            chips_left=_chips_left(state.chips), wildcard_gw=wildcard, freehit_gw=freehit, bboost_gw=bboost, tcap_gw=tcap,
            auto_chips=chips,
            free_transfers=state.free_transfers, bank=state.bank,
            standing=bundle.standing if bundle else None,
            captain_note=self._captain_note(plans[0], ctx, ownership) if plans else "",
            plans=plans,
            players=self._players(referenced, ctx, ownership, state),
            clubs=self._clubs(ctx),
            facts=self._facts(state, bundle),
            seconds=round(plan_set.seconds, 2),
        )
        # Plans made before every rival's squad was in are kept only until those arrive.
        if bundle is None or bundle.progress.ready:
            with self._lock:
                self._plans[key] = (response, time.monotonic())
                while len(self._plans) > PLAN_CACHE_SIZE:
                    self._plans.popitem(last=False)
        return response

    def _plan(self, plan: OptPlan, ctx, state, bundle, before, rivals_avg, sell, pool_by_id, horizon) -> s.Plan:
        sol = plan.solution
        first = sol.first
        gws = []
        for gw in sol.gameweeks:
            moves = [
                s.Move(player_out=o, player_in=i, out_price=sell.get(o, pool_by_id[o].sell_price), in_price=pool_by_id[i].buy_price)
                for o, i in paired_transfers(gw, pool_by_id)
            ]
            chip_x = self._chip_xpts(gw, ctx)
            gws.append(s.PlanGw(gw=gw.gw, moves=moves, hits=gw.hits, free_transfers=gw.free_transfers,
                                bank=gw.bank, captain=gw.captain, vice=gw.vice,
                                chip=gw.chip, chip_xpts=round(chip_x, 2) if gw.chip else None))
            if gw.chip != FREE_HIT:
                for o, i in paired_transfers(gw, pool_by_id):
                    sell[i] = pool_by_id[i].buy_price  # bought in the plan: sells for what was paid
        g0 = first.gw
        chip_total = sum(g.chip_xpts or 0.0 for g in gws)
        after_xpts = (sum(ctx.xpts.get(p, {}).get(g0, 0.0) for p in first.starting) + ctx.xpts.get(first.captain, {}).get(g0, 0.0)
                      + self._chip_xpts(first, ctx))
        after = s.LineupGw(
            gw=g0, starting=list(first.starting), bench=list(first.bench), captain=first.captain, vice=first.vice,
            xpts=round(after_xpts, 2), rivals_avg=rivals_avg,
            edge=round(after_xpts - rivals_avg, 2) if rivals_avg is not None else None,
        )
        tag = "roll" if plan.is_roll else ("hit" if first.hits else "free")
        if plan.is_roll:
            next_ft = sol.gameweeks[1].free_transfers if len(sol.gameweeks) > 1 else None
            summary = "No transfer this week." + (f" Save it: {next_ft} free transfers in GW{sol.gameweeks[1].gw}." if next_ft else "")
        else:
            summary = f"{plan.xpts_gain:+.1f} xPts over {horizon} GW{'s' if horizon > 1 else ''} vs making no transfers"
            summary += f", after {4 * plan.hits} pts of hits." if plan.hits else "."
        last = gws[-1]
        ft_after = last.free_transfers if last.chip in (WILDCARD, FREE_HIT) else min(last.free_transfers - (len(last.moves) - last.hits) + 1, 5)
        if not plan.is_roll:
            summary += f" Leaves {ft_after} free transfer{'s' if ft_after != 1 else ''} for GW{last.gw + 1}."
        chip_weeks = [g for g in gws if g.chip]
        if chip_weeks:
            summary += " Chips: " + ", ".join(
                f"{CHIP_LABELS[g.chip]} in GW{g.gw}" + (f" (+{g.chip_xpts:.1f})" if g.chip in (BENCH_BOOST, TRIPLE_CAPTAIN) else "")
                for g in chip_weeks
            ) + "."
        return s.Plan(
            rank=plan.rank, tag=tag, is_roll=plan.is_roll, proven_optimal=sol.proven_optimal, hits=plan.hits,
            xpts=round(plan.xpts, 2), xpts_gain=round(plan.xpts_gain, 2), chip_xpts=round(chip_total, 2),
            differential_gain=round(plan.differential_gain, 2),
            summary=summary, gameweeks=gws, before=before, after=after,
            threats=self._threats(set(first.squad), g0, ctx, bundle) if bundle else [],
            head_to_head=self._head_to_head(first, g0, ctx, bundle, after_xpts) if bundle else None,
        )

    @staticmethod
    def _chip_xpts(gw, ctx: SeasonContext) -> float:
        """Expected points a Bench Boost or Triple Captain adds that week (0 otherwise)."""
        x = lambda p: ctx.xpts.get(p, {}).get(gw.gw, 0.0)
        if gw.chip == BENCH_BOOST:
            return sum(x(p) for p in gw.bench)
        if gw.chip == TRIPLE_CAPTAIN:
            return x(gw.captain)
        return 0.0

    def plan(
        self, entry_id: int, league_id: int | None, strategy: str, horizon: int, max_hits: int, rank: int,
        *, wildcard: int | None = None, freehit: int | None = None, bboost: int | None = None, tcap: int | None = None,
        chips: bool = True,
    ) -> tuple[s.PlansResponse, s.Plan]:
        resp = self.plans(entry_id, league_id, strategy, horizon, max_hits, wildcard=wildcard, freehit=freehit,
                          bboost=bboost, tcap=tcap, chips=chips)
        plan = next((p for p in resp.plans if p.rank == rank), None)
        if plan is None:
            raise NotFoundError("That plan isn't available any more.")
        return resp, plan

    # ---- phase 7: chip planner -------------------------------------------------------------

    def chips(self, entry_id: int, league_id: int | None) -> s.ChipsResponse:
        """What each chip left is projected to add in every week to the end of its window (up to
        CHIP_LOOKAHEAD weeks), and whether to play it now. Uses the squad as of the last deadline."""
        ctx = self.context()
        key = (entry_id, league_id, ctx.built_at)
        with self._lock:
            if key in self._chips:
                return self._chips[key]
        entry = Entry.model_validate(self.client.entry(entry_id))
        league_id = self._pick_league(league_id, _private_leagues(entry))
        state = load_state(self.client, entry_id, ctx.data.bootstrap, ctx.now)
        bundle = self._league(league_id, entry, state.picks_gw, wait=False) if league_id else None
        ownership = bundle.ownership if bundle else NO_RIVALS
        gws = ctx.chip_gws
        position = {e.id: e.element_type for e in ctx.elements.values()}
        pool_for = lambda g: build_pool(ctx.data.bootstrap, ctx.projection, state, (g,))
        outlooks = chip_outlook(state.chips, state, gws, position, ctx.xpts, pool_for)

        counts = fixture_counts(((f.event, f.team_h, f.team_a) for f in ctx.data.fixtures), ctx.teams, gws)
        short = lambda ids: [ctx.teams[t].short_name for t in ids]
        out = []
        referenced = set(state.element_ids)
        for o in outlooks:
            weeks = [
                s.ChipWeekOut(gw=w.gw, xpts=round(w.xpts, 1), players=list(w.players),
                              blanks=short(counts[w.gw][0]), doubles=short(counts[w.gw][1]),
                              squad=self._chip_squad(w.squad, w.gw, ctx, state if o.chip == FREE_HIT else None) if w.squad else None)
                for w in o.weeks
            ]
            for w in o.weeks:
                referenced.update(w.players)
                referenced.update(w.squad)
            plan_link = o.best_gw if o.best_gw in ctx.gws and o.chip in (BENCH_BOOST, FREE_HIT, TRIPLE_CAPTAIN) else None
            out.append(s.ChipOutlookOut(
                name=o.chip, label=CHIP_LABELS[o.chip], start=o.window.start, stop=o.window.stop,
                ranked=bool(o.weeks), advised=o.chip in ADVISED, weeks=weeks, best_gw=o.best_gw,
                play_now=o.play_now and o.chip in ADVISED, close=list(o.close),
                lines=_chip_lines(o, gws[0], o.chip in ADVISED), plan_link=plan_link,
            ))
        covered = {(o.window.name, o.window.start) for o in outlooks}
        later = [c for c in _chips_left(state.chips) if (c.name, c.start) not in covered]

        odd = [g for g in gws if counts[g][0] or counts[g][1]]
        if odd:
            parts = []
            for g in odd:
                blanks, doubles = counts[g]
                bits = ([f"{len(blanks)} club{'s' if len(blanks) != 1 else ''} without a match"] if blanks else []) + (
                    [f"{len(doubles)} club{'s' if len(doubles) != 1 else ''} playing twice"] if doubles else [])
                parts.append(f"GW{g}: {' and '.join(bits)}")
            fixture_note = "Blank and double gameweeks: " + "; ".join(parts) + "."
        else:
            fixture_note = (f"No blank or double gameweeks are scheduled from GW{gws[0]} to GW{gws[-1]}, so the weeks differ "
                            "only by fixtures. If FPL moves matches, the best weeks can change: check back each week.")

        response = s.ChipsResponse(
            entry=entry_id, gws=list(gws), deadline=ctx.events[gws[0]].deadline_time, chips=out, later=later,
            gameweeks=[s.Gameweek(id=g, name=ctx.events[g].name, deadline=ctx.events[g].deadline_time) for g in gws],
            fixture_note=fixture_note,
            players=self._players(referenced, ctx, ownership, state, gws=gws), clubs=self._clubs(ctx),
            facts=self._facts(state, None)[:1] + ["Every week is scored with the squad you have now; transfers before then change it."],
        )
        with self._lock:
            self._chips[key] = response
            while len(self._chips) > PLAN_CACHE_SIZE:
                self._chips.popitem(last=False)
        return response

    def _chip_squad(self, squad, gw: int, ctx: SeasonContext, priced_for: SquadState | None = None) -> s.ChipSquad:
        """A squad laid out for one week (best XI and captain). priced_for: add its cost and that
        manager's budget (a Free Hit must cost no more than their squad's selling value plus the bank)."""
        lineup = self._lineup(squad, gw, ctx)
        out = s.ChipSquad(starting=list(lineup.starting), bench=list(lineup.bench), captain=lineup.captain,
                          vice=lineup.vice, xpts=round(lineup.xpts, 1))
        if priced_for is not None:
            state = priced_for
            sell = {p.element: p.sell_price for p in state.players}
            out.cost = sum(sell.get(p, ctx.elements[p].now_cost) for p in squad)
            out.budget = state.bank + sum(sell.values())
        return out

    def bench_boost_build(self, entry_id: int, league_id: int | None, strategy: str, gw: int) -> s.BenchBuildResponse:
        """A Bench Boost in `gw` with the bench built for it: Plan 1 with that week chosen, its
        transfers up to `gw`, and the squad that week. Only for weeks Plans can reach (5 ahead)."""
        ctx = self.context()
        if gw not in ctx.gws:
            raise InvalidRequestError(f"Plans reach GW{ctx.gws[0]} to GW{ctx.gws[-1]}; GW{gw} can be built from GW{gw - len(ctx.gws) + 1}.")
        first = ctx.gws[0]
        horizon = min(len(ctx.gws), max(4, gw - first + 1))  # same as the page's "Plan around" link
        resp = self.plans(entry_id, league_id, strategy, horizon, 0, bboost=gw, chips=False)
        if not resp.plans:
            raise NotFoundError("The planner couldn't build a plan for that week.")
        plan = resp.plans[0]
        now = set(plan.before.starting) | set(plan.before.bench)
        squad = set(now)
        weeks = []
        for g in plan.gameweeks:
            if g.gw > gw:
                break
            weeks.append(s.ChipWeekMoves(gw=g.gw, moves=g.moves, hits=g.hits))
            if g.chip != FREE_HIT:
                for m in g.moves:
                    squad.discard(m.player_out)
                    squad.add(m.player_in)
        x = lambda p: ctx.xpts.get(p, {}).get(gw, 0.0)
        built = self._chip_squad(squad, gw, ctx)
        boost_now = sum(x(p) for p in self._lineup(now, gw, ctx).bench)
        state = load_state(self.client, entry_id, ctx.data.bootstrap, ctx.now)  # cached: selling prices for the cards
        referenced = squad | now | {m.player_in for w in weeks for m in w.moves}
        return s.BenchBuildResponse(
            gw=gw, strategy=strategy, horizon=horizon, weeks=weeks, squad=built,
            boost_xpts=round(sum(x(p) for p in built.bench), 1), boost_now_xpts=round(boost_now, 1),
            plan_gain=round(plan.xpts_gain, 1),
            players=self._players(referenced, ctx, NO_RIVALS, state, gws=ctx.chip_gws), clubs=self._clubs(ctx),
        )

    # ---- phase 8: analysis and what-if -----------------------------------------------------

    def _every_player(self, ctx: SeasonContext, state: SquadState, gws) -> dict[int, PoolPlayer]:
        """A PoolPlayer for every player (owned ones at their selling price)."""
        sell = {p.element: p.sell_price for p in state.players}
        return {
            e.id: PoolPlayer(e.id, e.element_type, e.team, e.now_cost, sell.get(e.id, e.now_cost),
                             {g: ctx.xpts.get(e.id, {}).get(g, 0.0) for g in gws})
            for e in ctx.elements.values()
        }

    def _buyable(self, ctx: SeasonContext) -> set[int]:
        return {e.id for e in ctx.elements.values() if e.status != "u" and e.can_transact}

    def _setup(self, entry_id: int, league_id: int | None, horizon: int, rivals: bool = True):
        """rivals=False skips the league entirely (what-if doesn't use rivals)."""
        ctx = self.context()
        entry = Entry.model_validate(self.client.entry(entry_id))
        league_id = self._pick_league(league_id, _private_leagues(entry)) if rivals else None
        state = load_state(self.client, entry_id, ctx.data.bootstrap, ctx.now)
        bundle = self._league(league_id, entry, state.picks_gw) if league_id else None
        gws = ctx.gws[:max(1, min(horizon, len(ctx.gws)))]
        return ctx, state, bundle, gws

    def analysis(self, entry_id: int, league_id: int | None, strategy: str, horizon: int) -> s.AnalysisResponse:
        ctx, state, bundle, gws = self._setup(entry_id, league_id, horizon)
        ownership = bundle.ownership if bundle else NO_RIVALS
        players = self._every_player(ctx, state, gws)
        availability = {}
        for e in ctx.elements.values():
            chance = e.chance_of_playing_next_round
            availability[e.id] = (chance if chance is not None else (0 if e.status in {"i", "s", "u"} else 100)) / 100
        spots = analyse(state, players, self._buyable(ctx), gws, availability, ownership, Settings(gws, strategy=strategy).weight)
        referenced = set(state.element_ids) | {r.element for sp in spots for r in sp.replacements}
        return s.AnalysisResponse(
            entry=entry_id, strategy=strategy, gws=list(gws), bank=state.bank,
            spots=[
                s.SpotOut(player=sp.element, level=sp.level, reason=sp.reason, gap=sp.gap,
                          replacements=[s.ReplacementOut(player=r.element, gain=r.gain, weighted_gain=r.weighted_gain) for r in sp.replacements])
                for sp in spots
            ],
            players=self._players(referenced, ctx, ownership, state),
            clubs=self._clubs(ctx),
        )

    def what_if(self, req: s.WhatIfRequest) -> s.WhatIfResponse:
        ctx, state, _, gws = self._setup(req.team, req.league, req.horizon, rivals=False)
        players = self._every_player(ctx, state, gws)
        names = {e.id: e.web_name for e in ctx.elements.values()}
        settings = Settings(gws, strategy=req.strategy, chips=state.chips)
        moves = [WhatIfMove(m.gw, m.out, m.into) for m in req.moves]
        swaps = [WhatIfSwap(sw.gw, sw.bench, sw.start) for sw in req.swaps]
        sol, problems = build_plan(state, players, names, settings, moves, req.captains, req.chips, swaps)
        auto, _ = build_plan(state, players, names, settings, moves, {}, req.chips)  # best XI and captain each week
        base, _ = build_plan(state, players, names, settings)
        sell = {p.element: p.sell_price for p in state.players}
        weeks = []
        for gw in sol.gameweeks:
            pairs = paired_transfers(gw, players)
            weeks.append(s.WhatIfWeek(
                gw=gw.gw, hits=gw.hits, free_transfers=gw.free_transfers, bank=gw.bank, chip=gw.chip,
                moves=[s.Move(player_out=o, player_in=i, out_price=sell.get(o, players[o].sell_price), in_price=players[i].buy_price) for o, i in pairs],
                squad=list(gw.squad), starting=list(gw.starting), bench=list(gw.bench), captain=gw.captain, vice=gw.vice,
                xpts=round(week_points(gw, players), 2),
                best_xi_xpts=round(week_points(auto.gameweeks[len(weeks)], players), 2),
                own_lineup=set(gw.starting) != set(auto.gameweeks[len(weeks)].starting),
            ))
            if gw.chip != FREE_HIT:
                for o, i in pairs:
                    sell[i] = players[i].buy_price
        total = sum(w.xpts for w in weeks)
        base_total = sum(week_points(g, players) for g in base.gameweeks)
        last = sol.gameweeks[-1]
        ft_after = last.free_transfers if last.chip in (WILDCARD, FREE_HIT) else min(last.free_transfers - (len(last.transfers_in) - last.hits) + 1, 5)
        return s.WhatIfResponse(
            entry=req.team, gws=list(gws), weeks=weeks, xpts=round(total, 2), no_transfers_xpts=round(base_total, 2),
            xpts_gain=round(total - base_total, 2), free_transfers_after=ft_after,
            problems=[s.WhatIfProblemOut(gw=p.gw, message=p.message) for p in problems],
            chips_left=_chips_left(state.chips),
        )

    # ---- this week -------------------------------------------------------------------------

    def week(self, entry_id: int, league_id: int | None) -> s.WeekResponse:
        """News for the coming gameweek, all from data already loaded: what FPL managers are
        buying and selling, each club's next fixtures, flagged players in the user's and rivals'
        squads, and last gameweek's team of the week."""
        ctx = self.context()
        entry = Entry.model_validate(self.client.entry(entry_id))
        state = load_state(self.client, entry_id, ctx.data.bootstrap, ctx.now)
        league_id = self._pick_league(league_id, _private_leagues(entry))
        bundle = self._league(league_id, entry, state.picks_gw, wait=False) if league_id else None
        ownership = bundle.ownership if bundle else NO_RIVALS
        g0 = ctx.gws[0]
        elements = ctx.elements.values()

        def mover(e: Element, count: int) -> s.WeekMover:
            return s.WeekMover(player=e.id, count=count)

        top_in = sorted(elements, key=lambda e: -e.transfers_in_event)[:WEEK_TOP_N]
        top_out = sorted(elements, key=lambda e: -e.transfers_out_event)[:WEEK_TOP_N]

        def flag(e: Element, mine: bool) -> s.WeekFlag | None:
            doubt = e.status in DOUBT_STATUSES or e.chance_of_playing_next_round not in (None, 100)
            ban_near = ban_threshold(e.yellow_cards, g0)
            if not doubt and ban_near is None:
                return None
            return s.WeekFlag(
                player=e.id, mine=mine, rivals_owned=ownership.owned.get(e.id, 0),
                chance=e.chance_of_playing_next_round if doubt else None, news=e.news if doubt else "",
                yellow_cards=e.yellow_cards, ban_at=ban_near,
            )

        mine = set(state.element_ids)
        flags = [f for f in (flag(ctx.elements[p], True) for p in state.element_ids) if f]
        rival_only = sorted((p for p in ownership.owned if p not in mine and p in ctx.elements), key=lambda p: -ownership.owned[p])
        flags += [f for f in (flag(ctx.elements[p], False) for p in rival_only) if f][:WEEK_RIVAL_FLAGS]

        ticker = []
        for t in ctx.teams.values():
            gws = [s.TickerGw(gw=g, fixture=ctx.fixture_labels.get((t.id, g), "—"), difficulty=ctx.fixture_difficulty.get((t.id, g), [])) for g in ctx.gws]
            ratings = [d for g in gws for d in (g.difficulty or [BLANK_DIFFICULTY])]
            ticker.append(s.TickerRow(club=t.short_name, name=t.name, gws=gws, avg_difficulty=round(sum(ratings) / len(ratings), 2)))
        ticker.sort(key=lambda r: (r.avg_difficulty, r.club))

        dream: list[s.DreamPlayer] = []
        last = ctx.data.live.get(ctx.finished_gw)
        if last:
            picked = [el for el in last.elements if el.stats.in_dreamteam and el.id in ctx.elements]
            picked.sort(key=lambda el: (ctx.elements[el.id].element_type, -el.stats.total_points))
            dream = [s.DreamPlayer(player=el.id, points=el.stats.total_points, mine=el.id in mine, rivals_owned=ownership.owned.get(el.id, 0)) for el in picked]

        x0 = lambda p: ctx.xpts.get(p, {}).get(g0, 0.0)
        xi = self._lineup(state.element_ids, g0, ctx).starting
        captains = [
            s.CaptainOption(player=p, xpts=round(x0(p), 2), rivals_owned=ownership.owned.get(p, 0),
                            rivals_captained=round(ownership.captain_share(p) * ownership.n_rivals))
            for p in sorted(xi, key=lambda p: -x0(p))[:CAPTAIN_OPTIONS]
        ]

        template = self._template(state, ctx)
        news = self._news(state, ctx, ownership)
        referenced = {m.id for m in top_in + top_out} | {f.player for f in flags} | {d.player for d in dream} | {c.player for c in captains}
        if template:
            referenced |= {p.player for group in (template.most_owned, template.captains, template.you_lack, template.your_differentials) for p in group}
        if news:
            referenced |= {p for item in news.yours + news.availability for p in item.players}
        return s.WeekResponse(
            gw=g0, deadline=ctx.events[g0].deadline_time, last_gw=ctx.finished_gw or None,
            n_rivals=ownership.n_rivals, rivals_ready=bundle.progress.ready if bundle else True,
            top_in=[mover(e, e.transfers_in_event) for e in top_in if e.transfers_in_event > 0],
            top_out=[mover(e, e.transfers_out_event) for e in top_out if e.transfers_out_event > 0],
            flags=flags, captains=captains, ticker=ticker, dream_team=dream, template=template, news=news,
            players=self._players(referenced, ctx, ownership, state), clubs=self._clubs(ctx),
        )

    def _news(self, state: SquadState, ctx: SeasonContext, ownership: LeagueOwnership) -> s.NewsOut | None:
        """Headlines from the last few days that name the user's players, then injury and team
        news about anyone else, rivals' players first. For reading only: projections never use them."""
        if self.news is None:
            return None
        items = self.news.items()
        matcher = self._matchers.get(ctx.built_at)
        if matcher is None:
            self._matchers.clear()
            matcher = self._matchers[ctx.built_at] = Matcher(ctx.elements.values(), ctx.teams.values())
        mine = set(state.element_ids)
        yours: list[s.NewsItemOut] = []
        others: list[tuple[int, s.NewsItemOut]] = []
        for item in items:  # newest first
            tags = matcher.tag(item)
            if not tags.players and not tags.clubs:
                continue
            players = sorted(tags.players, key=lambda p: (p not in mine, -ownership.owned.get(p, 0)))[:4]
            out = s.NewsItemOut(title=item.title, url=item.url, source=item.source, published=item.published,
                                players=players, clubs=[ctx.teams[c].short_name for c in tags.clubs][:3], availability=tags.availability)
            if mine & set(tags.players):
                yours.append(out)
            elif tags.availability:
                rivals_own = max((ownership.owned.get(p, 0) for p in tags.players), default=0)
                others.append((rivals_own, out))
        others.sort(key=lambda x: (-(x[0] > 0), -x[1].published.timestamp()))
        return s.NewsOut(sources=self.news.sources, yours=yours[:NEWS_SHOWN], availability=[o for _, o in others][:NEWS_SHOWN])

    def _template_file(self, gw: int) -> dict:
        """The newest top-1k summary up to `gw` ({} if none yet), read once per process."""
        data = self._template_files.get(gw)
        if data is None:
            data = self._template_files[gw] = load_template(gw) or {}
        return data

    def _template(self, state: SquadState, ctx: SeasonContext) -> s.TemplateOut | None:
        """The user's squad against what the top managers own (backend/data/template, saved once
        per gameweek by a scheduled Action; never fetched here). None until a file exists."""
        data = self._template_file(state.picks_gw)
        if not data:
            return None
        shares = {int(k): v for k, v in data["players"].items() if int(k) in ctx.elements}
        mine = set(state.element_ids)
        g0 = ctx.gws[0]
        x0 = lambda p: ctx.xpts.get(p, {}).get(g0, 0.0)
        row = lambda p: s.TemplatePlayer(player=p, own=shares.get(p, [0, 0, 0])[0], start=shares.get(p, [0, 0, 0])[1],
                                         captain=shares.get(p, [0, 0, 0])[2], mine=p in mine)
        by_own = sorted(shares, key=lambda p: -shares[p][0])
        return s.TemplateOut(
            gw=data["gw"], n=data["n"], source=data["source"],
            most_owned=[row(p) for p in by_own[:TEMPLATE_TOP]],
            captains=[row(p) for p in sorted(shares, key=lambda p: -shares[p][2])[:3] if shares[p][2] > 0],
            you_lack=[row(p) for p in by_own if p not in mine and shares[p][0] >= TEMPLATE_CORE][:5],
            your_differentials=[row(p) for p in sorted(mine, key=lambda p: -x0(p)) if shares.get(p, [0])[0] < TEMPLATE_RARE][:5],
            overlap=sum(1 for p in by_own[:15] if p in mine),
        )

    # ---- rivals ----------------------------------------------------------------------------

    def league_view(self, entry_id: int, league_id: int | None) -> s.LeagueViewResponse:
        """The league table with each manager's projection for the coming gameweek, where the
        table would stand after it, and the players that separate each rival from the user."""
        ctx = self.context()
        entry = Entry.model_validate(self.client.entry(entry_id))
        state = load_state(self.client, entry_id, ctx.data.bootstrap, ctx.now)
        league_id = self._pick_league(league_id, _private_leagues(entry))
        g0 = ctx.gws[0]
        if not league_id:
            return s.LeagueViewResponse(gw=g0, league=None, ready=True, rows=[], players={}, clubs=self._clubs(ctx))
        bundle = self._league(league_id, entry, state.picks_gw, wait=False)
        x0 = lambda p: ctx.xpts.get(p, {}).get(g0, 0.0)
        mine = self._lineup(state.element_ids, g0, ctx)
        my_squad = set(state.element_ids)
        me = bundle.standing
        rows = [s.LeagueRow(
            entry=entry_id, name=f"{entry.player_first_name} {entry.player_last_name}", entry_name=entry.name, is_me=True,
            rank=me.rank, total=me.total, xpts=round(mine.xpts, 2), projected_total=None, projected_rank=None, captain=mine.captain,
        )]
        referenced = {mine.captain}
        for r in bundle.rows:
            if r.entry == entry_id or r.entry not in set(self._rival_ids(bundle.rows, entry_id)):
                continue
            picks = bundle.rival_picks.get(r.entry)
            row = s.LeagueRow(entry=r.entry, name=r.player_name, entry_name=r.entry_name, is_me=False, rank=r.rank, total=r.total,
                              xpts=None, projected_total=None, projected_rank=None, captain=None)
            if picks:
                squad = [p.element for p in picks.picks if p.element in ctx.elements]
                theirs = self._lineup(squad, g0, ctx)
                row.xpts = round(theirs.xpts, 2)
                row.captain = next((p.element for p in picks.picks if p.is_captain and p.element in ctx.elements), None)
                row.differentials = sorted((p for p in theirs.starting if p not in my_squad), key=lambda p: -x0(p))[:3]
                row.my_differentials = sorted((p for p in mine.starting if p not in squad), key=lambda p: -x0(p))[:3]
                row.shared = len(my_squad & set(squad))
                referenced |= set(row.differentials) | set(row.my_differentials) | ({row.captain} if row.captain else set())
            rows.append(row)
        for row in rows:
            if row.total is not None and row.xpts is not None:
                row.projected_total = round(row.total + row.xpts, 1)
        ranked = sorted((r for r in rows if r.projected_total is not None), key=lambda r: -r.projected_total)
        if bundle.progress.ready:
            for i, row in enumerate(ranked, 1):
                row.projected_rank = i
        rows.sort(key=lambda r: (r.rank is None, r.rank or 0))
        return s.LeagueViewResponse(
            gw=g0, league=me.league, ready=bundle.progress.ready, rows=rows,
            players=self._players(referenced, ctx, bundle.ownership, state), clubs=self._clubs(ctx),
        )

    # ---- the week's league preview (shareable, no team needed) -----------------------------

    def league_preview(self, league_id: int) -> s.LeaguePreviewResponse:
        """The coming gameweek for a whole league, for a link shared in its group chat: each
        manager's projection (best XI and captain of their last-deadline squad), the table it
        projects, last week's captain picks and the league's biggest differential. Uses the top
        N_RIVALS + 1 on page 1 of the standings, the same squads the rest of the app loads."""
        ctx = self.context()
        key = (league_id, ctx.built_at)
        with self._lock:
            if key in self._previews:
                return self._previews[key]
        response = self._league_preview(league_id, ctx)
        with self._lock:
            self._previews[key] = response
            while len(self._previews) > 4 * PLAN_CACHE_SIZE:
                self._previews.popitem(last=False)
        return response

    def _league_preview(self, league_id: int, ctx: SeasonContext) -> s.LeaguePreviewResponse:
        g0 = ctx.gws[0]
        page, rows = self._standings(league_id)
        bootstrap = ctx.data.bootstrap
        started = latest_started_gameweek(bootstrap.events, self._now())
        if started is None:
            raise NotFoundError("The season hasn't started yet.")
        members = self._rival_ids(rows, None)
        raw = self.client.many_entry_picks(members, started.id)  # throttled, cached
        by_entry = {r.entry: r for r in rows}
        x0 = lambda p: ctx.xpts.get(p, {}).get(g0, 0.0)
        name = lambda p: ctx.elements[p].web_name

        out: list[s.PreviewRow] = []
        squads: dict[int, set[int]] = {}
        captains: dict[int, int] = {}
        for entry_id in members:
            r = by_entry[entry_id]
            picks = EntryPicks.model_validate(raw[entry_id]) if raw.get(entry_id) else None
            if picks is None:
                continue  # joined after that deadline: no squad to project
            squad = [p.element for p in picks.picks if p.element in ctx.elements]
            squads[entry_id] = set(squad)
            captain = next((p.element for p in picks.picks if p.is_captain and p.element in ctx.elements), None)
            if captain is not None:
                captains[captain] = captains.get(captain, 0) + 1
            xpts = self._lineup(squad, g0, ctx).xpts
            out.append(s.PreviewRow(name=r.player_name, entry_name=r.entry_name, rank=r.rank, total=r.total,
                                    xpts=round(xpts, 1), projected_total=round(r.total + xpts, 1)))
        if not out:
            raise NotFoundError("We couldn't load that league's squads yet. Try again in a minute.")
        for i, row in enumerate(sorted(out, key=lambda r: -r.projected_total), 1):
            row.projected_rank = i
        out.sort(key=lambda r: r.rank)

        # The biggest differential: the best-projected player only one manager owns.
        owners: dict[int, list[int]] = {}
        for entry_id, squad in squads.items():
            for p in squad:
                owners.setdefault(p, []).append(entry_id)
        solo = [(x0(p), p, owners[p][0]) for p in owners if len(owners[p]) == 1 and len(squads) > 1]
        differential = None
        if solo:
            xp, p, entry_id = max(solo)
            if xp > 0:
                differential = s.PreviewDifferential(player=name(p), club=ctx.teams[ctx.elements[p].team].short_name,
                                                     owner=by_entry[entry_id].player_name, xpts=round(xp, 1))
        return s.LeaguePreviewResponse(
            gw=g0, deadline=ctx.events[g0].deadline_time, squads_from_gw=started.id,
            league=s.LeagueInfo(id=league_id, name=page.league.name, size=None),
            more_members=page.standings.has_next or len(rows) > len(members),
            rows=out,
            captains=[s.PreviewCaptain(player=name(p), managers=n) for p, n in sorted(captains.items(), key=lambda kv: -kv[1])[:3]],
            differential=differential,
        )

    # ---- last gameweek's review ------------------------------------------------------------

    def _past_projection(self, gw: int, ctx: SeasonContext) -> dict[int, float]:
        """What the model projected for `gw` from data before its deadline (no injury news:
        FPL keeps no history of it). Worked out once per season context."""
        key = (ctx.built_at, gw)
        with self._lock:
            cached = self._past.get(key)
        if cached is None:
            frame = project(ctx.data, train_through=gw - 1, target_gws=(gw,), use_availability=False)
            cached = {int(element): float(v) for (element, g), v in frame["xpts"].items() if g == gw}
            with self._lock:
                self._past = {key: cached}
        return cached

    def review(self, entry_id: int, league_id: int | None) -> s.ReviewResponse:
        """How the last finished gameweek went: points against the model's projection, the
        captain, the biggest surprises, and ground gained or lost on each rival."""
        ctx = self.context()
        entry = Entry.model_validate(self.client.entry(entry_id))
        state = load_state(self.client, entry_id, ctx.data.bootstrap, ctx.now)
        gw = state.picks_gw
        if gw > ctx.finished_gw or gw not in ctx.data.live:
            return s.ReviewResponse(gw=gw, available=False, message=f"GW{gw} is still being played. The review appears once it has finished.")
        if gw < 2:
            return s.ReviewResponse(gw=gw, available=False, message="The review starts after the second gameweek.")
        picks = EntryPicks.model_validate(self.client.entry_picks(entry_id, gw))
        stats = {el.id: el.stats for el in ctx.data.live[gw].elements}
        proj = self._past_projection(gw, ctx)
        pts = lambda p: stats[p].total_points if p in stats else 0
        played = [p for p in picks.picks if p.multiplier > 0]
        starters = [p.element for p in played]
        review_player = lambda p: s.ReviewPlayer(player=p, points=pts(p), projected=round(proj.get(p, 0.0), 1))
        cap = next((p.element for p in played if p.multiplier > 1), None)
        best = max(starters, key=pts) if starters else None
        by_surprise = sorted(starters, key=lambda p: pts(p) - proj.get(p, 0.0))
        my_points = picks.entry_history.points - picks.entry_history.event_transfers_cost

        league_id = self._pick_league(league_id, _private_leagues(entry))
        bundle = self._league(league_id, entry, gw, wait=False) if league_id else None
        rivals = []
        if bundle:
            for r in bundle.rows:
                pk = bundle.rival_picks.get(r.entry)
                if pk:
                    theirs = pk.entry_history.points - pk.entry_history.event_transfers_cost
                    rivals.append(s.ReviewRival(name=r.player_name, entry_name=r.entry_name, points=theirs, swing=my_points - theirs))
        referenced = set(starters)
        return s.ReviewResponse(
            gw=gw, available=True, points=my_points, hit_cost=picks.entry_history.event_transfers_cost,
            projected=round(sum(proj.get(p.element, 0.0) * p.multiplier for p in played), 1),
            captain=review_player(cap) if cap else None, best_captain=review_player(best) if best else None,
            over=[review_player(p) for p in reversed(by_surprise[-REVIEW_MOVERS:]) if pts(p) - proj.get(p, 0.0) > 0],
            under=[review_player(p) for p in by_surprise[:REVIEW_MOVERS] if pts(p) - proj.get(p, 0.0) < 0],
            rivals=rivals,
            players=self._players(referenced, ctx, bundle.ownership if bundle else NO_RIVALS, state), clubs=self._clubs(ctx),
        )

    def all_players(self, entry_id: int, league_id: int | None) -> s.PlayersResponse:
        """Every player with projections and rivals' ownership (if loaded), for the what-if search."""
        ctx = self.context()
        entry = Entry.model_validate(self.client.entry(entry_id))
        league_id = self._pick_league(league_id, _private_leagues(entry))
        state = load_state(self.client, entry_id, ctx.data.bootstrap, ctx.now)
        bundle = self._league(league_id, entry, state.picks_gw, wait=False) if league_id else None
        ownership = bundle.ownership if bundle else NO_RIVALS
        ids = self._buyable(ctx) | set(state.element_ids)
        return s.PlayersResponse(gws=list(ctx.gws), players=self._players(ids, ctx, ownership, state), clubs=self._clubs(ctx))

    def known_names(self) -> frozenset[str]:
        """Every player and club name this season, for the explanation trust check."""
        ctx = self.context()
        names = {e.web_name for e in ctx.elements.values()}
        names |= {t.name for t in ctx.teams.values()} | {t.short_name for t in ctx.teams.values()}
        return frozenset(names)

    # ---- helpers ---------------------------------------------------------------------------

    @staticmethod
    def _pick_league(league_id: int | None, leagues: list[s.LeagueInfo]) -> int | None:
        """None -> the smallest private league with at least MIN_DEFAULT_LEAGUE managers (most
        likely the user's mini-league), else the smallest; 0 -> no league (points only).

        A 2- or 3-manager league (often a head-to-head with one friend) makes the "vs rivals"
        numbers swing wildly, so it's only the default when there's nothing bigger; the user can
        still pick it in the League menu."""
        if league_id == 0:
            return None
        if league_id is None:
            if not leagues:
                return None
            return next((l.id for l in leagues if (l.size or 0) >= MIN_DEFAULT_LEAGUE), leagues[0].id)
        return league_id

    # ---- rivals ----------------------------------------------------------------------------

    def _standings(self, league_id: int) -> tuple[LeagueStandings, list]:
        page = LeagueStandings.model_validate(self.client.league_standings(league_id))
        rows = sorted(page.standings.results, key=lambda r: r.rank)
        if not rows:
            raise NotFoundError("That league has no managers yet.")
        return page, rows

    @staticmethod
    def _rival_ids(rows: list, entry_id: int | None) -> list[int]:
        """The top N on page 1, excluding the user. Without a user yet, one extra so the set
        covers whoever it turns out to be."""
        ids = [r.entry for r in rows if r.entry != entry_id]
        return ids[:N_RIVALS + (1 if entry_id is None else 0)]

    def _job(self, league_id: int) -> Future | None:
        """The league's prefetch, if it's running or finished recently (an old one is ignored, so
        expired picks are fetched in the background again rather than inside a request)."""
        with self._lock:
            entry = self._jobs.get(league_id)
        if entry is None:
            return None
        job, started = entry
        if job.done() and time.monotonic() - started > PREFETCH_FRESH:
            return None
        return job

    def _submit(self, league_id: int, fn: Callable[[], object]) -> None:
        """Run a background fetch for this league unless one is already running."""
        with self._lock:
            entry = self._jobs.get(league_id)
            if entry is not None and not entry[0].done():
                return
            job = self._prefetcher.submit(fn)
            self._jobs[league_id] = (job, time.monotonic())

        def report(f: Future) -> None:
            if f.exception() is not None:
                log.warning("Rival prefetch for league %s failed: %s", league_id, f.exception())

        job.add_done_callback(report)

    def _prefetch(self, league_id: int, entry_id: int | None) -> None:
        bootstrap = Bootstrap.model_validate(self.client.bootstrap())
        started = latest_started_gameweek(bootstrap.events, self._now())
        if started is None:
            return
        _, rows = self._standings(league_id)
        self.client.many_entry_picks(self._rival_ids(rows, entry_id), started.id)

    def rivals_progress(self, entry_id: int, league_id: int | None) -> s.RivalsProgress:
        """How many rivals' squads are loaded; starts loading them if needed."""
        entry = Entry.model_validate(self.client.entry(entry_id))
        league_id = self._pick_league(league_id, _private_leagues(entry))
        if not league_id:
            return s.RivalsProgress(league_id=0, loaded=0, total=0, ready=True)
        ctx = self.context()
        state = load_state(self.client, entry_id, ctx.data.bootstrap, ctx.now)
        return self._league(league_id, entry, state.picks_gw, wait=False).progress

    def _league(self, league_id: int, entry: Entry, gw: int, wait: bool = True) -> LeagueBundle:
        """Rivals are the top N on page 1 of the standings (50 per page), so even huge leagues
        cost one request. The user's own rank and total come from their entry.

        With wait=False and some rivals not cached yet, their picks load in the background and
        the bundle has none (progress.ready is False). A finished background fetch counts as
        ready even if a rival has no picks for this GW (joined late)."""
        page, rows = self._standings(league_id)
        rivals = self._rival_ids(rows, entry.id)
        loaded = sum(self.client.has_picks(r, gw) for r in rivals)
        job = self._job(league_id)
        job_finished = job is not None and job.done()
        if not wait and loaded < len(rivals) and not job_finished:
            self._submit(league_id, lambda: self.client.many_entry_picks(rivals, gw))
            picks: dict[int, EntryPicks] = {}
            progress = s.RivalsProgress(league_id=league_id, loaded=loaded, total=len(rivals), ready=False)
        else:
            if job is not None and not job.done():  # let it finish rather than fetch twice
                try:
                    job.result(timeout=120)
                except Exception:  # the fetch below retries and reports properly
                    pass
            raw = self.client.many_entry_picks(rivals, gw)  # throttled bulk fetch, cached
            picks = {r: EntryPicks.model_validate(v) for r, v in raw.items() if v is not None}
            progress = s.RivalsProgress(league_id=league_id, loaded=len(rivals), total=len(rivals), ready=True)
        mine = next((l for l in entry.leagues.classic if l.id == league_id), None)
        my_row = next((r for r in rows if r.entry == entry.id), None)
        rank = my_row.rank if my_row else (mine.entry_rank if mine else None)
        total = my_row.total if my_row else entry.summary_overall_points
        leader = rows[0]
        standing = s.Standing(
            league=s.LeagueInfo(id=league_id, name=page.league.name, size=mine.rank_count if mine else None),
            rank=rank, total=total,
            leader_name=leader.player_name, leader_entry_name=leader.entry_name,
            gap_to_first=(leader.total - total) if total is not None else None,
            n_rivals=len(picks) if progress.ready else len(rivals),
        )
        return LeagueBundle(standing, league_ownership(picks.values()), picks, rows, progress)

    def _lineup(self, squad, gw: int, ctx: SeasonContext) -> Lineup:
        position = {p: ctx.elements[p].element_type for p in squad}
        return best_lineup(squad, position, {p: ctx.xpts.get(p, {}).get(gw, 0.0) for p in squad})

    def _rivals_avg(self, bundle: LeagueBundle, gw: int, ctx: SeasonContext) -> float | None:
        if not bundle.rival_picks:
            return None
        totals = [self._lineup([p.element for p in pk.picks], gw, ctx).xpts for pk in bundle.rival_picks.values()]
        return round(sum(totals) / len(totals), 2)

    @staticmethod
    def _lineup_gw(gw: int, lineup: Lineup, rivals_avg: float | None) -> s.LineupGw:
        return s.LineupGw(
            gw=gw, starting=list(lineup.starting), bench=list(lineup.bench), captain=lineup.captain, vice=lineup.vice,
            xpts=round(lineup.xpts, 2), rivals_avg=rivals_avg,
            edge=round(lineup.xpts - rivals_avg, 2) if rivals_avg is not None else None,
        )

    def _threats(self, squad: set[int], gw: int, ctx: SeasonContext, bundle: LeagueBundle) -> list[s.Threat]:
        own = bundle.ownership
        candidates = [p for p in own.start if p not in squad]
        ranked = sorted(candidates, key=lambda p: -own.start_share(p) * ctx.xpts.get(p, {}).get(gw, 0.0))
        return [
            s.Threat(player=p, rivals_starting=round(own.start_share(p) * own.n_rivals), xpts=ctx.xpts.get(p, {}).get(gw, 0.0))
            for p in ranked[:5] if ctx.xpts.get(p, {}).get(gw, 0.0) > 0
        ]

    def _head_to_head(self, first, gw: int, ctx: SeasonContext, bundle: LeagueBundle, you_xpts: float) -> s.HeadToHead | None:
        me = bundle.standing
        target = next((r for r in bundle.rows if r.entry in bundle.rival_picks and (me.rank is None or r.rank < me.rank)), None)
        target = target or next((r for r in bundle.rows if r.entry in bundle.rival_picks), None)
        if target is None:
            return None
        their_squad = [p.element for p in bundle.rival_picks[target.entry].picks]
        theirs = self._lineup(their_squad, gw, ctx)
        mine = set(first.squad)
        x = lambda p: ctx.xpts.get(p, {}).get(gw, 0.0)
        return s.HeadToHead(
            opponent_name=target.player_name, opponent_entry_name=target.entry_name, opponent_rank=target.rank,
            points_gap=(target.total - me.total) if me.total is not None else 0,
            you_xpts=round(you_xpts, 2), them_xpts=round(theirs.xpts, 2),
            shared_players=len(mine & set(their_squad)),
            your_differentials=sorted((p for p in first.starting if p not in their_squad), key=lambda p: -x(p))[:3],
            their_differentials=sorted((p for p in theirs.starting if p not in mine), key=lambda p: -x(p))[:3],
            their_captain=theirs.captain,
        )

    def _captain_note(self, plan: s.Plan, ctx: SeasonContext, ownership: LeagueOwnership) -> str:
        g0 = plan.after.gw
        cap = plan.after.captain
        name = ctx.elements[cap].web_name
        x = ctx.xpts.get(cap, {}).get(g0, 0.0)
        top = max(plan.after.starting, key=lambda p: ctx.xpts.get(p, {}).get(g0, 0.0))
        note = f"{name}: {x:.1f} xPts in GW{g0}"
        note += ", the highest in your XI." if top == cap else f" ({ctx.elements[top].web_name} projects {ctx.xpts[top][g0]:.1f})."
        if ownership.n_rivals:
            k = round(ownership.captain_share(cap) * ownership.n_rivals)
            note += f" {k} of {ownership.n_rivals} rivals captained him last week."
        return note

    def _players(self, ids, ctx: SeasonContext, ownership: LeagueOwnership, state: SquadState, gws=None) -> dict[int, s.Player]:
        """gws: the weeks shown per player (default: the team view's 5)."""
        gws = ctx.gws if gws is None else gws
        sell = {p.element: p.sell_price for p in state.players}
        top = owned_shares(self._template_file(state.picks_gw))
        out = {}
        for pid in ids:
            e = ctx.elements[pid]
            out[pid] = s.Player(
                id=pid, name=e.web_name, position=POSITION_CODES[e.element_type], club=ctx.teams[e.team].short_name,
                price=e.now_cost, price_change=e.cost_change_event, sell_price=sell.get(pid), status=e.status, news=e.news,
                doubtful=e.status in DOUBT_STATUSES or (e.chance_of_playing_next_round not in (None, 100)),
                rivals_owned=ownership.owned.get(pid, 0),
                rivals_captained=round(ownership.captain_share(pid) * ownership.n_rivals),
                top_owned=top.get(pid, 0.0) if top else None,
                gws=[
                    s.PlayerGw(gw=g, fixture=ctx.fixture_labels.get((e.team, g), "—"), xpts=ctx.xpts.get(pid, {}).get(g, 0.0),
                               difficulty=ctx.fixture_difficulty.get((e.team, g), []))
                    for g in gws
                ],
            )
        return out

    @staticmethod
    def _clubs(ctx: SeasonContext) -> dict[str, s.Club]:
        clubs = {t.short_name: s.Club(id=t.id, short_name=t.short_name, name=t.name, kit=kit_for(t.short_name)) for t in ctx.teams.values()}
        clubs["GKP"] = s.Club(id=0, short_name="GKP", name="Goalkeeper", kit=GOALKEEPER)
        return clubs

    @staticmethod
    def _facts(state: SquadState, bundle: LeagueBundle | None) -> list[str]:
        facts = [f"Your squad is as of the GW{state.picks_gw} deadline. Transfers you've made since then aren't visible."]
        if bundle:
            facts.append(f"Rivals' squads are from GW{state.picks_gw}, so last week's.")
        return facts
