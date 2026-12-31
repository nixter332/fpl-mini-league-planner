import { reportError, scrubUrl, track } from "./analytics";
import type { AnalysisResponse, BenchBuildResponse, ChipName, ChipReason, ChipsResponse, PlayersResponse, WhatIfMove, WhatIfRequest, WhatIfResponse, WhatIfSwap, ExplainResponse, PlansResponse, WeekResponse, LeagueViewResponse, LeaguePreviewResponse, ReviewResponse, ResolveResponse, RivalsProgress, Strategy, TeamResponse } from "./types";

/** A failed request. `code` is set for errors the screens handle specially ("not_started",
 * "timeout", "network"); `data` is the error body (e.g. `starts_gw` and `deadline` for a new team). */
export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number | null = null,
    readonly code: string | null = null,
    readonly data: Record<string, unknown> = {},
  ) {
    super(message);
  }
}

const TIMEOUT_MS = 90_000; // plans on a cold cache take seconds, not minutes; past this, say so
const UNREACHABLE = "Couldn't reach the planner. Check your connection and try again.";
const SERVER_DOWN = "The planner's server isn't answering right now. Try again in a minute.";
const TOO_SLOW = "The planner is taking too long to answer. It may be busy: try again in a minute.";

const OFFLINE = "You're offline. Reconnect and try again.";

// When the page is closed, reloaded or sent to the background (a phone switching apps), the
// browser cancels its requests and they fail like a dead server. Those aren't our errors, so
// they're not reported: they made most of the "couldn't reach the server" reports.
let hiddenAt = 0;
if (typeof window !== "undefined") {
  const mark = () => {
    if (document.visibilityState === "hidden") hiddenAt = Date.now();
  };
  document.addEventListener("visibilitychange", mark);
  window.addEventListener("pagehide", () => (hiddenAt = Date.now()));
}
const cancelledByBrowser = () =>
  typeof document !== "undefined" && (document.visibilityState === "hidden" || Date.now() - hiddenAt < 3000);

/** Failed requests worth knowing about: server errors, rate limits, timeouts, and requests we built wrong. */
function reportFailure(path: string, status: number | null, detail: string, timedOut = false): void {
  const endpoint = scrubUrl(path);
  if (timedOut) reportError("network", "timed out", { endpoint });
  else if (status === null) reportError("network", "couldn't reach the server", { endpoint });
  else if (status >= 500 || status === 429 || status === 422) reportError("api", detail, { endpoint, status });
}

async function getJSON<T>(path: string): Promise<T> {
  let res: Response;
  const abort = new AbortController();
  const timer = setTimeout(() => abort.abort(), TIMEOUT_MS);
  try {
    res = await fetch(path, { headers: { Accept: "application/json" }, signal: abort.signal });
  } catch {
    const timedOut = abort.signal.aborted;
    const offline = typeof navigator !== "undefined" && navigator.onLine === false;
    if (!offline && (timedOut || !cancelledByBrowser())) reportFailure(path, null, "", timedOut);
    throw new ApiError(timedOut ? TOO_SLOW : offline ? OFFLINE : UNREACHABLE, null, timedOut ? "timeout" : "network");
  } finally {
    clearTimeout(timer);
  }
  if (!res.ok) {
    // A proxy error page (502/504 while the server restarts) isn't JSON: say the server is down.
    let detail = res.status >= 500 ? SERVER_DOWN : "Something went wrong. Try again in a moment.";
    let body: Record<string, unknown> = {};
    try {
      body = (await res.json()) ?? {};
      if (typeof body.detail === "string") detail = body.detail;
    } catch {
      /* not JSON */
    }
    reportFailure(path, res.status, detail);
    throw new ApiError(detail, res.status, typeof body.code === "string" ? body.code : null, body);
  }
  return res.json() as Promise<T>;
}

export const resolveInput = (input: string) =>
  getJSON<ResolveResponse>(`/api/resolve?input=${encodeURIComponent(input)}`);

export const getTeam = (entry: number, league: number | null) =>
  getJSON<TeamResponse>(`/api/team/${entry}${league !== null ? `?league=${league}` : ""}`);

export const getRivals = (entry: number, league: number | null) =>
  getJSON<RivalsProgress>(`/api/rivals?team=${entry}${league !== null ? `&league=${league}` : ""}`);

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

// Leagues whose rivals were loaded recently (team|league -> when). Switching strategy or settings
// then goes straight to the plans: the extra check could wait seconds behind other FPL calls on
// the server (seen Dec 2026), and the plans request loads any missing rival anyway.
const rivalsReady = new Map<string, number>();
const RIVALS_FRESH_MS = 10 * 60_000;

