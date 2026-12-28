# Plan backtest

**Question (Nikhil, 8 Nov 2026):** if a manager had followed the planner every week, what would they have scored?

Code: `backend/app/optimizer/simulate.py` (scoring and week-to-week state) and `backend/scripts/backtest_plans.py`. Run it:

```
cd backend
python -m scripts.backtest_plans --leagues 1883627 1863820 1145494 --from 5 --to 9
python -m scripts.backtest_plans --report --out data/cache/backtest-plans.json   # tables only
```

## Method

For every member of three of Nikhil's leagues (SIUUUUU, Azad and Gulmohur: 17 managers), the simulation starts from the manager's real squad, bank and free transfers after GW4. Then, each week from GW5 to GW9:

1. Project points using only data from before that deadline.
2. Solve the app's Plan 1 for the chosen strategy (4-gameweek horizon). The manager's rivals are the other members of their league.
3. Make Plan 1's first-week transfers, and pick its XI, captain and vice.
4. Score the week with the real points. FPL's automatic substitutions and vice-captaincy apply, and hits are taken off.
5. Carry the squad, bank and free transfers into the next week.

**Scoring check.** Run on each manager's real picks, the scorer reproduced FPL's points exactly in 113 out of 113 manager-weeks (all weeks without chips).

**Comparisons:**
- **No transfers:** the starting squad kept all five weeks, with the model's XI and captain each week.
- **What the manager really did:** their FPL points, net of hits.

**Limits, all of which work against the planner:**
- Injury news is switched off. Today's news would leak the future, and there's no record of past news. Real managers knew who was injured; the simulation bought Isak 3 times in the week he didn't play.
- Chips aren't simulated. 9 of the 17 managers played a wildcard or free hit in this window.
- Prices are today's prices.

## Results (GW5–GW9, 17 managers)

Totals over the five weeks, net of hits:

| Way of playing | Avg points | vs real manager | vs no transfers | Beat the real manager | Hits taken |
| --- | --- | --- | --- | --- | --- |
| What managers really did | 258.8 | | +10.4 | | |
| No transfers | 248.4 | −10.4 | 0.0 | 7 of 17 | 0 |
| Protect | 244.9 | −13.8 | −3.5 | 4 of 17 | 40 |
| Balanced | 249.4 | −9.4 | +0.9 | 6 of 17 | 32 |
| Risky | 243.2 | −15.6 | −5.2 | 3 of 17 | 35 |
| Protect, saved transfer worth 0 | 248.9 | −9.8 | +0.5 | 5 of 17 | 35 |
| **Protect, no hits** | 251.8 | −7.0 | +3.4 | 5 of 17 | 0 |
| **Balanced, no hits** | 252.4 | −6.4 | +4.0 | 7 of 17 | 0 |
| Protect, no hits, saved transfer worth 0 | 253.4 | −5.4 | +4.9 | 6 of 17 | 0 |

Against the 8 managers who used no wildcard or free hit, Protect with no hits scored **+13.5 points** more than the real managers over the five weeks.

**How noisy is this?** The 95% range on "vs no transfers" is about ±10 points for all 17 managers, and about ±17 for the 8 without chips. Five weeks is a small sample, and one João Pedro haul in GW6 swung the result by around 7 points. **None of the differences between strategies is statistically clear.** What follows are directions, not proofs.

## What we learned

1. **Team selection is good.** On each manager's real squad, the model's XI and captain beat the manager's own choices by **+1.1 points a week** (85 manager-weeks, no chip weeks). The captaincy alone is worth +0.7 a week. The model chose the same captain as the manager 69% of the time.
2. **Hits didn't pay.** Protect took 40 hits, about 9 points per manager, and the extra transfers didn't earn them back. Every strategy did better without hits: Protect gained 7 points and Balanced gained 3. This is the "optimizer's curse": the solver takes a hit when its projected gain beats 4, and it picks the moves whose projections are luckiest, so the real gain is smaller than projected. **Change: the app now defaults to 0 hits.** Users can still allow them.
3. **Saving free transfers (worth 1.5):** no measurable effect either way. With no hits it made the same number of transfers (107). We keep it because it stops the transfers Nikhil flagged, such as swapping a backup keeper who never plays.
4. **Transfers in general** add only a few points over five weeks compared with keeping the squad, and without injury news the planner gives back some of that gain. In the app, with live injury news, it should do better. We'll know more once more weeks are played.

