// Mirrors backend/app/api/schemas.py. Prices are ints in tenths of a million.

export type Strategy = "protect" | "balanced" | "risky";
export type Position = "GKP" | "DEF" | "MID" | "FWD";

export interface Kit { body: string; sleeve: string; trim: string }
export interface Club { id: number; short_name: string; name: string; kit: Kit }

export interface Member { entry: number; player_name: string; entry_name: string; rank: number; total: number }
export interface ResolveResponse {
  type: "team" | "league" | "choice"; // choice: a number that is both a team and a league
  id: number;
  team_name: string | null;
  manager_name: string | null;
  league_name: string | null;
  members: Member[];
  more_members: boolean;
}

export interface Gameweek { id: number; name: string; deadline: string }
export interface PlayerGw { gw: number; fixture: string; xpts: number; difficulty?: number[] }
export interface Player {
  id: number;
  name: string;
  position: Position;
  club: string;
  price: number;
  price_change?: number; // this gameweek's price change in tenths (+1 = rose £0.1m)
  sell_price: number | null;
  status: string;
  news: string;
  doubtful: boolean;
  rivals_owned: number;
  rivals_captained: number;
  top_owned?: number | null; // share of the top 1k managers who own him (null: none saved yet)
  gws: PlayerGw[];
}

export interface LineupGw {
  gw: number;
  starting: number[];
  bench: number[];
  captain: number;
  vice: number;
  xpts: number;
  rivals_avg: number | null;
  edge: number | null;
}

export interface LeagueInfo { id: number; name: string; size: number | null }
export interface Standing {
  league: LeagueInfo;
  rank: number | null;
  total: number | null;
  leader_name: string | null;
  leader_entry_name: string | null;
  gap_to_first: number | null;
  n_rivals: number;
}

export interface RivalsProgress {
  league_id: number;
  loaded: number;
  total: number;
  ready: boolean;
}

export interface TeamResponse {
  entry: number;
  team_name: string;
  manager_name: string;
  picks_gw: number;
  free_transfers: number;
  bank: number;
  leagues: LeagueInfo[];
  standing: Standing | null;
  rivals: RivalsProgress | null; // null = no league; ready false = still loading in the background
  gameweeks: Gameweek[];
  lineups: LineupGw[];
  squad: number[];
  players: Record<string, Player>;
  clubs: Record<string, Club>;
  facts: string[];
  chips_left: ChipLeft[];
}

export interface Move { player_out: number; player_in: number; out_price: number; in_price: number }
export type ChipName = "wildcard" | "freehit" | "bboost" | "3xc";
export interface ChipLeft { name: ChipName; label: string; start: number; stop: number }

// ---- chip planner (phase 7) ----
export interface ChipSquad {
  starting: number[];
  bench: number[]; // backup keeper first
  captain: number;
  vice: number;
  xpts: number; // XI + captain
  cost: number | null; // Free Hit: what the squad costs
  budget: number | null; // Free Hit: your squad's selling value plus the bank
}
export interface ChipWeek {
  gw: number;
  xpts: number; // what the chip is projected to add that week
  players: number[]; // Bench Boost: the bench; Triple Captain: the captain; Free Hit: players in
  blanks: string[]; // clubs with no match
  doubles: string[]; // clubs playing twice
  squad: ChipSquad | null; // Free Hit: its one-week squad; otherwise your squad now
}
export interface BenchBuildResponse {
  gw: number;
  strategy: Strategy;
  horizon: number;
  weeks: { gw: number; moves: Move[]; hits: number }[]; // transfers up to the boost week
  squad: ChipSquad;
  boost_xpts: number;
  boost_now_xpts: number;
  plan_gain: number;
  players: Record<number, Player>;
  clubs: Record<string, Club>;
}
export interface ChipOutlook {
  name: ChipName;
  label: string;
  start: number;
  stop: number;
  ranked: boolean; // false: a Wildcard (never ranked)
  advised: boolean; // the timing passed the backtest, so the page may say play / hold
  weeks: ChipWeek[];
  best_gw: number | null;
  play_now: boolean;
  close: number[];
  lines: string[];
  plan_link: number | null; // a week Plans can build around
}
export interface ChipsResponse {
  entry: number;
  gws: number[];
  gameweeks: Gameweek[]; // deadlines of the ranked weeks
  deadline: string | null;
  chips: ChipOutlook[];
  later: ChipLeft[];
  fixture_note: string;
  players: Record<number, Player>;
  clubs: Record<string, Club>;
  facts: string[];
}
export interface ChipReason { chip: ChipName; status: "ok" | "unavailable" | "paused" | "off"; why: string | null; watch_out: string | null }
export interface PlanGw {
  gw: number;
  moves: Move[];
  hits: number;
  free_transfers: number;
  bank: number;
  captain: number;
  vice: number;
  chip: ChipName | null;
  chip_xpts: number | null;
}
export interface Threat { player: number; rivals_starting: number; xpts: number }
export interface HeadToHead {
  opponent_name: string;
  opponent_entry_name: string;
  opponent_rank: number;
  points_gap: number;
  you_xpts: number;
  them_xpts: number;
  shared_players: number;
  your_differentials: number[];
  their_differentials: number[];
  their_captain: number;
}
export interface Plan {
  rank: number;
  tag: "free" | "hit" | "roll";
  is_roll: boolean;
  proven_optimal: boolean;
  hits: number;
  xpts: number;
  xpts_gain: number;
  chip_xpts: number;
  differential_gain: number;
  summary: string;
  gameweeks: PlanGw[];
  before: LineupGw;
  after: LineupGw;
  threats: Threat[];
  head_to_head: HeadToHead | null;
}
export interface PlansResponse {
  entry: number;
  strategy: Strategy;
  horizon: number;
  max_hits: number;
  chips_left: ChipLeft[];
  wildcard_gw: number | null;
  freehit_gw: number | null;
  bboost_gw?: number | null;
  tcap_gw?: number | null;
  auto_chips: boolean;
  gws: number[];
  deadline?: string | null; // the first planned GW's deadline
  free_transfers: number;
  bank: number;
  standing: Standing | null;
  captain_note: string;
  plans: Plan[];
  players: Record<string, Player>;
  clubs: Record<string, Club>;
  facts: string[];
  seconds: number;
}

