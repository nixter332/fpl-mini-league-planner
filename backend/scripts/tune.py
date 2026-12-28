"""Tune the planner's settings on the collected manager sample (parallel, resumable).

Each config is a variation of BASE. Every manager in data/cache/manager-sample/ is simulated
from their real squad after GW(from-1): each week the planner plans with data from before that
deadline, plays its first-week moves (and chips, by the config's chip mode), and is scored with
real points and FPL auto-subs. Results go to data/cache/tune/{config}.jsonl, one manager per line,
so a rerun only does what's missing.

Fair chip scoring: a first-half chip still unused at the end is credited at an estimated value,
for the planner and the real manager alike (see chip_credit), so holding chips isn't a loss.

Usage (from backend/):
    python -m scripts.tune --from 4 --to 9 --workers 14            # all configs
    python -m scripts.tune --configs base "WC bar 15" --workers 14
    python -m scripts.tune --report                                # tables from saved runs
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

from app.fpl.client import FPLClient
from app.fpl.models import EntryHistory, EntryPicks, LeagueStandings, Transfer
from app.model.project import project
from app.model.saved_news import load_saved_news, with_saved_news
from app.optimizer.chips import BENCH_BOOST, FREE_HIT, TRIPLE_CAPTAIN, WILDCARD, chips_left, window_for
from app.optimizer.inputs import build_pool, with_crowd
from app.optimizer.lineup import best_lineup
from app.optimizer.ownership import NO_RIVALS, league_ownership
from app.optimizer.plans import score
from app.optimizer.simulate import advance, score_week
from app.optimizer.solver import Settings, solve
from scripts.backtest import load_live
from scripts.backtest_plans import plan_one, start_state
from scripts.collect_managers import LEAGUES

SAMPLE = Path("data/cache/manager-sample")
OUT = Path("data/cache/tune")
HORIZON = 4  # the app's horizon; a config can set "horizon"
MAX_HORIZON = 6  # projections are made this far ahead so every config can use them
CROWD_BANDS = ("rank ~1k", "India top 200")  # "the crowd": the sample's best managers
FIRST_HALF_END = 19

# Run 4 (Dec 2026): the app as it is now, with chips matched to the real manager (same chip, same
# week, so the comparison is about transfers and captains) and the injury news saved before each
# deadline from GW11 (data/news/). Earlier runs' configs and bases are in git history and
# docs/backtest-plans.md; their results are in data/cache/tune-v1/ .. tune-v3/.
BASE: dict[str, Any] = {"strategy": "protect", "max_hits": 0, "chips": "matched", "wc_bar": None, "fh_bar": None, "news": True}
CONFIGS: dict[str, dict[str, Any]] = {
    "base": {},
    "no injury news": {"news": False},
    # Every transfer must clear this many points (decision only), as the hit margin does for hits.
    "transfer margin 1": {"transfer_margin": 1.0},
    "transfer margin 2": {"transfer_margin": 2.0},
    # Shrink the projections of players you don't own, more for those with few minutes so far:
    # xPts x (1 - d * k / (k + full games played)). Targets the overrating of bought players.
    "few-minutes shrink": {"shrink": (0.5, 3.0)},
    # Add c x (share of the sample's top managers who owned him at the last deadline) per week.
    "crowd +1": {"crowd": 1.0},
    "crowd +2": {"crowd": 2.0},
    "crowd +3": {"crowd": 3.0},
    "crowd +4": {"crowd": 4.0},
    "crowd +6": {"crowd": 6.0},
    # Both through the app's code (PoolPlayer.crowd), recording the gain the app would show.
    "crowd +4 (app)": {"crowd": 4.0, "floor_with_crowd": True},  # the floor counts the bonus
    "crowd +4, plain floor": {"crowd": 4.0},  # shipped: no plan shows fewer xPts than no transfers
    # The other strategies (rivals' ownership weight 0.15 / 0.33), without and with the crowd bonus.
    # Managers outside Nikhil's leagues get stand-in leagues (PSEUDO_LEAGUE same-band managers),
    # else they'd have no rivals and these would be Protect. Protect ignores rivals, so base and
    # "crowd +4, plain floor" are the Protect comparisons.
    "balanced": {"strategy": "balanced", "pseudo_leagues": True},
    "balanced, crowd +4": {"strategy": "balanced", "crowd": 4.0, "pseudo_leagues": True},
    "risky": {"strategy": "risky", "pseudo_leagues": True},
    "risky, crowd +4": {"strategy": "risky", "crowd": 4.0, "pseudo_leagues": True},
    "crowd +2, transfer margin 1": {"crowd": 2.0, "transfer_margin": 1.0},
    "horizon 3": {"horizon": 3},
    "horizon 6": {"horizon": 6},
    "decay 0.75": {"decay": 0.75},  # later weeks count less (the app uses 0.9)
    "decay 1.0": {"decay": 1.0},
}
PLAN_KEYS = ("chips", "wc_bar", "fh_bar", "news", "horizon", "shrink", "crowd", "buy_discount", "buy_discount_fade", "pseudo_leagues")
PSEUDO_LEAGUE = 11  # managers per stand-in league (the size of Nikhil's main league)
# Estimated value of a first-half chip still unused at the end (it can still be played by GW19).
# Bench Boost and Triple Captain are measured from the sample's real chip weeks; Wildcard and
# Free Hit are assumptions (their value can't be read off one week's points: measuring a Free
# Hit as "that week minus the manager's average" came out negative on the sample).
WILDCARD_CREDIT = 10.0
FREE_HIT_CREDIT = 6.0

_W: dict[str, Any] = {}  # per-worker globals


def result_path(name: str) -> Path:
    """Where a config's results go. Names like "BB/TC keep low (4/3)" must not become folders."""
    return OUT / (re.sub(r"[^\w .,()-]+", "-", name) + ".jsonl")


