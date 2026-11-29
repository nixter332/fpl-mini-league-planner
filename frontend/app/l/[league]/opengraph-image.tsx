import { readFile } from "node:fs/promises";
import { join } from "node:path";
import { ImageResponse } from "next/og";
import { byProjection, fetchLeaguePreview, shorten } from "@/lib/preview-server";

// The card WhatsApp and others show for a shared league preview: the projected top of the
// league after the coming gameweek, the captains and the differential.
export const alt = "This week's league preview from Mini-League Planner";
export const size = { width: 1200, height: 630 };
export const contentType = "image/png";
export const revalidate = 900;

const BG = "#0B0F14";
const SURFACE = "#151B23";
const BORDER = "#2A3441";
const TEXT = "#F1F5F9";
const TEXT2 = "#B4BECB";
const ACCENT = "#5B3DF5";
const GOOD = "#4ADE80";
const BAD = "#FB923C";

export default async function Image({ params }: { params: Promise<{ league: string }> }) {
  const { league } = await params;
  const [p, font] = await Promise.all([
    fetchLeaguePreview(league),
    readFile(join(process.cwd(), "assets/fonts/SpaceGrotesk-Bold.woff")),
  ]);
  const fonts = [{ name: "Space Grotesk", data: font, weight: 700 as const, style: "normal" as const }];

  if (!p) {
    return new ImageResponse(
      (
        <div style={{ display: "flex", flexDirection: "column", justifyContent: "center", width: "100%", height: "100%", background: BG, padding: 80, gap: 24 }}>
          <div style={{ color: TEXT, fontSize: 72, fontWeight: 700 }}>{"This week's league preview"}</div>
          <div style={{ color: TEXT2, fontSize: 34 }}>Projections for every manager, and transfer plans built against your rivals.</div>
          <div style={{ color: ACCENT, fontSize: 30, fontWeight: 700 }}>Mini-League Planner</div>
        </div>
      ),
      { ...size, fonts },
    );
  }

  const rows = byProjection(p).slice(0, 5);
  const notes = [
    p.captains.length ? `Captains: ${p.captains.map((c) => `${shorten(c.player, 14)} ×${c.managers}`).join(", ")}` : null,
    p.differential ? `Only ${shorten(p.differential.owner, 18)} has ${shorten(p.differential.player, 16)}` : null,
  ].filter(Boolean) as string[];

  return new ImageResponse(
    (
      <div style={{ display: "flex", flexDirection: "column", width: "100%", height: "100%", background: BG, padding: "48px 64px", gap: 22 }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-end" }}>
          <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
            <div style={{ color: TEXT, fontSize: 56, fontWeight: 700, letterSpacing: -1 }}>{`GW${p.gw} preview`}</div>
            <div style={{ color: TEXT2, fontSize: 32, fontWeight: 700 }}>{shorten(p.league.name, 34)}</div>
          </div>
          <div style={{ color: TEXT2, fontSize: 24 }}>{`Projected after GW${p.gw}`}</div>
        </div>
        <div style={{ display: "flex", flexDirection: "column", background: SURFACE, border: `2px solid ${BORDER}`, borderRadius: 24, padding: "10px 28px" }}>
          {rows.map((r, i) => {
            const move = r.projected_rank !== null ? r.rank - r.projected_rank : 0;
            return (
              <div
                key={i}
                style={{
                  display: "flex", alignItems: "center", gap: 22, padding: "11px 0",
                  borderTop: i === 0 ? "none" : `2px solid ${BORDER}`,
                }}
              >
                <div style={{ color: i === 0 ? GOOD : TEXT, fontSize: 32, fontWeight: 700, width: 70 }}>{`${r.projected_rank ?? r.rank}.`}</div>
                <div style={{ display: "flex", flex: 1, color: TEXT, fontSize: 32, fontWeight: 700 }}>{shorten(r.name, 26)}</div>
                <div style={{ display: "flex", width: 90, color: move > 0 ? GOOD : move < 0 ? BAD : TEXT2, fontSize: 26, fontWeight: 700 }}>
                  {move > 0 ? `▲${move}` : move < 0 ? `▼${-move}` : "–"}
                </div>
                <div style={{ display: "flex", width: 150, justifyContent: "flex-end", color: TEXT, fontSize: 30, fontWeight: 700 }}>{`${r.xpts.toFixed(1)} xPts`}</div>
              </div>
            );
          })}
        </div>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginTop: "auto" }}>
          <div style={{ display: "flex", flexDirection: "column", gap: 6, color: TEXT2, fontSize: 24 }}>
            {notes.map((n) => (
              <div key={n}>{n}</div>
            ))}
          </div>
          <div style={{ color: "#FFFFFF", background: ACCENT, borderRadius: 14, padding: "12px 22px", fontSize: 24, fontWeight: 700 }}>Mini-League Planner</div>
        </div>
      </div>
    ),
    { ...size, fonts },
  );
}