export interface ExplainResponse {
  rank: number;
  status: "ok" | "unavailable" | "paused" | "off";
  why: string | null;
  watch_out: string | null;
}

// ---- phase 8: analysis and what-if ----
export interface ReplacementOut { player: number; gain: number; weighted_gain: number }
export interface SpotOut { player: number; level: "red" | "amber" | "ok"; reason: "unavailable" | "upgrade" | null; gap: number; replacements: ReplacementOut[] }
export interface AnalysisResponse { entry: number; strategy: Strategy; gws: number[]; bank: number; spots: SpotOut[]; players: Record<string, Player>; clubs: Record<string, Club> }
export interface WhatIfMove { gw: number; out: number; into: number }
export interface WhatIfSwap { gw: number; bench: number; start: number }
export interface WhatIfRequest { team: number; league: number | null; strategy: Strategy; horizon: number; moves: WhatIfMove[]; captains: Record<number, number>; chips: Record<number, ChipName>; swaps: WhatIfSwap[] }
export interface WhatIfWeek {
  gw: number; moves: Move[]; hits: number; free_transfers: number; bank: number; chip: ChipName | null;
  squad: number[]; starting: number[]; bench: number[]; captain: number; vice: number; xpts: number;
  best_xi_xpts: number; own_lineup: boolean;
}
export interface WhatIfResponse {
  entry: number; gws: number[]; weeks: WhatIfWeek[]; xpts: number; no_transfers_xpts: number; xpts_gain: number;
  free_transfers_after: number; problems: { gw: number | null; message: string }[]; chips_left: ChipLeft[];
}
export interface WeekFlag { player: number; mine: boolean; rivals_owned: number; chance: number | null; news: string; yellow_cards: number; ban_at: number | null }
export interface TickerRow { club: string; name: string; gws: { gw: number; fixture: string; difficulty: number[] }[]; avg_difficulty: number }
export interface LeagueRow {
  entry: number; name: string; entry_name: string; is_me: boolean; rank: number | null; total: number | null;
  xpts: number | null; projected_total: number | null; projected_rank: number | null; captain: number | null;
  differentials: number[]; my_differentials: number[]; shared: number | null;
}
// The week's league preview (/api/league-preview), shared as /l/[league].
export interface PreviewRow { name: string; entry_name: string; rank: number; total: number; xpts: number; projected_total: number; projected_rank: number | null }
export interface LeaguePreviewResponse {
  gw: number;
  deadline: string;
  squads_from_gw: number;
  league: LeagueInfo;
  more_members: boolean;
  rows: PreviewRow[];
  captains: { player: string; managers: number }[];
  differential: { player: string; club: string; owner: string; xpts: number } | null;
}
export interface LeagueViewResponse { gw: number; league: LeagueInfo | null; ready: boolean; rows: LeagueRow[]; players: Record<string, Player>; clubs: Record<string, Club> }
export interface ReviewPlayer { player: number; points: number; projected: number }
export interface ReviewResponse {
  gw: number | null; available: boolean; message: string; points: number; hit_cost: number; projected: number;
  captain: ReviewPlayer | null; best_captain: ReviewPlayer | null; over: ReviewPlayer[]; under: ReviewPlayer[];
  rivals: { name: string; entry_name: string; points: number; swing: number }[];
  players: Record<string, Player>;
}
export interface CaptainOption { player: number; xpts: number; rivals_captained: number; rivals_owned: number }
export interface WeekResponse {
  gw: number;
  deadline: string;
  last_gw: number | null;
  n_rivals: number;
  rivals_ready: boolean;
  top_in: { player: number; count: number }[];
  top_out: { player: number; count: number }[];
  flags: WeekFlag[];
  captains: CaptainOption[];
  ticker: TickerRow[];
  dream_team: { player: number; points: number; mine: boolean; rivals_owned: number }[];
  template: TemplateOut | null; // the top managers' squads; null until the weekly file exists
  news: NewsOut | null; // headlines with links; null when the server has no news feed
  players: Record<string, Player>;
  clubs: Record<string, Club>;
}
export interface TemplatePlayer { player: number; own: number; start: number; captain: number; mine: boolean }
export interface NewsItem { title: string; url: string; source: string; published: string; players: number[]; clubs: string[]; availability: boolean }
export interface NewsOut { sources: string[]; yours: NewsItem[]; availability: NewsItem[] }
export interface TemplateOut {
  gw: number;
  n: number;
  source: string;
  most_owned: TemplatePlayer[];
  captains: TemplatePlayer[];
  you_lack: TemplatePlayer[];
  your_differentials: TemplatePlayer[];
  overlap: number;
}
export interface PlayersResponse { gws: number[]; players: Record<string, Player>; clubs: Record<string, Club> }
