"use client";

import { useEffect, useState } from "react";
import { getLeaguePreview } from "@/lib/api";
import { track } from "@/lib/analytics";

/** "Share this week's preview": a link to /l/[league] for the league's group chat, whose link
 * preview shows the projected table. The preview is loaded when the button appears, so the
 * chat app's link preview (fetched when the link is pasted) finds it ready. */
export function SharePreview({ leagueId, leagueName, className = "" }: { leagueId: number; leagueName: string; className?: string }) {
  const [gw, setGw] = useState<number | null>(null);
  const [copied, setCopied] = useState(false);
  useEffect(() => {
    getLeaguePreview(leagueId).then((p) => setGw(p.gw)).catch(() => {});
  }, [leagueId]);

  const share = async () => {
    const url = `${window.location.origin}/l/${leagueId}`;
    const text = `${gw ? `GW${gw}` : "This week's"} preview for ${leagueName}: who's projected to top the week? See it, and plan your transfers against us:`;
    if (typeof navigator.share === "function") {
      try {
        await navigator.share({ text, url });
        track("league_preview_shared", { method: "share" });
      } catch {
        /* closed the share sheet */
      }
      return;
    }
    try {
      await navigator.clipboard.writeText(`${text} ${url}`);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
      track("league_preview_shared", { method: "copy" });
    } catch {
      /* clipboard blocked */
    }
  };

  return (
    <button type="button" onClick={share} data-testid="share-preview" className={`text-[13px] font-semibold text-link ${className}`}>
      {copied ? "Preview link copied ✓" : "Share this week's preview"}
    </button>
  );
}
