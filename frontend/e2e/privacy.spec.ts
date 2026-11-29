import { expect, test } from "@playwright/test";

// Privacy check for tracking: nothing sent to PostHog contains a team or league ID.
// Build with a dummy key first, then run it (PostHog requests are intercepted, never sent):
//   NEXT_PUBLIC_POSTHOG_KEY=phc_dummy NEXT_PUBLIC_POSTHOG_DEBUG=1 npm run build
//   E2E_PRIVACY=1 npx playwright test e2e/privacy.spec.ts
// (The debug build lets events through from the headless test browser, which PostHog treats as a bot.)
test("PostHog events carry no team or league IDs", async ({ page }) => {
  test.skip(!process.env.E2E_PRIVACY, "needs a build with NEXT_PUBLIC_POSTHOG_KEY set; see the comment above");
  test.setTimeout(240_000);
  const bodies: string[] = [];
  page.on("console", (m) => process.env.E2E_PRIVACY_DEBUG && console.log("console:", m.text().slice(0, 300)));
  // Events go to our own /rly relay (next.config.ts forwards it to PostHog), or straight to PostHog.
  const tracking = /\/rly\/|posthog\.com/;
  page.on("request", (r) => process.env.E2E_PRIVACY_DEBUG && tracking.test(r.url()) && console.log("request:", r.method(), r.url()));
  await page.route(tracking, async (route) => {
    const req = route.request();
    const raw = req.postData();
    if (raw) {
      // posthog-js may send JSON, a base64 "data=" form field, or base64 JSON: decode all of them.
      let text = raw;
      const form = raw.match(/^data=(.*)$/s);
      const b64 = form ? decodeURIComponent(form[1]) : raw;
      if (!raw.trimStart().startsWith("{") && !raw.trimStart().startsWith("[")) {
        try {
          text = Buffer.from(b64, "base64").toString("utf8");
        } catch {
          /* keep raw */
        }
      }
      bodies.push(`${req.url()}
${text}`);
    }
    await route.fulfill({ status: 200, contentType: "application/json", body: "{}" });
  });
  await page.goto("/team/5179483?league=1883627");
  await expect(page.getByTestId("pitch-player").first()).toBeVisible({ timeout: 120_000 });
  await page.goto("/plans?team=5179483&league=1883627&strategy=protect&horizon=4&hits=0");
  await expect(page.getByTestId("plan-card").first()).toBeVisible({ timeout: 120_000 });
  // The newer screens and their events: a plan question, rivals, this week, an invite link.
  await page.getByTestId("ask-plan").getByRole("button", { name: "What if I make no transfers?" }).click();
  await page.goto("/team/5179483/rivals?league=1883627");
  await expect(page.getByTestId("rival-row").first()).toBeVisible({ timeout: 120_000 });
  await page.goto("/team/5179483/week?league=1883627");
  await expect(page.getByTestId("week-flags")).toBeVisible({ timeout: 120_000 });
  await page.goto("/team/5179483/chips?league=1883627");
  await expect(page.getByTestId("chips-fixtures")).toBeVisible({ timeout: 120_000 });
  await page.goto("/?league=1883627");
  await expect(page.getByTestId("league-members")).toBeVisible({ timeout: 120_000 });
  // A failed request whose address holds both IDs: the error report must arrive without them.
  await page.route(/\/api\/analysis/, (route) => route.fulfill({ status: 500, contentType: "application/json", body: '{"detail":"Boom for team 5179483 in league 1883627"}' }));
  await page.goto("/team/5179483?league=1883627");
  await page.getByRole("group", { name: "Show on pitch" }).getByRole("button", { name: "Weak spots" }).click();
  await expect(page.getByText("Boom for team")).toBeVisible({ timeout: 120_000 });
  await page.waitForTimeout(3000);
  const all = bodies.join("\n");
  if (process.env.E2E_PRIVACY_DEBUG) console.log(all.slice(0, 1500));
  console.log(`captured ${bodies.length} PostHog requests; events: ${[...all.matchAll(/"event":"([^"]+)"/g)].map((m) => m[1]).join(", ")}`);
  expect(bodies.length).toBeGreaterThan(0);
  expect(bodies.every((b) => b.includes("/rly/"))).toBe(true); // through our own address, not posthog.com
  expect(all).not.toContain("5179483");
  expect(all).not.toContain("1883627");
  expect(all).toContain('"event":"plans_loaded"');
  expect(all).toContain("/team/:id");
  expect(all).toContain('"app":"fpl-mini-league-planner"');
  expect(all).toContain('"event":"app_error"');
  for (const event of ["plan_question", "rivals_loaded", "week_loaded", "invite_opened"]) expect(all).toContain(`"event":"${event}"`);
  expect(all).toContain("/api/analysis"); // the endpoint is reported, its query (with the IDs) is not
});
