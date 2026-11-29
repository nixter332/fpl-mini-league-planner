// Server side only: the week's league preview for /l/[league] and its link image. The Next
// server asks our backend directly (never FPL: CLAUDE.md rule 3). A cold league can take ~20 s
// while rivals' squads load politely, so give up after 25 s and show a plain card instead.

import type { LeaguePreviewResponse } from "./types";

const BACKEND = process.env.BACKEND_URL ?? "http://127.0.0.1:8000";

export async function fetchLeaguePreview(league: string): Promise<LeaguePreviewResponse | null> {
  if (!/^\d{1,9}$/.test(league)) return null;
  try {
    const res = await fetch(`${BACKEND}/api/league-preview?league=${league}`, {
      next: { revalidate: 900 }, // the backend refreshes projections every 10 minutes or so
      signal: AbortSignal.timeout(25_000),
    });
    return res.ok ? ((await res.json()) as LeaguePreviewResponse) : null;
  } catch {
    return null;
  }
}

/** Managers by where the coming gameweek is projected to leave them. */
export const byProjection = (p: LeaguePreviewResponse) =>
  [...p.rows].sort((a, b) => (a.projected_rank ?? 99) - (b.projected_rank ?? 99));

export const shorten = (s: string, n: number) => (s.length > n ? `${s.slice(0, n - 1)}…` : s);
