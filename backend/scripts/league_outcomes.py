"""Share of league rivals beaten over GW4-16, per strategy config (real and stand-in leagues).

Rivals score their real points; the simulated manager scores the config's points. Results from
scripts.tune; the stand-in leagues are rebuilt exactly as tune.run does.

    python -m scripts.league_outcomes base "crowd +4, plain floor" balanced "balanced, crowd +4"
"""
import json
import math
import random
import statistics as st
import sys

from scripts.tune import CONFIGS, PSEUDO_LEAGUE, load_sample, result_path

START, END = 4, 16
sample = load_sample()
real = {
    m["entry"]: sum(r["points"] - r["event_transfers_cost"] for r in m["history"]["current"] if START <= r["event"] <= END)
    for m in sample
}

# Leagues: Nikhil's real ones (by the sample's league field), and the same stand-ins as tune.run.
leagues: dict[object, list[int]] = {}
for m in sample:
    if m["league"]:
        leagues.setdefault(m["league"], []).append(m["entry"])
by_band: dict[str, list[dict]] = {}
for m in sample:
    if not m["league"]:
        by_band.setdefault(m["band"], []).append(m)
for band, members in sorted(by_band.items()):
    members = sorted(members, key=lambda m: m["entry"])
    random.Random(f"{band}").shuffle(members)
    for i in range(0, len(members), PSEUDO_LEAGUE):
        leagues[f"stand-in {band} {i // PSEUDO_LEAGUE}"] = [m["entry"] for m in members[i:i + PSEUDO_LEAGUE]]
league_of = {e: k for k, es in leagues.items() for e in es}


def load(name: str) -> dict[int, float]:
    p = result_path(name)
    rows = [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]
    return {r["entry"]: sum(r["sim"].values()) for r in rows}


def beaten(sim: dict[int, float], e: int) -> float | None:
    rivals = [r for r in leagues[league_of[e]] if r != e]
    if not rivals or e not in sim:
        return None
    return sum((sim[e] > real[r]) + 0.5 * (sim[e] == real[r]) for r in rivals) / len(rivals)


def first(sim: dict[int, float], e: int) -> float | None:
    rivals = [r for r in leagues[league_of[e]] if r != e]
    if not rivals or e not in sim:
        return None
    return float(all(sim[e] > real[r] for r in rivals))


sys.stdout.reconfigure(encoding="utf-8")
names = sys.argv[1:] or ["base", "crowd +4, plain floor", "balanced", "balanced, crowd +4", "risky", "risky, crowd +4"]
sims = {n: load(n) for n in names}
entries = [e for e in league_of if all(e in s for s in sims.values()) and len(leagues[league_of[e]]) > 1]
print(f"{len(entries)} managers in {len(leagues)} leagues ({sum(1 for k in leagues if isinstance(k, int))} real)")
print("| Config | Points (mean) | Rivals beaten | Finishes 1st | Points vs Protect, same managers | Rivals beaten vs Protect |")
print("| --- | --- | --- | --- | --- | --- |")
ref = sims[names[0]]
for n, s in sims.items():
    pts = [s[e] for e in entries]
    b = [beaten(s, e) for e in entries]
    f = [first(s, e) for e in entries]
    d = [s[e] - ref[e] for e in entries]
    db = [beaten(s, e) - beaten(ref, e) for e in entries]
    ci = lambda xs: 2 * st.stdev(xs) / math.sqrt(len(xs)) if len(xs) > 1 and any(xs) else 0.0
    print(f"| {n} | {st.mean(pts):.1f} | {st.mean(b):.1%} | {st.mean(f):.1%} | {st.mean(d):+.1f} ± {ci(d):.1f} | {st.mean(db):+.1%} ± {ci(db):.1%} |")
