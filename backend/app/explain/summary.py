"""The facts Claude is allowed to use when explaining a plan.

Everything here comes from the optimizer's output (a PlansResponse). Numbers are rounded the
way the app shows them, and anything Claude might want to say ("£0.6m cheaper", "+7.6 before
the hit") is precomputed, so it never has to do arithmetic. The trust check then only accepts
numbers and names that appear in this summary.

Keys contain no digits on purpose: the trust check reads every number in the JSON as allowed.
"""

from typing import Any

from app.api import schemas as s
from app.optimizer.chips import CHIP_LABELS, FREE_HIT

POSITIONS = {"GKP": "goalkeeper", "DEF": "defender", "MID": "midfielder", "FWD": "forward"}
STRATEGY_MEANING = {
    "protect": "Most points: the most expected points, whatever rivals own. The app's default.",
    "balanced": "Balanced: the most expected points, with a nudge toward players rivals don't have.",
    "risky": "Risky: backs differentials (players rivals don't own) for a bigger swing, at a cost in expected points.",
}
PLAN_TYPES = {
    "free": "uses free transfers only",
    "hit": "takes a points hit for extra transfers",
    "roll": "no transfer this week; saves the free transfer",
}
N_THREATS = 3


def r1(x: float) -> float:
    return round(float(x), 1)


def _club_name(resp: s.PlansResponse, short: str) -> str:
    club = resp.clubs.get(short)
    return club.name if club else short


def _opponents(resp: s.PlansResponse, label: str) -> str:
    """'LEE (H), NEW (A)' -> 'Leeds at home, Newcastle away'; '—' -> 'no game'."""
    if label == "—":
        return "no game"
    venues = {"(H)": "at home", "(A)": "away"}
    parts = []
    for part in label.split(", "):
        short, _, venue = part.partition(" ")
        parts.append(f"{_club_name(resp, short)} {venues.get(venue, venue)}".strip())
    return ", ".join(parts)


def _player(resp: s.PlansResponse, pid: int, gws: list[int]) -> dict[str, Any]:
    p = resp.players[pid]
    n = resp.standing.n_rivals if resp.standing else 0
    games =[g for g in p.gws if g.gw in gws]
    card: dict[str, Any] = {
        "name": p.name,
        "club": _club_name(resp, p.club),
        "position": POSITIONS[p.position],
        "games": [{"gameweek": g.gw, "opponent": _opponents(resp, g.fixture), "expected_points": r1(g.xpts)} for g in games],
        "expected_points_total": r1(sum(g.xpts for g in games)),
        "availability": (p.news or "flagged as doubtful") if p.doubtful else "available",
    }
    if n:
        card["rivals_owning"] = f"{p.rivals_owned} of {n}"
    if p.top_owned is not None:
        card["top_thousand_managers_owning"] = f"{round(100 * p.top_owned)}%"
    return card


def _transfers(resp: s.PlansResponse, plan: s.Plan) -> list[dict[str, Any]]:
    out = []
    for gw in plan.gameweeks:
        remaining = [g for g in resp.gws if g >= gw.gw]
        for m in gw.moves:
            p_out, p_in = _player(resp, m.player_out, remaining), _player(resp, m.player_in, remaining)
            p_out["sells_for_m"] = r1(m.out_price / 10)
            p_in["costs_m"] = r1(m.in_price / 10)
            diff = m.out_price - m.in_price
            move: dict[str, Any] = {
                "gameweek": gw.gw,
                **({"free_hit_one_week_only": True} if gw.chip == FREE_HIT else {}),
                "out": p_out,
                "in": p_in,
                "expected_points_in_minus_out": r1(p_in["expected_points_total"] - p_out["expected_points_total"]),
            }
            if diff > 0:
                move["money_freed_m"] = r1(diff / 10)
            elif diff < 0:
                move["extra_money_spent_m"] = r1(-diff / 10)
            out.append(move)
    return out


def _xpts(resp: s.PlansResponse, pid: int, gw: int) -> float:
    return next((g.xpts for g in resp.players[pid].gws if g.gw == gw), 0.0)