def _init(data, projections, exists, start: int, end: int, league_picks, minutes=None, crowd=None, pseudo_of=None) -> None:
    _W.update(
        data=data, projections=projections, exists=exists, start=start, end=end, league_picks=league_picks,
        minutes=minutes or {}, crowd=crowd or {}, pseudo_of=pseudo_of or {},
        elements={e.id: e for e in data.bootstrap.elements},
        position={e.id: e.element_type for e in data.bootstrap.elements},
        live={gw: {el.id: el.stats for el in data.live[gw].elements} for gw in range(start, end + 1)},
    )


def _choose(pool, state, settings: Settings, ownership, cfg: dict, real_chip: str | None, gw: int):
    players = {p.element: p for p in pool}
    mode = cfg["chips"]
    if mode is None:
        return plan_one(pool, state, settings.without_chips(), ownership)
    settings = replace(settings, chips=state.chips)
    if mode == "matched":
        forced = ((gw, real_chip),) if real_chip and window_for(state.chips, real_chip, gw) else ()
        return plan_one(pool, state, replace(settings, auto_chips=frozenset(), forced_chips=forced), ownership)
    best = plan_one(pool, state, settings, ownership)
    best_x = score(best, players, ownership, settings)[0]
    for chip, bar in ((WILDCARD, cfg["wc_bar"]), (FREE_HIT, cfg["fh_bar"])):
        if bar is None or window_for(state.chips, chip, gw) is None:
            continue
        alt = plan_one(pool, state, replace(settings, forced_chips=((gw, chip),)), ownership)
        alt_x = score(alt, players, ownership, settings)[0]
        if alt_x - best_x >= bar:
            best, best_x = alt, alt_x - bar
    return best


