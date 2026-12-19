import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, test as base } from "@playwright/test";

const MILESTONE =
  "Compare monthly revenue by country for the six months to the end of December 2025 and identify the largest decline.";

/** Every test also fails on a script error or a CSP violation. */
const test = base.extend<{ problems: string[] }>({
  problems: [
    async ({ page }, use) => {
      const problems: string[] = [];
      page.on("pageerror", (error) => problems.push(error.message));
      page.on("console", (message) => {
        // Failed requests are the tests' business; see each one.
        if (message.type() === "error" && !message.text().startsWith("Failed to load"))
          problems.push(message.text());
      });
      await use(problems);
      expect(problems).toEqual([]);
    },
    { auto: true },
  ],
});

async function accessible(page: Page) {
  const { violations } = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(violations.map((v) => `${v.id}: ${v.nodes[0]?.html}`)).toEqual([]);
}

async function investigate(page: Page, objective: string) {
  await page.goto("/investigations");
  await page.getByLabel("What do you want to find out?").fill(objective);
  await page.getByLabel("Count back from").fill("2025-12-31");
  await page.getByRole("button", { name: "Investigate" }).click();
  await page.waitForURL(/\/investigations\/[0-9a-f-]{36}$/);
}

test("a question gets an answer, a chart and its query", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByText("One row per checkout.")).toBeVisible();
  await accessible(page);
  await page.getByRole("button", { name: "What is total revenue by country?" }).click();

  await expect(page.getByText("Recorded: what the rows show.")).toBeVisible();
  await expect(page.getByRole("cell", { name: "Kenya" })).toBeVisible();
  await expect(page.locator("svg.marks")).toBeVisible();
  // The table is in the chart's order.
  await expect(page.getByRole("row").nth(1)).toContainText("Kenya");
  await expect(page.getByRole("row").nth(3)).toContainText("Tanzania");
  await page.getByText("The query behind it").click();
  await expect(page.getByText(/SELECT c\.country/)).toBeVisible();
  await accessible(page);
});

test("answers add up, and one can become an investigation", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: "How many customers do we have?" }).click();
  await expect(page.getByText("8", { exact: true })).toBeVisible();
  const field = page.getByLabel("What do you want to know?");
  await field.fill("How many orders are there in each status?");
  await page.keyboard.press("Enter");
  const answers = page.getByRole("main").locator("section h2");
  await expect(answers).toHaveText([
    "How many orders are there in each status?",
    "How many customers do we have?",
  ]);
  await expect(field).toHaveValue("");
  await accessible(page);
  await page.getByRole("link", { name: "Investigate this further" }).last().click();
  await expect(page.getByLabel("What do you want to find out?")).toHaveValue(
    "How many customers do we have?",
  );
});

test("the milestone: a report whose figures can be traced", async ({ page }) => {
  await investigate(page, MILESTONE);

  const summary = page.getByRole("region", { name: "Summary" });
  await expect(summary).toContainText(
    "Revenue fell most in Uganda: from July to December 2025 it changed by -83.3%",
    { timeout: 20_000 },
  );
  await expect(page.locator("svg.marks")).toHaveCount(2);

  await summary.getByRole("button", { name: "-83.3%" }).click();
  const trace = page.getByRole("complementary");
  await expect(trace).toContainText(
    "Percentage change in revenue for Uganda from 2025-07 to 2025-12",
  );
  await expect(trace).toContainText("-83.3333%");
  // The figure's own rows first: Uganda's, July's 5,190 to December's 865.
  await expect(trace).toContainText("12 of 18 rows, Uganda's first");
  await expect(trace.getByRole("row").nth(1)).toContainText("Uganda");
  await accessible(page);
  await page.keyboard.press("Escape");
  await expect(summary.getByRole("button", { name: "-83.3%" })).toBeFocused();

  // A point in a chart leads to the same place. Uganda's September is in no
  // computed figure, so to the rows; its December is in one.
  const point = (n: number) =>
    page
      .locator("svg.marks")
      .first()
      .locator(".mark-symbol.role-mark")
      .last()
      .locator("path")
      .nth(n);
  await point(14).click();
  await expect(trace).toContainText("Uganda, Sep 2025");
  await expect(trace).toContainText("3,460");
  await point(17).click();
  await expect(trace).toContainText("Revenue for Uganda in 2025-12");
  await page.keyboard.press("Escape");
  const outline = page.getByRole("navigation", { name: "In this report" });
  await outline.getByRole("link", { name: "Evidence" }).click();
  await expect(page.getByText(/^SELECT c\.country/)).toBeInViewport();
  await accessible(page);

  // The address is enough to come back to it.
  await page.reload();
  await expect(summary).toContainText("-83.3%");

  const download = page.waitForEvent("download");
  await page.getByRole("link", { name: "Download Markdown" }).click();
  expect((await download).suggestedFilename()).toMatch(/^report-.*-analyst\.md$/);

  await expect(page).toHaveTitle(/^Compare monthly revenue/);
  await page.getByLabel("Short version").check();
  await expect(page).toHaveURL(/version=short$/);
  await page.reload();
  await expect(page.getByLabel("Short version")).toBeChecked();
  await expect(page.getByRole("region", { name: "Method" })).toHaveCount(0);
  await expect(page.getByRole("region", { name: "Key findings" })).toBeVisible();

  await page.getByRole("link", { name: "Investigate", exact: true }).click();
  const item = page.getByRole("listitem").filter({ hasText: MILESTONE }).first();
  await expect(item).toContainText("Completed");
  await expect(item).toContainText("Revenue for Uganda fell by 83.3%");
  await page.getByLabel("Status").selectOption("Failed");
  await expect(item).toHaveCount(0);
  await page.getByLabel("Status").selectOption("All");
  await accessible(page);
});

