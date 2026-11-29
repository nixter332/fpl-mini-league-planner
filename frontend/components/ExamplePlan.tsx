"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { getExplanation, getPlans, NO_CHOSEN_CHIPS, pageQuery, type PlanParams } from "@/lib/api";
import { track } from "@/lib/analytics";
import { DEMO_LEAGUE, DEMO_TEAM, startDemo } from "@/lib/nav";
import { signed } from "@/lib/format";
import type { ExplainResponse, PlansResponse } from "@/lib/types";

// The sample team's plan for this week, as on its Plans page. It's the same request for every
// visitor, so the backend solves it (and Claude explains it) once, not once per visitor.
const PARAMS: PlanParams = {
  team: DEMO_TEAM, league: DEMO_LEAGUE, strategy: "balanced", horizon: 4, hits: 0, ...NO_CHOSEN_CHIPS, chips: false,
};

/** "Here's what you'd get": a real plan on the start page, before we ask anyone for an ID. */
export function ExamplePlan() {
  const router = useRouter();
  const [data, setData] = useState<PlansResponse | null>(null);
  const [why, setWhy] = useState<ExplainResponse | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let live = true;
    getPlans(PARAMS)
      .then((d) => {
        if (!live) return;
        setData(d);
        track("example_plan_shown");
        getExplanation(PARAMS, 1).then((e) => live && setWhy(e));
      })
      .catch(() => live && setFailed(true));
    return () => {
      live = false;
    };
  }, []);

  if (failed) return null; // the rest of the page still works
  const plan = data?.plans[0];
  const first = plan?.gameweeks[0];
  const name = (id: number) => data?.players[id]?.name ?? "?";

  return (
    <div className="flex flex-col gap-2.5 rounded-2xl border-[1.5px] border-accent-line bg-surface p-4" data-testid="example-plan">
      <div className="flex items-center justify-between gap-2">
        <div className="text-[13px] font-semibold">
          {data ? `This week's plan for a real team (GW${data.gws[0]})` : "This week's plan for a real team"}
        </div>
        <span className="shrink-0 rounded-full bg-pill px-2 py-0.5 text-[11px] font-semibold text-text2">Example</span>
      </div>

      {!plan || !first ? (
        <div className="flex flex-col gap-2" role="status" aria-label="Loading an example plan">
          <div className="h-11 animate-pulse rounded-[10px] bg-seg" />
          <div className="h-4 w-2/3 animate-pulse rounded bg-seg" />
        </div>
      ) : (
        <>
          <div className="flex flex-col gap-1.5">
            {first.moves.length === 0 ? (
              <div className="rounded-[10px] bg-surface2 px-3 py-2 text-sm font-semibold">Roll the transfer: save it for next week</div>
            ) : (
              first.moves.map((m) => (
                <div key={m.player_out} className="flex items-center gap-2 rounded-[10px] bg-surface2 px-3 py-2 text-sm">
                  <span className="min-w-0 flex-1 truncate font-semibold">{name(m.player_out)}</span>
                  <span className="text-text3">→</span>
                  <span className="min-w-0 flex-1 truncate font-semibold text-good">{name(m.player_in)}</span>
                </div>
              ))
            )}
          </div>
          <div className="flex items-baseline justify-between gap-3 text-[12.5px] text-text2">
            <span>
              Expected points gained over {data!.horizon} GWs · Captain {name(first.captain)}
            </span>
            <span className="font-display text-base font-bold text-text">{signed(plan.xpts_gain)}</span>
          </div>
          {why?.status === "ok" && why.why && (
            <div className="rounded-[10px] bg-why-bg px-3 py-2 text-[12.5px] leading-[1.45]" data-testid="example-why">
              <span className="font-semibold text-why-label">Why: </span>
              {why.why}
            </div>
          )}
          <button
            type="button"
            onClick={() => {
              startDemo();
              track("example_plan_opened");
              track("demo_started", { from: "example" });
              router.push(`/plans?${pageQuery(PARAMS)}`);
            }}
            className="flex h-11 items-center justify-center rounded-[10px] bg-accent text-sm font-semibold text-white"
          >
            See the full plan
          </button>
          <div className="text-center text-[11.5px] text-text3">Then paste your own team below for yours. No login, never your FPL password.</div>
        </>
      )}
    </div>
  );
}