## Chips (9 Nov 2026)

The same 17 managers, GW5–GW9, no hits. The run also fixed a leak: simulated squads may now only contain players who existed that week. Wildcards had let the planner buy players added to the game later. Earlier runs had none of these: 0 of 891 transfers.

| Way of playing | Avg points | vs real manager | vs no transfers | Beat the real manager |
| --- | --- | --- | --- | --- |
| What managers really did | 258.8 | | +10.4 | |
| Keep the GW4 squad | 248.4 | −10.4 | 0.0 | 7 of 17 |
| Protect, no hits, no chips | 253.2 | −5.5 | +4.8 | 6 of 17 |
| **Protect, no hits, chips matched** | **258.9** | **+0.1** (±15) | +10.5 | 6 of 17 |
| Balanced, no hits, chips matched | 254.9 | −3.9 | +6.5 | 7 of 17 |
| Protect, no hits, planner chooses chips | 273.5 | +14.8 (±19) | +25.1 | 11 of 17 |

The scorer also matched FPL exactly on every real Bench Boost and Triple Captain week in these leagues (6 of 6), on top of the 113 normal weeks.

What it means:

1. **Chips matched is the fair test.** The planner gets the same chip in the same week as each real manager. It then scores level with the real managers. With chip timing taken out, its transfers, XI and captains are as good as these managers' were.
2. **"Planner chooses chips" isn't a fair win yet.**
   - It played a Wildcard in GW5 for 16 of the 17 managers.
   - It played Bench Boost in GW6 and Triple Captain in GW7 for 10 of them.

   The real managers played only Wildcards (8) and one Free Hit in this window, and still hold Bench Boost and Triple Captain for GW10–19. So the planner has simply spent more chips. The fair comparison is at GW19, when everyone must have used their first-half chips.
3. **The Wildcard bar is too low.** "Play it if it beats the best plan by 6 xPts over the horizon" fires almost every week early in the season, because a rebuild after a few weeks of data always looks better on paper. The "chips this week" card in the app only reports the number and doesn't recommend playing. Its threshold should still be raised before it's used as advice, and the GW19 rerun is how we'll tune it, along with the Bench Boost and Triple Captain keep values (8 and 6).

*Note:* this run decided Bench Boost and Triple Captain inside the model. The app now decides them after solving (see `docs/optimizer.md` → Chips), so the GW19 rerun will measure that version.

**Next for chips:** rerun after GW19 over GW5–19, with chips matched and with the planner choosing. By then every first-half chip has been used, and saved injury news covers GW11 onwards.

## Tuning on 412 managers (9 Nov 2026)

`python -m scripts.tune --from 4 --to 9` (results in `data/cache/tune/`, about 3 hours with 10 workers). 416 managers from three mini-leagues, overall ranks ~1M to ~10k, ~1k, and India's top 200 (`scripts/collect_managers.py`); 4 fail (their starting squad is infeasible). Each runs GW4–9 from their real GW3 squad, Protect, no injury news, with real points and auto-subs. Unused first-half chips at the end are credited at the sample's average real chip week (Bench Boost 17.6, Triple Captain 10.3) or an assumption (Free Hit 6, Wildcard 10), for planner and manager alike.

"Base" is the app's settings, with a user who follows the chip advice: play a Wildcard when the best plan with it beats the best without by 10+, a Free Hit by 4+.

