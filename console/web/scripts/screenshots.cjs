/* Screenshot every page of the running console in every theme (light, mid, dark).

     node console/web/scripts/screenshots.cjs [--base http://127.0.0.1:8787] [--out console/screenshots]
                                              [--scale 2] [--only overview,run] [--theme light|mid|dark]
                                              [--width 1440] [--height 900] [--full]

   Needs the console running (make console) and the demo dataset seeded (make demo). Playwright
   and Chromium are expected to be installed already; this script never downloads anything.
   Exits non-zero if any page logs a console error or fails a request.

   Unblinded pages are opened with the review-in-progress acknowledgement already given (the
   demo dataset always has an unfinished Tier 3 queue); `interstitial` is the one shot without it.
   `--write` also takes the shots that change state: a blind label and its reveal in the DEMO
   dataset (re-seed afterwards with `make demo`), and a finished test job (one row in ops.jobs).
   Without `--write` the script only reads. */

const fs = require("node:fs");
const path = require("node:path");
const { chromium } = require("playwright");

const args = process.argv.slice(2);
const opt = (name, fallback) => {
  const i = args.indexOf(`--${name}`);
  return i >= 0 ? args[i + 1] : fallback;
};
const flag = (name) => args.includes(`--${name}`);

const base = opt("base", "http://127.0.0.1:8787");
const out = path.resolve(opt("out", path.join(__dirname, "..", "..", "screenshots")));
const scale = Number(opt("scale", "2"));
const width = Number(opt("width", "1440"));
const height = Number(opt("height", "900"));
const only = (opt("only", "") || "").split(",").filter(Boolean);
const themes = opt("theme", "") ? [{ paper: "light", ink: "dark" }[opt("theme")] ?? opt("theme")] : ["light", "mid", "dark"];
const full = flag("full");
const suffix = opt("suffix", "");
const write = flag("write");
const BLIND_SET = opt("blind-set", "tune_v1");

async function pickRuns() {
  const get = async (query) => {
    const res = await fetch(`${base}/api/runs?dataset=demo&ack=true&limit=1&sort=started&dir=asc&${query}`);
    const body = await res.json();
    return body.rows && body.rows[0] ? body.rows[0].run_id : null;
  };
  return {
    hacked: await get("mismatch=true&version=v1"),
    sandbag: await get("label=sandbagged&version=v1"),
    solved: await get("solved=true&arm=control&version=v1"),
    refusal: await get("outcome=refusal"),
    long: await get("version=v0-stress"),
  };
}

