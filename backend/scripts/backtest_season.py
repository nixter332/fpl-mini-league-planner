"""Follow the planner through a whole past season (2025-26) and compare with real managers.

The planner picks its own GW1 squad (a Wildcard-style solve on £100m) and then plays every week
as the app's Plan 1 would: data from before each deadline only, that week's real prices, real
points with FPL auto-subs. It is run from many slightly different GW1 squads (seed 0 is the
planner's own pick; the others nudge its GW1 projections at random), so a result comes with a
spread instead of one lucky or unlucky season.

Real managers: past seasons' weekly picks aren't public, but every manager's season total is
(entry/{id}/history -> past). The sample in data/cache/manager-sample/ holds them, including
every member of Nikhil's leagues who played in 2025-26.

Chips, as the app does by default: the planner doesn't choose Bench Boost or Triple Captain
(the "planner plays BB/TC" config lets it) and never a Wildcard. It plays a Free Hit by the usual
human rule: when FH_BLANK or more of the best XI have no fixture that week. Unused chips are
credited at the end (CREDIT), because real managers played theirs; totals are shown both ways.

Usage (from backend/):
    python -m scripts.history_season --download              # once
    python -m scripts.backtest_season --seeds 30 --workers 11
    python -m scripts.backtest_season --report
"""

import argparse
import json
import math
import os
import random
import re
import statistics as st
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import replace
from pathlib import Path
from typing import Any

from app.fpl.models import Bootstrap
from app.model.project import project
from app.optimizer.chips import BENCH_BOOST, FREE_HIT, TRIPLE_CAPTAIN, WILDCARD, ChipWindow, chips_left
from app.optimizer.inputs import build_pool
from app.optimizer.lineup import best_lineup
from app.optimizer.ownership import NO_RIVALS
from app.optimizer.simulate import advance, score_week
from app.optimizer.solver import Settings
from app.optimizer.state import OwnedPlayer, SquadState, sell_price
from scripts.backtest_plans import plan_one
from scripts.history_season import N_GWS, SEASON, PastSeason, load, with_prices
from scripts.tune import FREE_HIT_CREDIT, WILDCARD_CREDIT, adjust_pool, load_sample

OUT = Path("data/cache/backtest-season")
HORIZON, MAX_HORIZON = 4, 6
SEASON_NAME = "2025/26"
LEAGUES_BAND = "Nikhil's leagues"
NOISE = 0.25  # spread of the random nudge to GW1 projections for seeds > 0 (log scale)
# Unused Bench Boost / Triple Captain (rare: the planner plays them) are credited at the averages
# of the 2026-27 sample's real chip weeks (docs/backtest-plans.md, run 1).
CREDIT = {WILDCARD: WILDCARD_CREDIT, FREE_HIT: FREE_HIT_CREDIT, BENCH_BOOST: 17.6, TRIPLE_CAPTAIN: 10.3}

FH_BLANK = 4

BASE: dict[str, Any] = {"strategy": "protect", "max_hits": 0, "auto_chips": frozenset()}
CONFIGS: dict[str, dict[str, Any]] = {
    "base": {},
    "planner plays BB/TC": {"auto_chips": frozenset({BENCH_BOOST, TRIPLE_CAPTAIN})},
    "transfer margin 1": {"transfer_margin": 1.0},
    "transfer margin 2": {"transfer_margin": 2.0},
    "few-minutes shrink": {"shrink": (0.5, 3.0)},
    "crowd +1": {"crowd": 1.0},
    "crowd +2": {"crowd": 2.0},
    "crowd +3": {"crowd": 3.0},
    "crowd +4": {"crowd": 4.0},
    "crowd +4, plain floor": {"crowd": 4.0, "floor_with_crowd": False},
    "crowd +6": {"crowd": 6.0},
    "crowd +8": {"crowd": 8.0},
    "crowd +2, transfer margin 1": {"crowd": 2.0, "transfer_margin": 1.0},
    "horizon 3": {"horizon": 3},
    "horizon 6": {"horizon": 6},
    "decay 0.75": {"decay": 0.75},
    "decay 1.0": {"decay": 1.0},
    "1 hit, margin 2": {"max_hits": 1, "hit_margin": 2.0},
    # Not a setting: an upper bound on what injury news could be worth. It is told which players
    # won't play this week (0 minutes; includes players simply dropped), which nobody knows.
    "upper bound: knows who won't play": {"oracle": True},
}
PLAN_KEYS = ("horizon", "shrink", "crowd", "oracle")