| Setting | vs real, all (±3.5) | Leagues | ~1M–10k | ~1k | India top 200 | Hits |
| --- | --- | --- | --- | --- | --- | --- |
| Base | −88.7 | −17.2 | −78.4 | −110.0 | −97.4 | 0 |
| No chips | −53.2 | +0.6 | −35.2 | −78.2 | −65.3 | 0 |
| Chips matched to the real manager | −66.3 | −1.9 | −45.7 | −95.8 | −80.1 | 0 |
| Wildcard never | −71.0 | −5.7 | −57.3 | −87.5 | −83.0 | 0 |
| Wildcard bar 15 | −84.9 | −16.0 | −74.0 | −104.5 | −94.1 | 0 |
| Free Hit never | −82.1 | −15.9 | −71.8 | −104.6 | −90.0 | 0 |
| BB/TC keep low (4/3) | −89.2 | −18.2 | −77.7 | −110.9 | −98.7 | 0 |
| BB/TC keep high (12/9) | −86.0 | −19.8 | −74.0 | −109.8 | −94.7 | 0 |
| Saved FT worth 0 | −92.9 | −16.3 | −83.0 | −110.9 | −102.4 | 0 |
| Saved FT worth 3 | −85.3 | −25.6 | −73.2 | −103.1 | −95.0 | 0 |
| 1 hit allowed | −89.2 | −22.8 | −77.2 | −106.0 | −99.9 | 0.8 |
| 1 hit, margin 2 | −86.0 | −24.5 | −74.0 | −107.3 | −95.1 | 0 |
| 2 hits, margin 4 | −86.1 | −24.3 | −76.3 | −106.6 | −93.7 | 0 |

Points are totals over the 6 weeks, net of hits. The leagues group is small, so that column is noisy.

**What we learned**
- The chip advice loses points. The planner's Wildcard calls are the worst part: it advises one for 84% of managers, mostly in GW4, when projections are weakest. Never taking that advice gains 18; raising the bar to 15 gains only 4. Ignoring the Free Hit advice gains 7.
- With chips timed like the real managers, the planner is level with ordinary mini-league managers (−1.9) and well behind the top 10k, top 1k and India top 200.
- "No chips" looks best partly because unused chips are credited at an average real chip week, which is generous. It doesn't mean chips are worthless.
- How readily the planner plays Bench Boost and Triple Captain barely matters (within ±3).
- Hits don't pay: allowing one costs 0.5, and with a margin of 2 or more none are taken.
- A banked free transfer is worth keeping: valuing it at 0 costs 4; valuing it at 3 instead of 1.5 gains 3.
- The planner overrates the players it buys (`scripts/diagnose_transfers.py`, 911 transfers): projected 15.4, scored 11.6. Players sold are projected about right (10.1 vs 9.9). Each transfer gains +1.6 against +5.3 projected, and the gap is largest in GW4–6. Players bought who then didn't play are only 5% of transfers.

**Applied (9 Nov 2026):** the chip advice was removed, and a saved free transfer is now worth 3.

### Run 2: the new settings, and a discount on players you'd buy

The base is now the app after those changes: no Wildcard or Free Hit unless you choose one, and a saved free transfer worth 3. Run 1's results are kept in `data/cache/tune-v1/`, run 2's in `data/cache/tune-v2/`.

| Setting | vs real, all (±3.7) | Leagues | ~1M–10k | ~1k | India top 200 | vs no transfers |
| --- | --- | --- | --- | --- | --- | --- |
| Base (new) | −56.3 | −6.5 | −39.7 | −81.3 | −66.9 | +8.0 |
| Buy discount 10% | −55.1 | +0.3 | −38.0 | −80.5 | −66.5 | +9.2 |
| Buy discount 20% | −54.3 | −5.2 | −35.5 | −78.5 | −66.6 | +10.0 |
| Buy discount 30% | −57.0 | −5.0 | −37.2 | −80.5 | −70.6 | +7.6 |

- The new settings gained 22 real points over the 6 weeks: "vs no transfers" went from −14.0 to +8.0. Counting the Wildcard and Free Hit still in hand, the total is 32 points (−88.7 to −56.3).
- The "buy discount" lowers the projections of players you don't own by that share when planning; scoring still uses real points. Compared with the new base, same manager to same manager: 10% +1.2 ± 1.7, 20% +2.1 ± 2.0, 30% −0.3 ± 2.0. 20% is only just outside the noise, about 0.3 points a week, and it was tested only on GW4–9, when projections are weakest. Not applied yet; retest at the GW19 rerun, perhaps with a discount that fades as the season goes on.