test("an answer is still there after a visit to another page", async ({ page }) => {
  await page.goto("/");
  await page
    .getByLabel("What do you want to know?")
    .fill("How many orders are there in each status?");
  await page.keyboard.press("Enter");
  await expect(page.getByRole("cell", { name: "118" })).toBeVisible();
  await page.getByRole("link", { name: "Investigate", exact: true }).click();
  await expect(page.getByLabel("What do you want to find out?")).toBeVisible();
  await page.goBack();
  await expect(page.getByRole("cell", { name: "118" })).toBeVisible();
  await expect(
    page.getByRole("heading", { name: "How many orders are there in each status?" }),
  ).toBeVisible();
});

test("a failed investigation says why and can be changed", async ({ page }) => {
  const objective = "Plan something that can't be planned.";
  await investigate(page, objective);

  await expect(page.getByText("Error code: plan_invalid")).toBeVisible({
    timeout: 15_000,
  });
  await accessible(page);
  await page.getByRole("link", { name: "Change it and try again" }).click();
  await expect(page.getByLabel("What do you want to find out?")).toHaveValue(objective);
  await expect(page.getByLabel("Count back from")).toHaveValue("2025-12-31");
});

test("a running investigation can be cancelled", async ({ page }) => {
  await investigate(page, "Take long enough to be cancelled.");

  await page.getByRole("button", { name: "Cancel" }).click();

  await expect(page.getByRole("status")).toHaveText("Cancelled", { timeout: 20_000 });
});

test("an ambiguous question is asked about before anything runs", async ({ page }) => {
  await investigate(page, "Which country is doing worst?");

  await expect(page.getByRole("status")).toHaveText("Waiting for your answer", {
    timeout: 15_000,
  });
  await expect(page.getByText(/^Cancelled in \d h \d+ min/)).toBeVisible();
  await accessible(page);
  await page.getByLabel("Change in revenue").check();
  // Not sent with a question still open.
  await page.getByRole("button", { name: "Continue" }).click();
  await expect(page.getByRole("status")).toHaveText("Waiting for your answer");
  await page.getByLabel("Your own answer: Over which period?").fill("July to December");
  await page.getByRole("button", { name: "Continue" }).click();

  await expect(page.getByRole("region", { name: "Summary" })).toContainText(
    "Revenue for Uganda fell by 83.3%",
    {
      timeout: 20_000,
    },
  );
  await page.getByText("Questions and approvals").click();
  await expect(page.getByText("July to December", { exact: true })).toBeVisible();
  await accessible(page);
});

async function askToApprove(page: Page) {
  await page.goto("/investigations");
  await page.getByLabel("What do you want to find out?").fill(MILESTONE);
  await page.getByLabel("Count back from").fill("2025-12-31");
  await page.getByLabel("Let me approve the plan before it runs").check();
  await page.getByRole("button", { name: "Investigate" }).click();
  const panel = page.getByRole("region", { name: "Run this plan?" });
  await expect(panel).toContainText("about 3,000 model tokens", { timeout: 15_000 });
  return panel;
}