/** Polls until the rivals' squads are loaded (the backend fetches them politely, ~1 a second). */
export async function waitForRivals(
  entry: number,
  league: number | null,
  onProgress: (p: RivalsProgress) => void,
  isLive: () => boolean = () => true,
): Promise<void> {
  const key = `${entry}|${league}`;
  const seen = rivalsReady.get(key);
  if (seen !== undefined && Date.now() - seen < RIVALS_FRESH_MS) return;
  for (;;) {
    const progress = await getRivals(entry, league);
    if (!isLive()) return;
    onProgress(progress);
    if (progress.ready) {
      rivalsReady.set(key, Date.now());
      return;
    }
    await sleep(1000);
  }
}

export interface PlanParams {
  team: number;
  league: number | null;
  strategy: Strategy;
  horizon: number;
  hits: number;
  wildcard: number | null; // the GW you chose to play it in
  freehit: number | null;
  bboost: number | null; // a chosen Bench Boost week: the plan builds the bench for it
  tcap: number | null;
  chips: boolean; // let the planner play Bench Boost / Triple Captain
}

/** Chips the user can choose a week for, as PlanParams keys (also the API's query names). */
export const CHOSEN_CHIPS = ["wildcard", "freehit", "bboost", "tcap"] as const;
export type ChosenChip = (typeof CHOSEN_CHIPS)[number];
export const CHOSEN_CHIP_NAME: Record<ChosenChip, ChipName> = { wildcard: "wildcard", freehit: "freehit", bboost: "bboost", tcap: "3xc" };
export const NO_CHOSEN_CHIPS: Pick<PlanParams, ChosenChip> = { wildcard: null, freehit: null, bboost: null, tcap: null };

const gwParam = (v: string | null) => (v && Number(v) > 0 ? Number(v) : null);

export function readPlanParams(search: URLSearchParams): PlanParams {
  const league = search.get("league");
  const strategy = search.get("strategy");
  return {
    team: Number(search.get("team")),
    league: league === null ? null : Number(league),
    strategy: strategy === "balanced" || strategy === "risky" ? strategy : "protect",
    horizon: Math.min(5, Math.max(1, Number(search.get("horizon") ?? 4) || 4)),
    hits: Math.min(4, Math.max(0, Number(search.get("hits") ?? 0) || 0)),
    wildcard: gwParam(search.get("wildcard")),
    freehit: gwParam(search.get("freehit")),
    bboost: gwParam(search.get("bboost")),
    tcap: gwParam(search.get("tcap")),
    // Off unless asked for: picking Bench Boost / Triple Captain weeks by projection didn't beat a
    // random week in the backtest (docs/chip-planner.md), so plans don't spend chips by default.
    chips: search.get("chips") === "1",
  };
}

function setChosenChips(q: URLSearchParams, p: PlanParams): void {
  for (const k of CHOSEN_CHIPS) {
    const gw = p[k];
    if (gw !== null) q.set(k, String(gw));
  }
}

/** Query for the backend API. */
export function planQuery(p: PlanParams): string {
  const q = new URLSearchParams({ team: String(p.team), strategy: p.strategy, horizon: String(p.horizon), max_hits: String(p.hits) });
  if (p.league !== null) q.set("league", String(p.league));
  setChosenChips(q, p);
  q.set("chips", p.chips ? "true" : "false");
  return q.toString();
}

/** Query for the plans page URL (shareable). */
export function pageQuery(p: PlanParams): string {
  const q = new URLSearchParams({ team: String(p.team), strategy: p.strategy, horizon: String(p.horizon), hits: String(p.hits) });
  if (p.league !== null) q.set("league", String(p.league));
  setChosenChips(q, p);
  if (p.chips) q.set("chips", "1");
  return q.toString();
}

// Plan sets are cached for the session so the detail screen, going back, and switching back to
// a strategy already seen are instant.
const planCache = new Map<string, Promise<PlansResponse>>();

export function getPlans(p: PlanParams): Promise<PlansResponse> {
  const key = planQuery(p);
  let pending = planCache.get(key);
  if (!pending) {
    pending = getJSON<PlansResponse>(`/api/plans?${key}`);
    pending.catch(() => planCache.delete(key));
    planCache.set(key, pending);
  }
  return pending;
}