### Run 3 (20 Nov 2026): the buy discount with GW10 added

Same 412 managers, now GW4–10 (GW10 picks added with `collect_managers --extend`). Base is the app as it is. `python -m scripts.tune --from 4 --to 10 --configs base "buy discount 10%" "buy discount 20%" "buy discount 30%" "buy discount 30% fading"`, about 45 minutes with 11 workers. Results are in `data/cache/tune/`.

| Setting | vs real, all (±4) | Leagues | ~1M–10k | ~1k | India top 200 | vs no transfers | vs base, same managers |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Base | −50.2 | +8.6 | −29.3 | −72.4 | −65.6 | +29.1 | |
| Buy discount 10% | −50.3 | +5.3 | −29.3 | −76.5 | −64.3 | +29.1 | +0.1 ± 2.2 |
| Buy discount 20% | −53.2 | +6.4 | −29.9 | −78.7 | −69.6 | +26.1 | −3.0 ± 2.5 |
| Buy discount 30% | −58.3 | +4.0 | −34.7 | −82.2 | −75.5 | +21.3 | −7.7 ± 2.7 |
| 30%, fading to 0 by GW19 | −56.4 | +5.5 | −32.4 | −80.6 | −73.8 | +23.1 | −5.9 ± 2.6 |

- **The buy discount is rejected.** On GW4–9 the 20% discount again looked slightly better (+1.9 ± 2.0, as in run 2). In GW10 alone it lost 4.8, so over the whole window it's −3.0. The players it stopped the planner from buying were the ones who scored in GW10.
- **GW10 was the planner's best week by far.** On base settings its transfers gained 21.1 over keeping the squad that week, and it beat the real managers by 4.1. That's one week, so the jump in "vs no transfers" (+8.0 over GW4–9 in run 2, +29.1 over GW4–10 here) is mostly GW10.
- **The overrating of bought players (projected 15.4, scored 11.6) stays a known limit.** A flat discount on buys doesn't fix it. Something more targeted might, such as shrinking only the projections that rest on few minutes. That's for the GW19 rerun.
- Against the members of Nikhil's leagues, the planner is now ahead (+8.6, a small and noisy group). It's still well behind the top 10k, top 1k and India top 200.

### Run 4 (28 Dec 2026): GW4–16, injury news, and four transfer ideas

Same sample, now GW4–16 (GW11–16 picks added with `collect_managers --extend --to 16`), all 416 managers (a player who has since changed clubs no longer makes a real squad infeasible). New base: the app as it is (Protect, no hits), chips matched to each real manager's weeks, and from GW11 the injury news saved before each deadline. `python -m scripts.tune --from 4 --to 16 --workers 13`, about 3 hours. Run 3 is kept in `data/cache/tune-v3/`.