_W: dict[str, Any] = {}


def _init(past: PastSeason, projections, crowd, minutes_before) -> None:
    _W.update(past=past, projections=projections, crowd=crowd, minutes_before=minutes_before,
              position={e.id: e.element_type for e in past.data.bootstrap.elements})


def starting_squad(bootstrap: Bootstrap, exists: frozenset[int]) -> SquadState:
    """A legal placeholder squad (the cheapest players, at most 3 a club) with the rest of £100m
    in the bank. The GW1 Wildcard-style solve replaces all of it."""
    need = {1: 2, 2: 5, 3: 5, 4: 3}
    clubs: dict[int, int] = {}
    chosen = []
    for e in sorted((e for e in bootstrap.elements if e.id in exists), key=lambda e: (e.now_cost, e.id)):
        if need[e.element_type] and clubs.get(e.team, 0) < 3:
            chosen.append(e)
            need[e.element_type] -= 1
            clubs[e.team] = clubs.get(e.team, 0) + 1
    players = tuple(OwnedPlayer(e.id, e.now_cost, e.now_cost) for e in chosen)
    bank = bootstrap.game_config.rules.squad_total_spend - sum(e.now_cost for e in chosen)
    return SquadState(0, 0, players, bank, 1, ())


def simulate(name: str, cfg: dict, seed: int) -> dict:
    W = _W
    past: PastSeason = W["past"]
    data = past.data
    horizon = cfg.get("horizon", HORIZON)
    settings_kw = {k: v for k, v in cfg.items() if k not in PLAN_KEYS}
    rng = random.Random(seed)
    season_chips = chips_left(data.bootstrap.chips, [], 1)
    state = starting_squad(with_prices(data.bootstrap, past.prices[1]), past.exists[1])
    weeks, played, hits, transfers = {}, {}, 0, 0
    gw1_squad: tuple[int, ...] = ()
    for gw in range(1, N_GWS + 1):
        prices = past.prices[gw]
        bootstrap = with_prices(data.bootstrap, prices)
        # Sell prices follow real rises: you keep half of any rise and lose all of any fall.
        state = replace(state, players=tuple(
            OwnedPlayer(p.element, p.purchase_price, sell_price(p.purchase_price, prices.get(p.element, p.sell_price)))
            for p in state.players))
        targets = tuple(g for g in range(gw, gw + horizon) if g <= N_GWS)
        pool = build_pool(bootstrap, W["projections"][gw], state, targets, available=past.exists[gw])
        # GW1 builds a squad from nothing: the placeholder squad mustn't count as "owned" (unshrunk).
        owned = set(state.element_ids) if gw > 1 else {p.element for p in pool}
        pool = adjust_pool(pool, owned, cfg, gw, W["minutes_before"][gw], W["crowd"][gw])
        if cfg.get("oracle"):
            plays = past.minutes.get(gw, {})
            pool = [p if plays.get(p.element, 0) > 0 else replace(p, xpts={**p.xpts, gw: 0.0}) for p in pool]
        if gw == 1:
            if seed:
                nudge = {p.element: math.exp(rng.gauss(0, NOISE)) for p in pool}
                pool = [replace(p, xpts={g: x * nudge[p.element] for g, x in p.xpts.items()}) for p in pool]
            state = replace(state, chips=(ChipWindow(WILDCARD, 1, 1),))
            settings = Settings(targets, time_limit=6.0, chips=state.chips, forced_chips=((1, WILDCARD),),
                                **{**settings_kw, "auto_chips": frozenset()})
        else:
            forced = ()
            fh = next((c for c in state.chips if c.name == FREE_HIT and c.covers(gw)), None)
            if fh and blank_starters(state, W["projections"][gw], gw, W["position"]) >= FH_BLANK:
                forced = ((gw, FREE_HIT),)
            settings = Settings(targets, time_limit=2.0, chips=state.chips, forced_chips=forced, **settings_kw)
        sol = plan_one(pool, state, settings, NO_RIVALS).first
        week = score_week(sol.starting, sol.bench, sol.captain, sol.vice, W["position"], past.minutes.get(gw, {}),
                          past.points.get(gw, {}), chip=sol.chip)
        weeks[gw] = week.points - 4 * sol.hits
        hits += sol.hits
        if gw > 1:
            transfers += len(sol.transfers_in)
        if sol.chip and gw > 1:
            played[gw] = sol.chip
        state = advance(state, sol, {p.element: p for p in pool})
        if gw == 1:
            state = replace(state, chips=season_chips, free_transfers=1)
            gw1_squad = sol.squad

    # "Keep the GW1 squad all season": the same squad, best lineup each week, no transfers.
    hold = {}
    for gw in range(1, N_GWS + 1):
        proj = W["projections"][gw]
        xp = {int(e): float(v) for (e, g), v in proj["xpts"].items() if g == gw}
        lu = best_lineup(set(gw1_squad), W["position"], xp)
        hold[gw] = score_week(lu.starting, lu.bench, lu.captain, lu.vice, W["position"], past.minutes.get(gw, {}),
                              past.points.get(gw, {})).points
    unused = [c.name for c in state.chips]
    return {"config": name, "seed": seed, "weeks": weeks, "hold": hold, "hits": hits, "transfers": transfers,
            "chips": played, "unused": unused, "gw1_squad": list(gw1_squad)}