def simulate(manager: dict, name: str, cfg: dict) -> dict:
    W = _W
    start, end = W["start"], W["end"]
    gws = list(range(start, end + 1))
    picks = {int(g): EntryPicks.model_validate(v) for g, v in manager["picks"].items()}
    history = EntryHistory.model_validate(manager["history"])
    transfers = [Transfer.model_validate(t) for t in manager["transfers"]]
    first = start_state(manager["entry"], start - 1, picks, history, transfers, W["elements"], W["data"].bootstrap)
    real_chips = {c.event: c.name for c in history.chips}
    rivals = {}
    league = manager["league"] or (W["pseudo_of"].get(manager["entry"]) if cfg.get("pseudo_leagues") else None)
    if league:
        rivals = {e: p for e, p in W["league_picks"][league].items() if e != manager["entry"]}

    settings_kw = {k: v for k, v in cfg.items() if k not in PLAN_KEYS}
    base_discount, fade = cfg.get("buy_discount", 0.0), cfg.get("buy_discount_fade")
    horizon, news = cfg.get("horizon", HORIZON), cfg.get("news", False)
    state, pts, played, hits, shown = first, {}, {}, 0, {}
    for gw in gws:
        targets = tuple(g for g in range(gw, gw + horizon) if g <= len(W["data"].bootstrap.events))
        ownership = (
            league_ownership(EntryPicks.model_validate(p[str(gw - 1)]) for p in rivals.values() if str(gw - 1) in p)
            if rivals else NO_RIVALS
        )
        pool = build_pool(W["data"].bootstrap, W["projections"][gw, news], state, targets, available=W["exists"][gw])
        pool = adjust_pool(pool, set(state.element_ids), cfg, gw, W["minutes"].get(gw, {}), W["crowd"].get(gw, {}))
        pool = club_movers_apart(pool, set(state.element_ids))
        discount = base_discount * (max(0.0, (fade - gw) / (fade - 4)) if fade else 1.0)
        if discount:
            owned = set(state.element_ids)
            pool = [p if p.element in owned else replace(p, xpts={g: x * (1 - discount) for g, x in p.xpts.items()}) for p in pool]
        settings = Settings(targets, time_limit=2.0, **settings_kw)
        full = _choose(pool, state, settings, ownership, cfg, real_chips.get(gw), gw)
        sol = full.first
        if cfg.get("crowd"):  # the gain the app would show: xPts alone, vs no transfers
            players = {p.element: p for p in pool}
            keep = solve(pool, state, replace(settings, strategy="protect").without_chips(), ownership, no_transfers=True)
            shown[gw] = round(score(full, players, ownership, settings)[0] - score(keep, players, ownership, settings)[0], 2)
        stats = W["live"][gw]
        week = score_week(sol.starting, sol.bench, sol.captain, sol.vice, W["position"],
                          {e: s.minutes for e, s in stats.items()}, {e: s.total_points for e, s in stats.items()}, chip=sol.chip)
        pts[gw] = week.points - 4 * sol.hits
        hits += sol.hits
        if sol.chip:
            played[gw] = sol.chip
        state = advance(state, sol, {p.element: p for p in pool})

    real_left = chips_left(W["data"].bootstrap.chips, [c for c in history.chips if c.event <= end], end + 1)
    hold = {}
    for gw in gws:
        lu = best_lineup(first.element_ids, W["position"], {int(e): float(v) for (e, g), v in W["projections"][gw, news]["xpts"].items() if g == gw})
        stats = W["live"][gw]
        hold[gw] = score_week(lu.starting, lu.bench, lu.captain, lu.vice, W["position"],
                              {e: s.minutes for e, s in stats.items()}, {e: s.total_points for e, s in stats.items()}).points
    real = {r.event: r.points - r.event_transfers_cost for r in history.current if start <= r.event <= end}
    return {
        "entry": manager["entry"], "band": manager["band"], "group": manager["group"],
        "sim": pts, "real": real, "hold": hold, "hits": hits, "chips": played, "shown_gain": shown,
        "sim_unused": sorted(c.name for c in state.chips if c.stop <= FIRST_HALF_END),
        "real_unused": sorted(c.name for c in real_left if c.stop <= FIRST_HALF_END),
    }