"Crowd +c" adds c × (share of the sample's rank ~1k and India top 200 managers who owned the player at the previous deadline) to every week of his projection when planning. Scoring still uses real points.

| Setting | vs real, all (±5) | Leagues | ~1M–10k | ~1k | India top 200 | vs base, same managers |
| --- | --- | --- | --- | --- | --- | --- |
| Base | −70.9 | +17.4 | −44.2 | −102.2 | −90.7 | |
| No injury news | −71.2 | +12.4 | −46.1 | −98.3 | −90.5 | −0.3 ± 1.3 |
| Transfer margin 1 | −69.5 | +16.9 | −41.4 | −94.4 | −91.8 | +1.4 ± 2.4 |
| Transfer margin 2 | −72.4 | +12.9 | −44.8 | −94.7 | −94.9 | −1.5 ± 2.5 |
| Few-minutes shrink | −67.6 | +6.1 | −39.4 | −96.1 | −88.0 | +3.3 ± 3.5 |
| Crowd +1 | −53.0 | +9.0 | −25.8 | −83.5 | −71.2 | +17.9 ± 2.9 |
| Crowd +2 | −31.7 | +52.5 | −1.3 | −68.0 | −52.6 | +39.2 ± 2.9 |
| Crowd +3 | −18.3 | +76.7 | +9.7 | −47.1 | −40.4 | +52.6 ± 3.2 |
| **Crowd +4** | **−10.6** | **+83.1** | **+14.8** | **−36.2** | **−31.4** | **+60.3 ± 3.4** |
| Crowd +6 | −12.7 | +77.2 | +12.5 | −35.8 | −33.5 | +58.2 ± 3.2 |
| Crowd +2, transfer margin 1 | −32.3 | +58.6 | −2.6 | −66.0 | −53.9 | +38.6 ± 3.1 |
| Horizon 3 | −70.9 | +25.2 | −42.9 | −100.3 | −93.0 | −0.1 ± 2.7 |
| Horizon 6 | −83.7 | +15.1 | −54.0 | −117.5 | −106.0 | −12.8 ± 3.1 |
| Decay 0.75 | −67.8 | +21.5 | −40.0 | −94.4 | −89.6 | +3.1 ± 2.4 |
| Decay 1.0 | −72.6 | +18.0 | −44.7 | −101.8 | −94.1 | −1.7 ± 2.4 |

Totals over the 13 weeks, net of hits; "vs base" pairs each manager with himself.

### Last season (28 Dec 2026): 2025-26 from GW1 to GW38

`python -m scripts.history_season --download` fetches 2025-26 from vaastav/Fantasy-Premier-League (MIT) into `data/cache/history/2025-26/`; `--check` rescored 29,757 player-matches with today's rules, 100% matching. `python -m scripts.backtest_season --seeds 30` then plays the whole season: the planner picks its GW1 squad (a Wildcard from an empty squad), then plans every week with real prices, real points and auto-subs. 30 starts per setting (seed 0 as projected, seeds 1–29 with noise on GW1 projections), about 10 minutes per setting. The app's chip setting is kept (no Bench Boost or Triple Captain unless you choose one), so unused chips are credited at the end. Crowd here is overall FPL ownership at the previous deadline. Results in `data/cache/backtest-season/`.

354 of the 416 sample managers played 2025-26, including all 17 members of Nikhil's leagues (their median 2,073; the whole sample's 2,190, about rank 1.0M).

| Setting | Total with chip credit | ≈ 2025/26 rank | Beats Nikhil's leagues | Beats the sample | vs base, same start |
| --- | --- | --- | --- | --- | --- |
| Base | 2,089 | 2.43M | 53% | 24% | |
| Planner plays BB/TC | 2,064 | 2.88M | 47% | 21% | −25.4 ± 11.3 |
| Transfer margin 1 | 2,108 | 2.10M | 53% | 27% | +19.4 ± 19.5 |
| Few-minutes shrink | 2,104 | 2.19M | 53% | 27% | +15.1 ± 23.7 |
| Crowd +2 | 2,143 | 1.63M | 53% | 37% | +54.2 ± 20.0 |
| Crowd +3 | 2,178 | 1.16M | 59% | 47% | +89.4 ± 22.8 |
| **Crowd +4** | **2,188** | **1.02M** | **59%** | **50%** | **+99.4 ± 23.2** |
| Crowd +6 | 2,155 | 1.41M | 59% | 39% | +65.7 ± 25.1 |
| Crowd +8 | 2,132 | 1.79M | 53% | 34% | +43.1 ± 23.7 |
| Horizon 3 / 6 | 2,098 / 2,084 | | | | +8.7 ± 38 / −4.4 ± 23 |
| Decay 0.75 / 1.0 | 2,099 / 2,076 | | | | +10.1 ± 23 / −12.6 ± 13 |
| 1 hit, margin 2 | 2,108 | 2.10M | 53% | 27% | +19.1 ± 21.5 |
| Upper bound: knows who won't play | 2,143 | 1.63M | 53% | 37% | +54.1 ± 33.7 |

Keeping the GW1 squad all season scores 1,359; the planner makes about 36 transfers.

