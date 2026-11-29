import type { NextConfig } from "next";

// The browser only ever talks to this app; /api/* is proxied to the FastAPI backend,
// which is the only thing that calls FPL (CLAUDE.md rule 3). The proxy is a *fallback*, so
// the app's own routes (Google sign-in at /api/auth/*) are matched first.
const backend = process.env.BACKEND_URL ?? "http://127.0.0.1:8000";

// Usage stats go to PostHog through our own address (/rly), because ad blockers block
// *.posthog.com and would leave many visitors uncounted. The path avoids words block lists use.
const posthog = process.env.NEXT_PUBLIC_POSTHOG_HOST ?? "https://us.i.posthog.com";
const posthogAssets = posthog.replace("://eu.i.", "://eu-assets.i.").replace("://us.i.", "://us-assets.i.");

const config: NextConfig = {
  async rewrites() {
    return {
      beforeFiles: [
        { source: "/rly/static/:path*", destination: `${posthogAssets}/static/:path*` },
        { source: "/rly/:path*", destination: `${posthog}/:path*` },
      ],
      afterFiles: [],
      fallback: [{ source: "/api/:path*", destination: `${backend}/api/:path*` }],
    };
  },
  skipTrailingSlashRedirect: true, // PostHog's endpoints end in "/"; don't redirect them
  experimental: {
    // Plans can take several seconds on a cold cache (rivals' squads are fetched politely).
    proxyTimeout: 120_000,
  },
};

export default config;