def adjust_pool(pool, owned: set[int], cfg: dict, gw: int, minutes: dict[int, int], crowd: dict[int, float]):
    """The config's changes to the projections the planner sees (scoring still uses real points).

    shrink (d, k): players you don't own are scaled by 1 - d * k / (k + full games so far), so a
    new or rarely used player is shrunk most. crowd c: the app's crowd bonus (inputs.with_crowd)
    at weight c, from the share of the sample's top managers who owned him at the last deadline."""
    shrink, crowd_w = cfg.get("shrink"), cfg.get("crowd", 0.0)
    if shrink:
        d, k = shrink
        factor = lambda p: 1.0 if p.element in owned else 1 - d * k / (k + minutes.get(p.element, 0) / 90)
        pool = [replace(p, xpts={g: x * factor(p) for g, x in p.xpts.items()}) for p in pool]
    return with_crowd(pool, crowd, crowd_w) if crowd_w else pool


def club_movers_apart(pool, owned: set[int]):
    """Today's clubs can put 4 of a real squad at one club when a player has since moved between
    PL clubs (he was elsewhere when bought), which made even "keep the squad" infeasible for 4 of
    the 412 managers. Owned players past 3 at a club keep a club of their own."""
    seen: dict[int, int] = {}
    out = []
    for p in sorted(pool, key=lambda p: p.element):
        if p.element in owned:
            seen[p.team] = seen.get(p.team, 0) + 1
            if seen[p.team] > 3:
                p = replace(p, team=1000 + p.element)
        out.append(p)
    return out


def projections_for(data, gw: int, news: bool):
    """Projections made before GW{gw}'s deadline: with the injury news saved then (if asked for
    and saved; from GW11), else with everyone available, as in earlier runs."""
    targets = tuple(g for g in range(gw, gw + MAX_HORIZON) if g <= len(data.bootstrap.events))
    saved = load_saved_news(gw) if news else None
    if saved is None:
        return project(data, train_through=gw - 1, target_gws=targets, use_availability=False)
    replayed = replace(data, bootstrap=with_saved_news(data.bootstrap, saved))
    return project(replayed, train_through=gw - 1, target_gws=targets, use_availability=True)


def _task(manager: dict, name: str, cfg: dict) -> tuple[str, dict | None, str | None]:
    try:
        return name, simulate(manager, name, cfg), None
    except Exception as e:  # report and carry on
        return name, None, f"{manager['entry']}: {type(e).__name__}: {e}"


def load_sample() -> list[dict]:
    return [json.loads(f.read_text(encoding="utf-8")) for f in sorted(SAMPLE.glob("*.json")) if not f.name.startswith("_")]


def chip_credit(sample: list[dict], start: int, end: int, live: dict) -> dict[str, float]:
    """What a first-half chip is worth when played, measured on the sample's real chip weeks:
    Bench Boost = bench points, Triple Captain = captain points. Wildcard and Free Hit are
    assumptions (WILDCARD_CREDIT, FREE_HIT_CREDIT)."""
    bb, tc = [], []
    for m in sample:
        history = EntryHistory.model_validate(m["history"])
        for c in history.chips:
            raw = m["picks"].get(str(c.event))
            if not raw or c.event not in live:
                continue
            pk = EntryPicks.model_validate(raw)
            pts = {e: s.total_points for e, s in live[c.event].items()}
            if c.name == BENCH_BOOST:
                bb.append(sum(pts.get(p.element, 0) for p in pk.picks if p.position > 11))
            elif c.name == TRIPLE_CAPTAIN:
                tc.append(pts.get(next(p.element for p in pk.picks if p.is_captain), 0))
    mean = lambda xs, d: st.mean(xs) if xs else d
    return {BENCH_BOOST: mean(bb, 8.0), TRIPLE_CAPTAIN: mean(tc, 6.0), FREE_HIT: FREE_HIT_CREDIT, WILDCARD: WILDCARD_CREDIT}