def _captain(resp: s.PlansResponse, pid: int, gw: int) -> dict[str, Any]:
    out: dict[str, Any] = {"name": resp.players[pid].name, "expected_points": r1(_xpts(resp, pid, gw))}
    if resp.players[pid].top_owned is not None:
        out["top_thousand_managers_owning"] = f"{round(100 * resp.players[pid].top_owned)}%"
    if resp.standing and resp.standing.n_rivals:
        out["rivals_who_captained_him_last_week"] = f"{resp.players[pid].rivals_captained} of {resp.standing.n_rivals}"
    return out


def free_transfers_after(plan: s.Plan, max_free: int = 5) -> int:
    """Free transfers left for the gameweek after the plan ends (a Wildcard/Free Hit week keeps them)."""
    last = plan.gameweeks[-1]
    if last.chip in ("wildcard", "freehit"):
        return last.free_transfers
    return min(last.free_transfers - (len(last.moves) - last.hits) + 1, max_free)


def free_transfers_text(plan: s.Plan) -> str:
    """'3 going into GW15': always say which week, so it isn't read as 'after this week'."""
    return f"{free_transfers_after(plan)} going into GW{plan.gameweeks[-1].gw + 1}"


def _chips(resp: s.PlansResponse, plan: s.Plan) -> dict[str, Any]:
    """The chips this plan plays: which, when, who chose it, and what it adds."""
    played = []
    for g in plan.gameweeks:
        if not g.chip:
            continue
        chosen_weeks = {"wildcard": resp.wildcard_gw, "freehit": resp.freehit_gw, "bboost": resp.bboost_gw, "3xc": resp.tcap_gw}
        chosen = chosen_weeks.get(g.chip) == g.gw
        row: dict[str, Any] = {"chip": CHIP_LABELS[g.chip], "gameweek": g.gw, "chosen_by": "you" if chosen else "the planner"}
        if g.chip_xpts:
            row["expected_points_from_chip"] = r1(g.chip_xpts)
        if g.chip == FREE_HIT:
            row["meaning"] = "a one-week squad; your normal squad comes back the week after"
        elif g.chip == "wildcard":
            row["meaning"] = "unlimited free transfers that week; the new squad stays"
        played.append(row)
    if not played:
        return {}
    out: dict[str, Any] = {"chips_played": played}
    if plan.chip_xpts:
        out["expected_points_gain_from_chips"] = r1(plan.chip_xpts)
    return out


def _gw_label(gws: list[int]) -> str:
    return f"GW{gws[0]}" if len(gws) == 1 else f"GW{gws[0]} to GW{gws[-1]}"


