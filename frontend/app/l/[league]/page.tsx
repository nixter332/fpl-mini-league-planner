import type { Metadata } from "next";
import Link from "next/link";
import { Countdown } from "@/components/Countdown";
import { Logo } from "@/components/ui";
import { TrackView } from "@/components/TrackView";
import { byProjection, fetchLeaguePreview } from "@/lib/preview-server";
import { ordinal } from "@/lib/format";

// The week's league preview, made to be shared in the league's group chat: the link preview
// shows the image from ./opengraph-image.tsx, and the page leads into the invite flow.

type Props = { params: Promise<{ league: string }> };

export async function generateMetadata({ params }: Props): Promise<Metadata> {
  const { league } = await params;
  const p = await fetchLeaguePreview(league);
  // Managers' names are public on FPL, but these pages aren't for search engines.
  const robots = { index: false, follow: false };
  if (!p) return { title: "League preview · Mini-League Planner", robots };
  const top = byProjection(p)[0];
  const title = `GW${p.gw} preview: ${p.league.name}`;
  const description = `${top.name} is projected to top the league after GW${p.gw}. See every manager's projection, the captains and the differential, then plan your transfers against the league.`;
  return { title, description, robots, openGraph: { title, description, type: "website" }, twitter: { card: "summary_large_image", title, description } };
}

export default async function LeaguePreviewPage({ params }: Props) {
  const { league } = await params;
  const p = await fetchLeaguePreview(league);
  const join = `/?league=${encodeURIComponent(league)}&ref=preview`;

  if (!p) {
    return (
      <main className="flex flex-col gap-4 pt-2">
        <Logo />
        <h1 className="m-0 font-display text-2xl font-bold">League preview</h1>
        <p className="m-0 text-[14px] text-text2">This preview isn&apos;t available right now. You can still open the league and plan your transfers.</p>
        <Link href={join} className="flex h-12 items-center justify-center rounded-[10px] bg-accent text-[15px] font-semibold text-white no-underline">
          Open the league
        </Link>
      </main>
    );
  }

  const rows = byProjection(p);
  return (
    <main className="flex flex-col gap-3.5 pt-2" data-testid="league-preview">
      <TrackView event="league_preview_opened" props={{ managers: p.rows.length }} />
      <Logo />
      <div className="flex flex-col gap-1">
        <h1 className="m-0 font-display text-[26px] font-bold leading-tight">GW{p.gw} preview</h1>
        <div className="text-[15px] font-semibold text-text2">{p.league.name}</div>
      </div>
      <Countdown gw={p.gw} deadline={p.deadline} />

      <div className="flex flex-col gap-1.5 rounded-2xl border border-line bg-surface p-3.5">
        <div className="flex items-baseline justify-between text-xs text-text3">
          <span>Projected after GW{p.gw}</span>
          <span>GW{p.gw} xPts</span>
        </div>
        {rows.map((r) => {
          const move = r.projected_rank !== null ? r.rank - r.projected_rank : 0;
          return (
            <div key={`${r.rank}-${r.name}`} className="flex items-center gap-2.5 border-t border-line py-1.5 first:border-t-0" data-testid="preview-row">
              <span className="w-7 shrink-0 font-display text-sm font-bold">{ordinal(r.projected_rank ?? r.rank)}</span>
              <span className="flex min-w-0 flex-1 flex-col">
                <span className="truncate text-sm font-semibold">{r.name}</span>
                <span className="truncate text-xs text-text3">
                  {r.entry_name} · now {ordinal(r.rank)}
                  {move > 0 ? <span className="font-semibold text-good"> ▲{move}</span> : move < 0 ? <span className="font-semibold text-bad"> ▼{-move}</span> : null}
                </span>
              </span>
              <span className="shrink-0 font-display text-sm font-bold">{r.xpts.toFixed(1)}</span>
            </div>
          );
        })}
        {p.more_members && <div className="pt-1 text-xs text-text3">Showing the top {p.rows.length} of the league.</div>}
      </div>

      {(p.captains.length > 0 || p.differential) && (
        <div className="flex flex-col gap-1.5 rounded-2xl border border-line bg-surface p-3.5 text-[13px] leading-[1.45] text-text2">
          {p.captains.length > 0 && (
            <div>
              <b className="text-text">Captains at GW{p.squads_from_gw}:</b> {p.captains.map((c) => `${c.player} ×${c.managers}`).join(", ")}
            </div>
          )}
          {p.differential && (
            <div>
              <b className="text-text">The differential:</b> only {p.differential.owner} has {p.differential.player} ({p.differential.club}),
              projected {p.differential.xpts.toFixed(1)} this week.
            </div>
          )}
        </div>
      )}

      <Link href={join} className="flex h-12 items-center justify-center rounded-[10px] bg-accent text-[15px] font-semibold text-white no-underline" data-testid="preview-join">
        Plan your transfers against this league
      </Link>
      <div className="text-center text-xs text-text3">
        Tap your name in the league. No login, and we never ask for your FPL password.
      </div>
      <div className="text-center text-[11.5px] leading-snug text-text3">
        Projections use each manager&apos;s squad as of the GW{p.squads_from_gw} deadline, with the best lineup and captain. Transfers made since
        then aren&apos;t visible.
      </div>
    </main>
  );
}