def run(names: list[str], start: int, end: int, workers: int) -> None:
    sample = load_sample()
    data = load_live()
    print(f"{len(sample)} managers; GW{start}-GW{end}; configs: {', '.join(names)}", flush=True)
    cfgs = [{**BASE, **CONFIGS[n]} for n in names]
    projections = {}
    for gw in range(start, end + 1):
        for news in sorted({c.get("news", False) for c in cfgs}):
            projections[gw, news] = projections_for(data, gw, news)
    exists = {gw: frozenset(el.id for el in data.live[gw].elements) for gw in range(start, end + 1)}
    # Season minutes before each deadline (for the shrink), and the crowd's ownership at the last one.
    minutes: dict[int, dict[int, int]] = {}
    running: dict[int, int] = {}
    for gw in range(1, end + 1):
        if gw >= start:
            minutes[gw] = dict(running)
        for el in data.live[gw].elements:
            running[el.id] = running.get(el.id, 0) + el.stats.minutes
    crowd: dict[int, dict[int, float]] = {}
    top = [m for m in sample if m["band"] in CROWD_BANDS]
    for gw in range(start, end + 1):
        squads = [EntryPicks.model_validate(m["picks"][str(gw - 1)]) for m in top if str(gw - 1) in m["picks"]]
        counts: dict[int, int] = {}
        for sq in squads:
            for pk in sq.picks:
                counts[pk.element] = counts.get(pk.element, 0) + 1
        crowd[gw] = {e: n / len(squads) for e, n in counts.items()} if squads else {}
    # Rivals: every member of each league (someone in several leagues is in the sample once).
    by_entry = {m["entry"]: m for m in sample}
    league_picks: dict[int, dict[int, dict]] = {}
    with FPLClient() as client:
        for league_id in LEAGUES:
            rows = LeagueStandings.model_validate(client.league_standings(league_id)).standings.results
            league_picks[league_id] = {r.entry: by_entry[r.entry]["picks"] for r in rows if r.entry in by_entry}
    # Stand-in leagues for everyone else: same-band managers in random groups (fixed seed).
    pseudo_of: dict[int, str] = {}
    by_band: dict[str, list[dict]] = {}
    for m in sample:
        if not m["league"]:
            by_band.setdefault(m["band"], []).append(m)
    for band, members in sorted(by_band.items()):
        members = sorted(members, key=lambda m: m["entry"])
        random.Random(f"{band}").shuffle(members)
        for i in range(0, len(members), PSEUDO_LEAGUE):
            key = f"stand-in {band} {i // PSEUDO_LEAGUE}"
            league_picks[key] = {m["entry"]: m["picks"] for m in members[i:i + PSEUDO_LEAGUE]}
            pseudo_of.update((m["entry"], key) for m in members[i:i + PSEUDO_LEAGUE])

    OUT.mkdir(parents=True, exist_ok=True)
    tasks = []
    for name in names:
        path = result_path(name)
        done = set()
        if path.exists():
            done = {json.loads(line)["entry"] for line in path.read_text(encoding="utf-8").splitlines() if line.strip()}
        cfg = {**BASE, **CONFIGS[name]}
        tasks += [(m, name, cfg) for m in sample if m["entry"] not in done and str(start - 1) in m["picks"]]
    print(f"{len(tasks)} simulations to run", flush=True)
    started = time.perf_counter()
    with ProcessPoolExecutor(max_workers=workers, initializer=_init, initargs=(data, projections, exists, start, end, league_picks, minutes, crowd, pseudo_of)) as pool:
        futures = [pool.submit(_task, *t) for t in tasks]
        for i, fut in enumerate(as_completed(futures), 1):
            name, result, error = fut.result()
            if error:
                print(f"  [{name}] failed {error}", flush=True)
            else:
                try:
                    with open(result_path(name), "a", encoding="utf-8") as f:
                        f.write(json.dumps(result) + "\n")
                except OSError as e:  # never let one bad write end the run
                    print(f"  [{name}] couldn't save {result['entry']}: {e}", flush=True)
            if i % 50 == 0 or i == len(futures):
                print(f"  {i}/{len(futures)} ({(time.perf_counter() - started) / 60:.0f} min)", flush=True)


