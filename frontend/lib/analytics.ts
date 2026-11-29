// Anonymous usage tracking with PostHog (phase 6). Off unless NEXT_PUBLIC_POSTHOG_KEY is set.
//
// Privacy: no names, no team or league IDs. Page addresses contain team IDs (/team/5179483,
// ?team=...), so every URL-like property is scrubbed before it's sent: long numbers become
// ":id" and query strings are dropped. Nobody is identified; PostHog's random ID is per browser.
// The PostHog project key is meant to be public (it can only send events), so it's fine here.

import posthog, { type CaptureResult } from "posthog-js";
import { inAppBrowser } from "./inapp";

const KEY = process.env.NEXT_PUBLIC_POSTHOG_KEY;
const HOST = process.env.NEXT_PUBLIC_POSTHOG_HOST ?? "https://us.i.posthog.com";
// Events go to our own /rly path, which next.config.ts forwards to HOST (ad blockers block
// posthog.com). ui_host keeps PostHog's own links pointing at the right region.
const RELAY = "/rly";
const UI_HOST = HOST.includes("://eu.") ? "https://eu.posthog.com" : "https://us.posthog.com";

let started = false;

/** "/team/5179483?league=1883627" -> "/team/:id" (also for full URLs). */
export function scrubUrl(value: string): string {
  const bare = value.split(/[?#]/)[0];
  const origin = bare.match(/^[a-z]+:\/\/[^/]+/i)?.[0] ?? ""; // keep the site's own address as is
  return origin + bare.slice(origin.length).replace(/\d{3,}/g, ":id");
}

function scrub(event: CaptureResult | null): CaptureResult | null {
  if (!event) return event;
  for (const bag of [event.properties, event.$set, event.$set_once]) {
    if (!bag) continue;
    for (const [k, v] of Object.entries(bag)) {
      if (typeof v === "string" && /url|pathname|referrer|href/i.test(k)) bag[k] = scrubUrl(v);
    }
  }
  return event;
}

export function startAnalytics(): void {
  if (started || !KEY || typeof window === "undefined") return;
  posthog.init(KEY, {
    api_host: RELAY,
    ui_host: UI_HOST,
    autocapture: false, // only the events we choose
    capture_pageview: false, // sent by <Analytics /> with a scrubbed address
    capture_pageleave: false,
    disable_session_recording: true,
    person_profiles: "identified_only", // we never identify anyone
    before_send: scrub,
    disable_compression: true, // small payloads; keeps what we send inspectable
    request_batching: false, // a handful of events per visit: send each as it happens
    advanced_disable_flags: true, // no feature flags, so no flag lookups
    disable_surveys: true,
    disable_external_dependency_loading: true, // never load extra PostHog scripts
    debug: process.env.NEXT_PUBLIC_POSTHOG_DEBUG === "1",
    // Debug builds only: PostHog drops events from headless browsers (bots), which includes the
    // privacy test. Real visitors are never affected.
    opt_out_useragent_filter: process.env.NEXT_PUBLIC_POSTHOG_DEBUG === "1",
  });
  // Tag every event, so this app can share a PostHog project with others and still be filtered,
  // and with which app's built-in browser it's in (LinkedIn, WhatsApp...), if any.
  posthog.register({ app: "fpl-mini-league-planner", in_app: inAppBrowser(navigator.userAgent) ?? "none" });
  // Where this visit came from: ?utm_source=linkedin on a posted link, or ?ref=plan on a shared
  // plan. Kept for this visit only; page addresses are still sent without their query.
  const query = new URLSearchParams(window.location.search);
  const ref = query.get("ref");
  const source = query.get("utm_source") ?? (ref ? `share-${ref}` : null);
  if (source) posthog.register_for_session({ source: scrubText(source).slice(0, 40) });
  started = true;
}

/** The gameweek being planned, on every later event: lets us see who comes back the next week. */
export function setGameweek(gw: number): void {
  if (!started) return;
  try {
    posthog.register({ gw });
  } catch {
    /* tracking must never break the app */
  }
}

/** Tie later events to a signed-in person (optional Google sign-in). */
export function identify(id: string, props: Record<string, string | null>): void {
  if (!started) return;
  try {
    posthog.identify(id, props);
  } catch {
    /* tracking must never break the app */
  }
}

/** Back to an anonymous ID after signing out. */
export function resetIdentity(): void {
  if (!started) return;
  try {
    posthog.reset();
  } catch {
    /* ignore */
  }
}

/** Anything ID-like (3+ digits) removed, and kept short, before free text is sent. */
export function scrubText(s: string): string {
  return s.replace(/\d{3,}/g, ":id").slice(0, 200);
}

let errorsSent = 0;

/** Report something that broke (a crash, a failed request), with no IDs. A few per visit at most. */
export function reportError(kind: "api" | "network" | "crash", message: string, extra: Record<string, string | number | null> = {}): void {
  if (!started || errorsSent >= 20) return;
  errorsSent += 1;
  track("app_error", { kind, message: scrubText(message || "unknown"), ...extra });
}

/** Record an event; does nothing when tracking is off. */
export function track(event: string, props?: Record<string, string | number | boolean | null>): void {
  if (!started) return;
  try {
    posthog.capture(event, props);
  } catch (e) {
    if (process.env.NEXT_PUBLIC_POSTHOG_DEBUG === "1") console.log("[track] failed", String(e));
  }
}