/** Plans with one thing changed, for questions about a plan: a player kept or ruled out. */
export function askPlans(p: PlanParams, extra: { keep?: number[]; ban?: number[] } = {}): Promise<PlansResponse> {
  let key = planQuery(p);
  if (extra.keep?.length) key += `&keep=${extra.keep.join(",")}`;
  if (extra.ban?.length) key += `&ban=${extra.ban.join(",")}`;
  let pending = planCache.get(key);
  if (!pending) {
    pending = getJSON<PlansResponse>(`/api/plans?${key}`);
    pending.catch(() => planCache.delete(key));
    planCache.set(key, pending);
  }
  return pending;
}

const leagueQuery = (team: number, league: number | null) => `team=${team}${league !== null ? `&league=${league}` : ""}`;

export const getLeagueView = (team: number, league: number | null) => getJSON<LeagueViewResponse>(`/api/league?${leagueQuery(team, league)}`);
export const getLeaguePreview = (league: number) => getJSON<LeaguePreviewResponse>(`/api/league-preview?league=${league}`);

export const getReview = (team: number, league: number | null) => getJSON<ReviewResponse>(`/api/review?${leagueQuery(team, league)}`);

export const getWeek = (team: number, league: number | null) =>
  getJSON<WeekResponse>(`/api/week?team=${team}${league !== null ? `&league=${league}` : ""}`);

// The chip planner is shared by the Chips page and the team page's deadline checklist.
const chipsCache = new Map<string, Promise<ChipsResponse>>();

export function getChips(team: number, league: number | null): Promise<ChipsResponse> {
  const key = leagueQuery(team, league);
  let pending = chipsCache.get(key);
  if (!pending) {
    pending = getJSON<ChipsResponse>(`/api/chips?${key}`);
    pending.catch(() => chipsCache.delete(key));
    chipsCache.set(key, pending);
  }
  return pending;
}

/** A Bench Boost in `gw` with the bench built for it (a plan run on the server, so cached here). */
const benchCache = new Map<string, Promise<BenchBuildResponse>>();

export function getBenchBuild(team: number, league: number | null, strategy: Strategy, gw: number): Promise<BenchBuildResponse> {
  const key = `${leagueQuery(team, league)}&strategy=${strategy}&gw=${gw}`;
  let pending = benchCache.get(key);
  if (!pending) {
    pending = getJSON<BenchBuildResponse>(`/api/chips/bench?${key}`);
    pending.catch(() => benchCache.delete(key));
    benchCache.set(key, pending);
  }
  return pending;
}

/** Claude's reason for one chip's best week; "unavailable" on any failure. */
export function getChipReason(team: number, league: number | null, chip: ChipName): Promise<ChipReason> {
  return getJSON<ChipReason>(`/api/chips/explain?${leagueQuery(team, league)}&chip=${chip}`).catch(() => ({
    chip, status: "unavailable" as const, why: null, watch_out: null,
  }));
}

// Claude-written reasons, one request per plan so each card fills in as soon as it's ready.
// Failures resolve to "unavailable": a missing reason never breaks the page.
const explainCache = new Map<string, Promise<ExplainResponse>>();

export function getExplanation(p: PlanParams, rank: number): Promise<ExplainResponse> {
  const key = `${planQuery(p)}&rank=${rank}`;
  let pending = explainCache.get(key);
  if (!pending) {
    pending = getJSON<ExplainResponse>(`/api/explain?${key}`).catch(() => {
      explainCache.delete(key);
      return { rank, status: "unavailable" as const, why: null, watch_out: null };
    });
    explainCache.set(key, pending);
  }
  return pending;
}

export interface FeedbackContext {
  page: string;
  strategy?: string;
  horizon?: number;
  rank?: number;
  gw?: number;
}