**Projection accuracy, 2025-26 GW4–38** (`data/cache/history/2025-26/accuracy.csv`), players who played: the model's mean absolute error is 2.02, FPL's own `ep_next` 2.29, points per game so far 2.10. The model beats `ep_next` in all 35 gameweeks. It under-projects players who play (2.37 vs 3.03) but is about right over everyone with a fixture (1.11 vs 1.16): it spreads points onto players who then don't play.

### What we learned (run 4 and last season)
- **Ownership is the one big win, in both seasons.** Crowd +4 gains 60 points over GW4–16 this season (±3, 416 managers) and 99 over last season (±23). Both peak at +4 and fall off at +6. With it the planner is about level with the sample's ~1M–10k managers this season, and with a median sample manager (rank ~1.0M) last season.
- Crowd +4 beats even a planner that knows who won't play (+54 last season), so ownership carries more than injury news: form, minutes, set pieces, things the model misses.
- Saved injury news barely moves results (−0.3 without it), partly because it starts at GW11.
- Transfer margins, the few-minutes shrink and decay 0.75 are small and within noise in at least one season. A longer horizon (6) loses in both seasons.
- Letting the planner play Bench Boost and Triple Captain costs 25 last season: the app's setting (you choose them) stays.

**Recommended:** add crowd +4 to planning, using the top-1k ownership the app already saves each gameweek (`backend/data/template/`). Recheck at the GW19 rerun.

**Built (28 Dec 2026, `PoolPlayer.crowd`, `inputs.with_crowd`).** Rerun through the app's code on the same 416 managers:

| Setting | vs base, GW4–16 | vs base, last season | Plan-weeks where Plan 1 shows fewer xPts than no transfers |
| --- | --- | --- | --- |
| Crowd +4, the floor counts the bonus | +60.1 ± 3.4 | +99.4 ± 23.2 | 8.3% (1.6% below −4; worst −13.1) |
| **Crowd +4, floor on xPts alone (shipped)** | **+58.1 ± 3.5** | **+99.9 ± 24.2** | **0** |

The do-no-harm floor stays on xPts alone, as agreed: it costs about 2 points over 13 weeks (within noise) and no plan ever shows a loss.

### Strategies (28 Dec 2026): Balanced and Risky, with and without the crowd bonus

Same 416 managers, GW4–16, plain floor. Only the 17 managers from Nikhil's leagues have rivals in the sample, so everyone else gets a stand-in league: random groups of 11 managers from the same rank band, whose real squads are each other's rivals (`pseudo_leagues` in `scripts/tune.py`; 42 leagues). "Rivals beaten" compares the simulated total with each rival's real total over the window; "finishes 1st" means beating all of them.

| Setting | vs Protect (base), same managers | Rivals beaten | Finishes 1st |
| --- | --- | --- | --- |
| Protect | | 9.9% | 0.5% |
| **Protect, crowd +4 (shipped)** | **+58.2 ± 3.5** | **37.2%** | **9.4%** |
| Balanced | −9.4 ± 3.2 | 11.9% | 1.4% |
| Balanced, crowd +4 | +47.6 ± 3.4 | 31.4% | 7.5% |
| Risky | −46.9 ± 4.1 | 5.7% | 0.5% |
| Risky, crowd +4 | +18.7 ± 3.8 | 18.2% | 3.6% |

- The crowd bonus helps every strategy: Balanced +57.0 ± 4.0, Risky +65.6 ± 4.6 over the same strategy without it.
- With the bonus, Balanced gives up about 11 points to Protect and beats fewer rivals (31% vs 37%); Risky gives up about 40 and beats half as many (18%). Leaning away from what rivals own costs more than the swing it buys, even in the measure it's meant for (finishing 1st: 9.4% Protect, 7.5% Balanced, 3.6% Risky).
- Not tested: a manager far behind with few weeks left, the case Risky is meant for. Every simulation here starts level with real rivals at GW3.

## Next

After GW19 (about 4 Jan 2027): `collect_managers --extend --to 19`, rerun `tune --from 4 --to 19` with base and crowd +3/+4/+6, and the chip backtest on GW11–19 with saved news. Ship the ownership setting before the GW21 deadline (16 Jan).