def build_summary(resp: s.PlansResponse, plan: s.Plan) -> dict[str, Any]:
    gws = resp.gws
    first = plan.gameweeks[0]
    name = lambda pid: resp.players[pid].name
    n = resp.standing.n_rivals if resp.standing else 0
    # Most points ignores differentials, so its facts leave them out: with them, the reason
    # warned against the recommended plan for not backing differentials (Dec 2026).
    diff = bool(n) and resp.strategy != "protect"

    plan_facts: dict[str, Any] = {
        "recommended": plan.rank == 1,
        "type": PLAN_TYPES[plan.tag],
        **_chips(resp, plan),
        "expected_points_gain_vs_no_transfers": r1(plan.xpts_gain),
        "transfers": _transfers(resp, plan),
        "captain_this_gameweek": _captain(resp, first.captain, first.gw),
        "this_gameweek_projection": {"you_without_transfers": r1(plan.before.xpts), "you_with_this_plan": r1(plan.after.xpts)},
        "expected_points_gain_this_gameweek": r1(plan.after.xpts - plan.before.xpts),
        "free_transfers_after_the_whole_plan": free_transfers_text(plan),
    }
    if plan.hits:
        plan_facts["hits"] = plan.hits
        plan_facts["hit_cost_points"] = 4 * plan.hits
        plan_facts["expected_points_gain_before_hits"] = r1(plan.xpts_gain + 4 * plan.hits)
    if plan.is_roll and len(plan.gameweeks) > 1:
        plan_facts["free_transfers_next_gameweek"] = plan.gameweeks[1].free_transfers
    if diff:
        plan_facts["differential_points_gain"] = r1(plan.differential_gain)
    if n:
        plan_facts["this_gameweek_projection"]["rivals_average"] = r1(plan.after.rivals_avg or 0)
    best = max(plan.after.starting, key=lambda p: _xpts(resp, p, first.gw))
    if best != first.captain and _xpts(resp, best, first.gw) > _xpts(resp, first.captain, first.gw):
        top = _captain(resp, best, first.gw)
        top["expected_points_more_than_your_captain"] = r1(_xpts(resp, best, first.gw) - _xpts(resp, first.captain, first.gw))
        plan_facts["highest_projected_player_in_your_team"] = top
    if not plan.proven_optimal:
        plan_facts["note"] = "the solver ran out of time, so a better plan may exist"

    summary: dict[str, Any] = {
        "strategy": STRATEGY_MEANING[resp.strategy],
        "gameweeks_planned": _gw_label(gws),
        "number_of_gameweeks_planned": len(gws),
        "this_gameweek": f"GW{gws[0]}",
        "free_transfers_now": resp.free_transfers,
        "money_in_bank_m": r1(resp.bank / 10),
        "chips_left": [f"{c.label} (until GW{c.stop})" for c in resp.chips_left],
        "plan": plan_facts,
        **({"top_thousand_managers": "the top 1,000 managers in the overall league, as of the last deadline"}
           if any(p.top_owned is not None for p in resp.players.values()) else {}),
        "other_plans": [
            {
                "recommended": o.rank == 1,
                "type": PLAN_TYPES[o.tag],
                "expected_points_gain_vs_no_transfers": r1(o.xpts_gain),
                "expected_points_gain_this_gameweek": r1(o.after.xpts - o.before.xpts),
                "free_transfers_after_the_whole_plan": free_transfers_text(o),
                **({"differential_points_gain": r1(o.differential_gain)} if diff else {}),
                "transfers_this_gameweek": [f"{name(m.player_out)} out, {name(m.player_in)} in" for m in o.gameweeks[0].moves],
                "chips": [f"{CHIP_LABELS[g.chip]} in GW{g.gw}" for g in o.gameweeks if g.chip],
            }
            for o in resp.plans if o.rank != plan.rank
        ],
    }

    if resp.standing:
        st = resp.standing
        league: dict[str, Any] = {"rivals_compared": n}
        if st.rank:
            league["your_rank"] = st.rank
        if st.league.size:
            league["managers_in_league"] = st.league.size
        if st.gap_to_first is not None:
            league["points_behind_first"] = st.gap_to_first
        summary["league"] = league

    threats = plan.threats[:N_THREATS]
    if threats:
        summary["rival_players_you_wont_have"] = [
            {
                "name": name(t.player),
                "club": _club_name(resp, resp.players[t.player].club),
                "rivals_starting_him": f"{t.rivals_starting} of {n}",
                "expected_points_this_gameweek": r1(t.xpts),
            }
            for t in threats
        ]

    h = plan.head_to_head
    if h:
        who = "the league leader" if h.opponent_rank == 1 else "the manager just above you" if h.points_gap > 0 else "your nearest rival"
        summary["head_to_head"] = {
            "opponent": who,
            "opponent_rank": h.opponent_rank,
            "they_lead_by_points": h.points_gap if h.points_gap > 0 else None,
            "you_lead_by_points": -h.points_gap if h.points_gap < 0 else None,
            "your_expected_points_this_gameweek": r1(h.you_xpts),
            "their_expected_points_this_gameweek": r1(h.them_xpts),
            "players_you_share": h.shared_players,
            "your_players_they_lack": [name(p) for p in h.your_differentials],
            "their_players_you_lack": [name(p) for p in h.their_differentials],
            "their_likely_captain": name(h.their_captain),
        }
        summary["head_to_head"] = {k: v for k, v in summary["head_to_head"].items() if v is not None}
    return summary


