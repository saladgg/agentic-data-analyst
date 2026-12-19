/**
 * The README's demo, filmed by scripts/record-demo.sh (not a test: the
 * browser tests in app.spec.ts check the same steps). The model's answers
 * are the recorded ones of evals/agent_cases.toml.
 */
import { expect, type Page, test } from "@playwright/test";

const MILESTONE =
  "Compare monthly revenue by country for the six months to the end of December 2025 and identify the largest decline.";

const pause = (page: Page, ms = 1_500) => page.waitForTimeout(ms);

async function start(page: Page, approve: boolean) {
  await page.goto("/investigations");
  await pause(page, 800);
  await page
    .getByLabel("What do you want to find out?")
    .pressSequentially(MILESTONE, { delay: 18 });
  await page.getByLabel("Count back from").fill("2025-12-31");
  if (approve) await page.getByLabel("Let me approve the plan before it runs").check();
  await pause(page, 600);
  await page.getByRole("button", { name: "Investigate" }).click();
  await page.waitForURL(/\/investigations\/[0-9a-f-]{36}$/);
}

test("the milestone, traced, then a plan approved", async ({ page }) => {
  await start(page, false);
  const summary = page.getByRole("region", { name: "Summary" });
  await expect(summary).toContainText("-83.3%", { timeout: 30_000 });
  await pause(page, 2_500);

  // A figure leads to its value, its query and its rows.
  await summary.getByRole("button", { name: "-83.3%" }).click();
  await expect(page.getByRole("complementary")).toContainText("-83.3333%");
  await pause(page, 3_500);
  await page.keyboard.press("Escape");

  await page.locator("svg.marks").first().scrollIntoViewIfNeeded();
  await pause(page);
  await page
    .locator("svg.marks")
    .first()
    .locator(".mark-symbol.role-mark")
    .last()
    .locator("path")
    .nth(17)
    .click();
  await expect(page.getByRole("complementary")).toContainText(
    "Revenue for Uganda in 2025-12",
  );
  await pause(page, 3_000);
  await page.keyboard.press("Escape");

  // The same objective, but the plan waits for a person.
  await start(page, true);
  const panel = page.getByRole("region", { name: "Run this plan?" });
  await expect(panel).toContainText("about 3,000 model tokens", { timeout: 15_000 });
  await panel.scrollIntoViewIfNeeded();
  await pause(page, 3_000);
  await panel.getByRole("button", { name: "Approve and run" }).click();
  await expect(summary).toContainText("-83.3%", { timeout: 30_000 });
  await summary.scrollIntoViewIfNeeded();
  await pause(page, 3_000);
});