/** Anonymous feedback: logged by the backend and, if tracking is on, sent to PostHog. */
export async function sendFeedback(body: { kind: "plan" | "general"; useful: boolean | null; text: string; context: FeedbackContext }): Promise<void> {
  // The note goes to PostHog too, where it's kept (Render's logs expire). It's text the user chose
  // to write; no team ID is attached.
  track("feedback_sent", {
    kind: body.kind, useful: body.useful, text: body.text.trim().slice(0, 1000) || null, page: body.context.page,
    strategy: body.context.strategy ?? null, rank: body.context.rank ?? null,
  });
  const res = await fetch("/api/feedback", {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new ApiError("Couldn't send feedback.");
}

// ---- phase 8 ----
const analysisCache = new Map<string, Promise<AnalysisResponse>>();

export function getAnalysis(team: number, league: number | null, strategy: Strategy, horizon = 4): Promise<AnalysisResponse> {
  const q = new URLSearchParams({ team: String(team), strategy, horizon: String(horizon) });
  if (league !== null) q.set("league", String(league));
  const key = q.toString();
  let pending = analysisCache.get(key);
  if (!pending) {
    pending = getJSON<AnalysisResponse>(`/api/analysis?${key}`);
    pending.catch(() => analysisCache.delete(key));
    analysisCache.set(key, pending);
  }
  return pending;
}

const playersCache = new Map<string, Promise<PlayersResponse>>();

/** Every player with projections (for the what-if search); fetched once per session. */
export function getAllPlayers(team: number, league: number | null): Promise<PlayersResponse> {
  const key = `${team}:${league}`;
  let pending = playersCache.get(key);
  if (!pending) {
    pending = getJSON<PlayersResponse>(`/api/players?team=${team}${league !== null ? `&league=${league}` : ""}`);
    pending.catch(() => playersCache.delete(key));
    playersCache.set(key, pending);
  }
  return pending;
}

export async function postWhatIf(body: WhatIfRequest): Promise<WhatIfResponse> {
  let res: Response;
  try {
    res = await fetch("/api/what-if", {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify(body),
    });
  } catch {
    if (!cancelledByBrowser()) reportFailure("/api/what-if", null, "");
    throw new ApiError(UNREACHABLE, null, "network");
  }
  if (!res.ok) {
    let detail = "Couldn't score that plan. Try again.";
    try {
      const b = await res.json();
      if (typeof b?.detail === "string") detail = b.detail;
    } catch {
      /* not JSON */
    }
    reportFailure("/api/what-if", res.status, detail);
    throw new ApiError(detail);
  }
  return res.json() as Promise<WhatIfResponse>;
}

/** What-if moves, captains and chips in the page address, so a what-if can be bookmarked or shared. */
export function encodeWhatIf(moves: WhatIfMove[], captains: Record<number, number>, chips: Record<number, string>, swaps: WhatIfSwap[] = []): string {
  const q = new URLSearchParams();
  if (moves.length) q.set("m", moves.map((m) => `${m.gw}.${m.out}.${m.into}`).join(","));
  if (swaps.length) q.set("s", swaps.map((s) => `${s.gw}.${s.bench}.${s.start}`).join(","));
  const caps = Object.entries(captains);
  if (caps.length) q.set("c", caps.map(([g, p]) => `${g}.${p}`).join(","));
  const ch = Object.entries(chips);
  if (ch.length) q.set("x", ch.map(([g, c]) => `${g}.${c}`).join(","));
  return q.toString();
}

export function decodeWhatIf(search: URLSearchParams): { moves: WhatIfMove[]; captains: Record<number, number>; chips: Record<number, ChipName>; swaps: WhatIfSwap[] } {
  const nums = (s: string) => s.split(".").map(Number);
  const moves = (search.get("m") ?? "").split(",").filter(Boolean).map(nums)
    .filter((a) => a.length === 3 && a.every((n) => Number.isInteger(n) && n > 0)).map(([gw, out, into]) => ({ gw, out, into }));
  const captains: Record<number, number> = {};
  for (const part of (search.get("c") ?? "").split(",").filter(Boolean)) {
    const [g, p] = nums(part);
    if (g > 0 && p > 0) captains[g] = p;
  }
  const chips: Record<number, ChipName> = {};
  for (const part of (search.get("x") ?? "").split(",").filter(Boolean)) {
    const [g, c] = part.split(".");
    if (Number(g) > 0 && ["wildcard", "freehit", "bboost", "3xc"].includes(c)) chips[Number(g)] = c as ChipName;
  }
  const swaps = (search.get("s") ?? "").split(",").filter(Boolean).map(nums)
    .filter((a) => a.length === 3 && a.every((n) => Number.isInteger(n) && n > 0)).map(([gw, bench, start]) => ({ gw, bench, start }));
  return { moves, captains, chips, swaps };
}

export interface ReplacementReason { player: number; status: "ok" | "unavailable" | "paused" | "off"; why: string | null; watch_out: string | null }
const reasonCache = new Map<string, Promise<ReplacementReason>>();

/** Claude's reason for the top replacement of one squad player (cached for the session). */
export function getReplacementReason(team: number, league: number | null, strategy: Strategy, player: number): Promise<ReplacementReason> {
  const q = new URLSearchParams({ team: String(team), strategy, player: String(player), horizon: "4" });
  if (league !== null) q.set("league", String(league));
  const key = q.toString();
  let pending = reasonCache.get(key);
  if (!pending) {
    pending = getJSON<ReplacementReason>(`/api/analysis/explain?${key}`).catch(() => {
      reasonCache.delete(key);
      return { player, status: "unavailable" as const, why: null, watch_out: null };
    });
    reasonCache.set(key, pending);
  }
  return pending;
}