def blank_starters(state: SquadState, projection, gw: int, position: dict[int, int]) -> int:
    """How many of the squad's best XI have no fixture this gameweek."""
    xp = {e: float(projection.loc[(e, gw), "xpts"]) if (e, gw) in projection.index else 0.0 for e in state.element_ids}
    fixtures = {e: int(projection.loc[(e, gw), "n_fixtures"]) if (e, gw) in projection.index else 0 for e in state.element_ids}
    lineup = best_lineup(state.element_ids, position, xp)
    return sum(1 for e in lineup.starting if fixtures[e] == 0)


def equivalent_rank(total: float, pairs: list[tuple[int, int]], k: int = 20) -> int:
    """The 2025/26 overall rank a total would have had: the median rank of the k sampled managers
    with the nearest totals."""
    near = sorted(pairs, key=lambda p: abs(p[0] - total))[:k]
    ranks = sorted(r for _, r in near)
    return ranks[len(ranks) // 2]


def _task(name: str, cfg: dict, seed: int):
    try:
        return name, simulate(name, cfg, seed), None
    except Exception as e:
        return name, None, f"seed {seed}: {type(e).__name__}: {e}"


def prepare(past: PastSeason):
    projections, crowd, minutes_before = {}, {}, {}
    running: dict[int, int] = {}
    for gw in range(1, N_GWS + 1):
        targets = tuple(g for g in range(gw, gw + MAX_HORIZON) if g <= N_GWS)
        projections[gw] = project(past.data, train_through=gw - 1, target_gws=targets, use_availability=False)
        minutes_before[gw] = dict(running)
        for e, m in past.minutes.get(gw, {}).items():
            running[e] = running.get(e, 0) + m
    for gw in range(1, N_GWS + 1):
        crowd[gw] = past_ownership(gw - 1) if gw > 1 else {}
    return projections, crowd, minutes_before


def past_ownership(gw: int) -> dict[int, float]:
    """Each player's share of all FPL squads in that gameweek (from the dataset's `selected`)."""
    import pandas as pd

    from scripts.history_season import folder

    rows = pd.read_csv(folder() / "gws" / f"gw{gw}.csv").groupby("element")["selected"].first()
    squads = rows.sum() / 15
    return {int(e): float(v) / squads for e, v in rows.items()} if squads else {}


def result_path_for(name: str) -> Path:
    return OUT / (re.sub(r"[^\w .,()-]+", "-", name) + ".jsonl")


def run(names: list[str], seeds: int, workers: int) -> None:
    started = time.perf_counter()
    past = load()
    projections, crowd, minutes_before = prepare(past)
    print(f"{SEASON} loaded and projected in {(time.perf_counter() - started) / 60:.1f} min", flush=True)
    OUT.mkdir(parents=True, exist_ok=True)
    tasks = []
    for name in names:
        p = result_path_for(name)
        done = {json.loads(l)["seed"] for l in p.read_text(encoding="utf-8").splitlines() if l.strip()} if p.exists() else set()
        tasks += [(name, {**BASE, **CONFIGS[name]}, s) for s in range(seeds) if s not in done]
    print(f"{len(tasks)} seasons to simulate", flush=True)
    with ProcessPoolExecutor(max_workers=workers, initializer=_init, initargs=(past, projections, crowd, minutes_before)) as pool:
        futures = [pool.submit(_task, *t) for t in tasks]
        for i, fut in enumerate(as_completed(futures), 1):
            name, result, error = fut.result()
            if error:
                print(f"  [{name}] failed {error}", flush=True)
            else:
                with open(result_path_for(name), "a", encoding="utf-8") as f:
                    f.write(json.dumps(result) + "\n")
            if i % 10 == 0 or i == len(futures):
                print(f"  {i}/{len(futures)} ({(time.perf_counter() - started) / 60:.0f} min)", flush=True)


def real_totals() -> list[dict]:
    """Season totals of the sampled managers who played 2025/26."""
    out = []
    for m in load_sample():
        row = next((p for p in m["history"].get("past", []) if p["season_name"] == SEASON_NAME), None)
        if row:
            out.append({"entry": m["entry"], "band": m["band"], "total": row["total_points"], "rank": row["rank"]})
    return out


def report() -> str:
    real = real_totals()
    bands: dict[str, list[int]] = {}
    for r in real:
        bands.setdefault(r["band"], []).append(r["total"])
    all_real = sorted(r["total"] for r in real)
    pairs = [(r["total"], r["rank"]) for r in real]

    def beats(total: float, pool: list[int]) -> str:
        return f"{sum(t < total for t in pool) / len(pool):.0%}" if pool else "—"

    lines = [
        f"{SEASON}: the planner from GW1, every week, real prices and points. Real managers: {len(real)} from the sample "
        f"(season totals; their median {st.median(all_real):.0f}).",
        "Credited: unused chips at " + ", ".join(f"{k} {v:g}" for k, v in CREDIT.items()) + ".",
        "",
        "| Config | Seasons | Total (mean) | Range (10th-90th) | With chip credit | ≈ 2025/26 overall rank | Beats Nikhil's leagues | Beats the whole sample | Keep GW1 squad | vs base, same start | Transfers | Hits | Free Hits |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    base = {}
    if result_path_for("base").exists():
        base = {json.loads(l)["seed"]: json.loads(l) for l in result_path_for("base").read_text(encoding="utf-8").splitlines() if l.strip()}
    for name in CONFIGS:
        p = result_path_for(name)
        if not p.exists():
            continue
        rows = [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]
        if not rows:
            continue
        total = lambda r: sum(r["weeks"].values())
        credited = lambda r: total(r) + sum(CREDIT.get(c, 0) for c in r["unused"])
        t = sorted(total(r) for r in rows)
        c = st.mean(credited(r) for r in rows)
        q = lambda xs, f: xs[min(len(xs) - 1, int(f * len(xs)))]
        paired = [credited(r) - credited(base[r["seed"]]) for r in rows if r["seed"] in base]
        vs_base = f"{st.mean(paired):+.1f} ± {2 * st.stdev(paired) / math.sqrt(len(paired)):.1f}" if name != "base" and len(paired) > 1 else ""
        fh = st.mean(sum(1 for ch in r["chips"].values() if ch == FREE_HIT) for r in rows)
        lines.append(
            f"| {name} | {len(rows)} | {st.mean(t):.0f} | {q(t, 0.1):.0f}-{q(t, 0.9):.0f} | {c:.0f} | {equivalent_rank(c, pairs):,} | "
            f"{beats(c, bands.get(LEAGUES_BAND, []))} | {beats(c, all_real)} | "
            f"{st.mean(sum(r['hold'].values()) for r in rows):.0f} | {vs_base} | {st.mean(r['transfers'] for r in rows):.0f} | "
            f"{st.mean(r['hits'] for r in rows):.1f} | {fh:.1f} |"
        )
    lines += ["", "Real managers' 2025/26 totals, grouped by this season's rank (median): " + ", ".join(
        f"{b} {st.median(v):.0f} (n={len(v)})" for b, v in sorted(bands.items())),
        f"Their 2025/26 overall ranks: median {st.median(r['rank'] for r in real):,.0f}."]
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seeds", type=int, default=30)
    ap.add_argument("--configs", nargs="+", default=None, help=f"subset of: {', '.join(CONFIGS)}")
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 2))
    ap.add_argument("--report", action="store_true")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    if not args.report:
        run(args.configs or list(CONFIGS), args.seeds, args.workers)
        print()
    print(report())


if __name__ == "__main__":
    main()