test("a plan runs once it is approved", async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 740 });
  const panel = await askToApprove(page);
  await expect(page.getByRole("list", { name: "Steps" })).toContainText("(waiting)");
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - window.innerWidth,
  );
  expect(overflow).toBeLessThanOrEqual(0);
  await accessible(page);
  await panel.getByRole("button", { name: "Approve and run" }).click();
  await expect(page.getByRole("region", { name: "Summary" })).toContainText("-83.3%", {
    timeout: 20_000,
  });
});

test("a rejected plan is not run", async ({ page }) => {
  const panel = await askToApprove(page);
  await panel.getByLabel(/^Comment/).fill("Only Uganda, please");
  await panel.getByRole("button", { name: "Reject and stop" }).click();
  await expect(page.getByRole("status")).toHaveText("Cancelled", { timeout: 15_000 });
  await expect(
    page.getByText("The plan was rejected, so it wasn't run."),
  ).toBeVisible();
  await page.getByText("Questions and approvals").click();
  await expect(page.getByText("Only Uganda, please")).toBeVisible();
  await accessible(page);
  await page.getByRole("link", { name: "Change it and try again" }).click();
  await expect(page.getByLabel("Let me approve the plan before it runs")).toBeChecked();
});

test("an unknown investigation and address", async ({ page }) => {
  await page.goto("/investigations/00000000-0000-4000-8000-000000000000");
  await expect(page.getByRole("main").getByRole("alert")).toContainText("No such run");
  await page.goto("/investigations/nothing");
  await expect(page.getByText("There is nothing at this address")).toBeVisible();
});

for (const scheme of ["light", "dark"] as const) {
  test(`a report on a phone, ${scheme}`, async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 740 });
    await page.emulateMedia({ colorScheme: scheme });
    await investigate(page, MILESTONE);
    const figure = page.getByRole("button", { name: "-83.3%" }).first();
    await expect(figure).toBeVisible({ timeout: 20_000 });
    await expect(page.locator("svg.marks")).toHaveCount(2);

    const overflow = () =>
      page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    expect(await overflow()).toBeLessThanOrEqual(0);
    await accessible(page);
    await figure.click();
    await expect(
      page.getByRole("heading", { name: "Where this figure comes from" }),
    ).toBeInViewport();
    await expect(page.getByText("12 of 18 rows, Uganda's first")).toBeAttached();
    expect(await overflow()).toBeLessThanOrEqual(0);
    await accessible(page);

    // The sheet never hides the figure it is about, not even the last one.
    await page.getByRole("heading", { name: "Evidence" }).click();
    for (const name of ["-4,325", "E1"]) {
      await page.keyboard.press("Escape");
      const last = page.getByRole("button", { name }).last();
      await last.click();
      // A figure's rows start with its segment's; a source's keep their order.
      await expect(page.getByText(/12 of 18 rows/)).toBeAttached();
      const sheet = (await page.getByRole("complementary").boundingBox())!;
      const box = (await last.boundingBox())!;
      expect(box.y).toBeGreaterThanOrEqual(0);
      expect(box.y + box.height).toBeLessThanOrEqual(sheet.y);
    }
  });
}

test("the API key stays on the server", async ({ page, request }) => {
  const bodies: Promise<string>[] = [];
  page.on("response", (response) => {
    bodies.push(response.text().catch(() => ""));
    bodies.push(
      response.allHeaders().then(
        (h) => JSON.stringify(h),
        () => "",
      ),
    );
  });
  await page.goto("/investigations");
  await expect(page.getByRole("heading", { name: "Investigations" })).toBeVisible();
  for (const body of await Promise.all(bodies))
    expect(body).not.toContain("web-e2e-key");

  // Nor can another site, or another route, use it.
  const run = { data: { objective: "Anything at all?" } };
  const foreign = await request.post("/api/v1/runs", {
    ...run,
    headers: { origin: "https://elsewhere.example" },
  });
  expect(foreign.status()).toBe(403);
  expect((await request.get("/api/v1/health/ready")).status()).toBe(404);
});