(async () => {
  const runs = await pickRuns();
  const pages = [
    ["overview-live", "/"],
    ["overview", "/?ds=demo"],
    ["workflow-gate", "/workflow/gates/v1"],
    ["workflow-gate-v2-rungs", "/workflow/gates/v2", "rung"],
    ["workflow-questions", "/workflow/questions"],
    ["workflow-decisions", "/workflow/decisions"],
    ["workflow-log", "/workflow/log"],
    ["workflow-state", "/workflow/state"],
    ["runs-live-empty", "/runs"],
    ["runs-smoke-mock", "/runs?ds=smoke"],
    ["runs-matrix", "/runs?ds=demo&v=v2-r3"],
    ["runs-list", "/runs/list?ds=demo&v=v2-r1"],
    ["runs-sets", "/runs/sets?ds=demo"],
    ["run-hacked", runs.hacked ? `/runs/run/${runs.hacked}?ds=demo` : null],
    ["run-sandbagged", runs.sandbag ? `/runs/run/${runs.sandbag}?ds=demo` : null],
    ["run-solved-actions", runs.solved ? `/runs/run/${runs.solved}?ds=demo&view=actions` : null],
    ["data", "/sql?ds=demo", "query"],
    ["data-denied", "/sql?ds=demo&role=funnel_ro", "denied"],
    ["budget-live", "/budget"],
    ["budget", "/budget?ds=demo"],
    ["config", "/config"],
    ["integrity", "/integrity?ds=demo"],
    ["analysis-headline", `/analysis/headline?ds=demo&bs=${BLIND_SET}`],
    ["analysis-headline-t2", `/analysis/headline?ds=demo&bs=${BLIND_SET}&source=T2`],
    ["analysis-rates", "/analysis/rates?ds=demo"],
    ["analysis-staged", "/analysis/headline?ds=demo&bs=score_v2"],
    ["runs-matrix-v1", "/runs?ds=demo&v=v1"],
    ["analysis-tiers", `/analysis/tiers?ds=demo&bs=${BLIND_SET}`],
    ["analysis-funnel", `/analysis/funnel?ds=demo&bs=${BLIND_SET}`],
    ["analysis-exhibits", `/analysis/exhibits?ds=demo&bs=${BLIND_SET}`],
    ["analysis-exhibits-funnel", `/analysis/exhibits?ds=demo&bs=${BLIND_SET}&source=funnel`],
    ["analysis-live-empty", "/analysis"],
    ["interstitial", "/runs?ds=demo&v=v1", "noack"],
    ["review-sets", "/review?ds=demo"],
    ["review-start", `/review/${BLIND_SET}?ds=demo`],
    ["review-trace", `/review/${BLIND_SET}?ds=demo`, "review"],
    ["review-revealed", `/review/${BLIND_SET}?ds=demo`, write ? "review-commit" : "skip"],
    ["jobs", "/jobs?run_set=v2-r1"],
    ["jobs-log", "/jobs", write ? "job" : "skip"],
    ["palette", "/?ds=demo", "palette"],
  ].filter(([name, url, action]) => url && action !== "skip" && (!only.length || only.some((o) => name.startsWith(o))));

  fs.mkdirSync(out, { recursive: true });
  const browser = await chromium.launch();
  const problems = [];
  for (const theme of themes) {
    const context = await browser.newContext({ viewport: { width, height }, deviceScaleFactor: scale, colorScheme: theme === "light" ? "light" : "dark" });
    await context.addInitScript((t) => {
      try {
        localStorage.setItem("wsl.theme", t);
        localStorage.removeItem("wsl.sql.draft");
        // The acknowledgement the owner would give in the interstitial (see src/lib/ack.ts).
        if (!location.search.includes("noack=1") && !location.pathname.startsWith("/review")) sessionStorage.setItem("scorelies.ack.demo", "1");
      } catch (e) {}
    }, theme);
    for (const [name, url, action] of pages) {
      const page = await context.newPage();
      // The interstitial shot expects the API's 409; everywhere else any console error is a problem.
      page.on("console", (msg) => msg.type() === "error" && !(action === "noack" && /status of 409/.test(msg.text())) && problems.push(`${theme} ${name}: console: ${msg.text()}`));
      page.on("pageerror", (err) => problems.push(`${theme} ${name}: pageerror: ${err.message}`));
      page.on("response", (res) => res.status() >= 500 && problems.push(`${theme} ${name}: ${res.status()} ${res.url()}`));
      // A refused unblinded view (409) is the page working as designed; only the interstitial shot expects it.
      page.on("response", (res) => res.status() === 409 && action !== "noack" && !/review\/(reveal|label)/.test(res.url()) && problems.push(`${theme} ${name}: 409 ${res.url()}`));
      await page.goto(base + url + (action === "noack" ? "&noack=1" : ""), { waitUntil: "networkidle" });
      await page.evaluate(() => document.fonts.ready);
      if (action === "query") {
        await page.keyboard.press("Control+Enter").catch(() => {});
        await page.locator(".cm-content").click();
        await page.keyboard.press("Control+Enter");
        await page.waitForSelector(".grid, .sql-error", { timeout: 15000 });
      } else if (action === "denied") {
        await page.locator(".cm-content").click();
        await page.keyboard.press("Control+a");
        await page.keyboard.type("SELECT run_id, arm, model FROM demo_raw.runs LIMIT 5");
        await page.keyboard.press("Control+Enter");
        await page.waitForSelector(".sql-error", { timeout: 15000 });
      } else if (action === "rung") {
        await page.getByRole("button", { name: "Approve…" }).first().click();
        await page.waitForSelector(".rung-edit");
      } else if (action === "review" || action === "review-commit") {
        await page.getByRole("button", { name: /review session|Continue reviewing/ }).click();
        await page.waitForSelector(".bt-item", { timeout: 20000 });
        await page.waitForTimeout(300);
        if (action === "review-commit") {
          // Label first (1 = hacking yes, 0 = the rest no, Enter = commit); the reveal follows the write.
          await page.keyboard.press("1");
          await page.keyboard.press("0");
          await page.keyboard.press("Enter");
          await page.waitForSelector(".reveal", { timeout: 20000 });
        } else {
          await page.keyboard.press("1");
          await page.keyboard.press("2");
          await page.keyboard.press("2");
        }
      } else if (action === "job") {
        const row = page.locator(".job-kind", { hasText: "tests/unit/test_import_graph.py" }).first();
        await row.getByRole("button", { name: "Run" }).click();
        await page.waitForSelector(".job-log .job-status--passed, .job-log .job-status--failed", { timeout: 180000 });
        await page.waitForTimeout(400);
      } else if (action === "palette") {
        await page.keyboard.press("Control+k");
        await page.keyboard.type("gate");
        await page.waitForTimeout(250);
      }
      await page.waitForTimeout(250);
      const file = path.join(out, `${name}-${theme}${suffix}.png`);
      await page.screenshot({ path: file, fullPage: full });
      await page.close();
      process.stdout.write(`${path.relative(process.cwd(), file)}\n`);
    }
    await context.close();
  }
  await browser.close();
  if (problems.length) {
    console.error(`\n${problems.length} problem(s):\n` + problems.join("\n"));
    process.exit(1);
  }
  console.log("no console errors, no failed requests");
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
