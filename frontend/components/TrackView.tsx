"use client";

import { useEffect } from "react";
import { track } from "@/lib/analytics";

/** Sends one event when a server-rendered page is seen (no IDs: pass only safe properties). */
export function TrackView({ event, props }: { event: string; props?: Record<string, string | number | boolean | null> }) {
  useEffect(() => {
    track(event, props);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  return null;
}