def report(start: int, end: int) -> str:
    sample = load_sample()
    data = load_live()
    live = {gw: {el.id: el.stats for el in data.live[gw].elements} for gw in data.live}
    credit = chip_credit(sample, 1, end, live)
    lines = [
        f"GW{start}-GW{end}. Totals over the window, net of hits. Unused first-half chips at the end are credited at "
        + ", ".join(f"{k} {v:.1f}" for k, v in credit.items()) + " (planner and real manager alike).",
        "",
        "| Config | Managers | vs real (all) | ±95% | vs real: leagues | rank ~1M-10k | rank ~1k | India top 200 | Half A | Half B | vs real, GW11+ | vs no transfers | vs base, same managers | Hits/manager | Chips played |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    base_path = result_path("base")
    base_rows = {}
    if base_path.exists():
        base_rows = {json.loads(l)["entry"]: json.loads(l) for l in base_path.read_text(encoding="utf-8").splitlines() if l.strip()}
    for name in CONFIGS:
        path = result_path(name)
        if not path.exists():
            continue
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        if not rows:
            continue

        def total(r: dict, key: str, first: int = start) -> float:
            return sum(r[key].get(str(g), r[key].get(g, 0)) for g in range(first, end + 1))

        def diff(r: dict) -> float:
            sim = total(r, "sim") + sum(credit[c] for c in r["sim_unused"])
            real = total(r, "real") + sum(credit[c] for c in r["real_unused"])
            return sim - real

        def m(rs: list[dict]) -> str:
            return f"{st.mean(diff(r) for r in rs):+.1f}" if rs else "—"

        d = [diff(r) for r in rows]
        ci = 2 * st.stdev(d) / math.sqrt(len(d)) if len(d) > 1 else float("nan")
        groups = {
            "leagues": [r for r in rows if r["group"] == "leagues"],
            "mid": [r for r in rows if r["band"] in ("rank ~1M", "rank ~100k", "rank ~10k")],
            "1k": [r for r in rows if r["band"] == "rank ~1k"],
            "india": [r for r in rows if r["band"] == "India top 200"],
        }
        vs_hold = st.mean(total(r, "sim") - total(r, "hold") for r in rows)
        late = f"{st.mean(total(r, 'sim', 11) - total(r, 'real', 11) for r in rows):+.1f}" if end >= 11 else "—"
        paired = [diff(r) - diff(base_rows[r["entry"]]) for r in rows if r["entry"] in base_rows]
        vs_base = (f"{st.mean(paired):+.1f} ± {2 * st.stdev(paired) / math.sqrt(len(paired)):.1f}"
                   if name != "base" and len(paired) > 1 else "")
        chips: dict[str, int] = {}
        for r in rows:
            for c in r["chips"].values():
                chips[c] = chips.get(c, 0) + 1
        chip_txt = ", ".join(f"{k} {v / len(rows):.0%}" for k, v in sorted(chips.items())) or "none"
        lines.append(
            f"| {name} | {len(rows)} | {st.mean(d):+.1f} | {ci:.1f} | {m(groups['leagues'])} | {m(groups['mid'])} | {m(groups['1k'])} | "
            f"{m(groups['india'])} | {m([r for r in rows if r['entry'] % 2 == 0])} | {m([r for r in rows if r['entry'] % 2 == 1])} | "
            f"{late} | {vs_hold:+.1f} | {vs_base} | {st.mean(r['hits'] for r in rows):.1f} | {chip_txt} |"
        )
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--from", dest="start", type=int, default=4)
    ap.add_argument("--to", dest="end", type=int, default=9)
    ap.add_argument("--configs", nargs="+", default=None, help=f"subset of: {', '.join(CONFIGS)}")
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 2))
    ap.add_argument("--report", action="store_true")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    if args.report:
        print(report(args.start, args.end))
        return
    run(args.configs or list(CONFIGS), args.start, args.end, args.workers)
    print()
    print(report(args.start, args.end))


if __name__ == "__main__":
    main()