CHIP_ADDS = {
    "bboost": "the points of your four bench players that week",
    "3xc": "your captain's points once more that week",
    "freehit": "a one-week squad picked for that week, against your own best lineup; your squad comes back the week after",
}
CHIP_PLAYERS = {"bboost": "your_bench", "3xc": "your_captain", "freehit": "players_it_brings_in"}
MAX_CHIP_PLAYERS = 5


def build_chip_summary(resp: s.ChipsResponse, outlook: s.ChipOutlookOut) -> dict[str, Any]:
    """Facts for explaining one chip's ranking (phase 7). Differences are precomputed."""
    first = resp.gws[0]
    by_gw = {w.gw: w for w in outlook.weeks}
    best = by_gw[outlook.best_gw]
    now = by_gw.get(first)

    def players(week: s.ChipWeekOut) -> list[dict[str, Any]]:
        cards = []
        for pid in week.players:
            p = resp.players[pid]
            g = next((x for x in p.gws if x.gw == week.gw), None)
            cards.append({
                "name": p.name, "club": _club_name(resp, p.club), "position": POSITIONS[p.position],
                "opponent": _opponents(resp, g.fixture) if g else "no game",
                "expected_points": r1(g.xpts) if g else 0.0,
            })
        return sorted(cards, key=lambda c: -c["expected_points"])[:MAX_CHIP_PLAYERS]

    if not outlook.advised:
        verdict = "guide only"
    elif outlook.play_now:
        verdict = "play this week"
    else:
        verdict = "hold"
    key = CHIP_PLAYERS[outlook.name]
    summary: dict[str, Any] = {
        "chip": outlook.label,
        "what_it_adds": CHIP_ADDS[outlook.name],
        "this_gameweek": f"GW{first}",
        "last_gameweek_to_play_it": f"GW{outlook.stop}",
        "verdict": verdict,
        "best_week": f"GW{best.gw}",
        "best_week_expected_points_added": r1(best.xpts),
        "weeks": [{"gameweek": f"GW{w.gw}", "expected_points_added": r1(w.xpts)} for w in outlook.weeks],
        "weeks_within_a_point_of_the_best": [f"GW{g}" for g in outlook.close],
        f"best_week_{key}": players(best),
        "fixtures": resp.fixture_note,
        "squad": "Every week is scored with the squad the manager has now.",
    }
    if now is not None and now.gw != best.gw:
        summary["this_week_expected_points_added"] = r1(now.xpts)
        summary["best_week_more_than_this_week"] = r1(best.xpts - now.xpts)
        summary[f"this_week_{key}"] = players(now)
    return summary


def build_replacement_summary(resp: s.AnalysisResponse, spot: s.SpotOut) -> dict[str, Any]:
    """Facts for explaining the top replacement for one squad player (phase 8 analysis)."""
    gws = resp.gws
    players = resp.players

    def card(pid: int) -> dict[str, Any]:
        p = players[pid]
        games = [g for g in p.gws if g.gw in gws]
        out: dict[str, Any] = {
            "name": p.name,
            "club": _club_name(resp, p.club),
            "position": POSITIONS[p.position],
            "games": [{"gameweek": g.gw, "opponent": _opponents(resp, g.fixture), "expected_points": r1(g.xpts)} for g in games],
            "expected_points_total": r1(sum(g.xpts for g in games)),
            "availability": (p.news or "flagged as doubtful") if p.doubtful else "available",
        }
        return out

    me = players[spot.player]
    current = card(spot.player)
    current["sells_for_m"] = r1((me.sell_price or me.price) / 10)
    options = []
    for r in spot.replacements:
        c = card(r.player)
        c["costs_m"] = r1(players[r.player].price / 10)
        c["team_points_gain"] = r1(r.gain)
        c["rivals_owning"] = players[r.player].rivals_owned
        options.append(c)
    return {
        "strategy": STRATEGY_MEANING[resp.strategy],
        "gameweeks": _gw_label(gws),
        "number_of_gameweeks": len(gws),
        "money_in_bank_m": r1(resp.bank / 10),
        "player_now": current,
        "options_best_first": options,
    }
