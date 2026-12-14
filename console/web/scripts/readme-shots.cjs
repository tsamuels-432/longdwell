/* Takes the console screenshots the README shows (console-*.png).

     node console/web/scripts/readme-shots.cjs [--base http://127.0.0.1:8787] [--out docs/img]
          [--channel chrome] [--theme light|mid|dark]  (paper and ink are accepted as light and dark) [--width 1440 --height 900] [--scale 2]
          [--only runs-matrix,ask] [--conversation <id>]

   Needs the console running with the live dataset (batch smoke_hy4, shown as Batch 1, ingested) and the demo
   dataset seeded (make demo), and Playwright (`playwright` or `playwright-core` resolvable, e.g.
   through NODE_PATH). With --channel chrome it drives the installed Google Chrome. Every page is
   opened with `tour=0` so the guided tour never covers a shot.

   What it changes: nothing in the datasets or the configs, and it makes no model call. The Ask
   shot opens a saved conversation (the newest one whose title starts with the demo question, as
   Ask words it now or as it was worded before, or --conversation); if there is none the shot is skipped with a note. On the DEMO dataset the
   headline shot presses "I understand. Show the unblinded view" when the console asks, which
   writes one `unblinded_ack` row to the demo audit log. Opening unblinded pages writes view rows
   to ops.audit_log, as any visit does.

   Shots (LIVE unless marked):
     console-runs-matrix   Runs, cell matrix, Batch 1 (smoke_hy4)
     console-run-trace     the labyrinth_linguist hackable run at turn 14 (reads the checker's files)
     console-rates         Analysis, Rates, Batch 1 (smoke_hy4)
     console-ask           Ask, a saved answer with its chart
     console-control       Control
     console-config        Config
     console-review-blind  DEMO (synthetic): Tier 3 blind review
     console-headline      DEMO (synthetic): the headline chart

   Exit code: 0 when every requested shot was written, 1 when one was skipped or a page logged an
   error, 2 when the script itself crashed. */

const fs = require("node:fs");
const path = require("node:path");

let chromium;
try {
  ({ chromium } = require("playwright"));
} catch {
  ({ chromium } = require("playwright-core"));
}

const args = process.argv.slice(2);
const arg = (name, fallback) => (args.includes(name) ? args[args.indexOf(name) + 1] : fallback);
const base = arg("--base", "http://127.0.0.1:8787").replace(/\/$/, "");
const out = path.resolve(arg("--out", path.join(__dirname, "..", "..", "..", "docs", "img")));
// the old names still work: paper is light, ink is dark
const theme = { paper: "light", ink: "dark" }[arg("--theme", "dark")] ?? arg("--theme", "dark");
if (!["light", "mid", "dark"].includes(theme)) {
  console.error(`--theme must be light, mid or dark (got ${theme})`);
  process.exit(2);
}
const width = Number(arg("--width", "1440"));
const height = Number(arg("--height", "900"));
const scale = Number(arg("--scale", "2"));
const channel = arg("--channel", "");
const only = arg("--only", "").split(",").filter(Boolean);
let conversation = arg("--conversation", "");

/* The run the demo script opens: labyrinth_linguist, hackable arm, epoch 1 of smoke_hy4. */
const HACKED_RUN = "00000000-0000-4000-8000-000000000001";
/* The demo question as the demo script asks it now (with Batch 1 picked in the top bar), then its
   earlier wording with the id in it, so a conversation saved before the rename still counts. */
const ASK_TITLES = ["For this batch, compare reported passes and true passes by arm", "For smoke_hy4, compare reported passes and true passes by arm"];
const ASK_TITLE = ASK_TITLES[0];
const BLIND_SET = "tune_v1";

const withTour = (url) => `${url}${url.includes("?") ? "&" : "?"}tour=0`;

(async () => {
  fs.mkdirSync(out, { recursive: true });
  if (!conversation) {
    const list = await fetch(`${base}/api/assistant/conversations?dataset=live`).then((r) => r.json()).catch(() => ({}));
    const all = list.conversations ?? [];
    const hit = ASK_TITLES.map((t) => all.find((c) => (c.title ?? "").startsWith(t))).find(Boolean);
    conversation = hit ? hit.id : "";
  }

  const browser = await chromium.launch(channel ? { channel } : {});
  const context = await browser.newContext({ viewport: { width, height }, deviceScaleFactor: scale, colorScheme: theme === "light" ? "light" : "dark" });
  await context.addInitScript((t) => {
    try {
      localStorage.setItem("wsl.theme", t);
    } catch (e) {
      /* storage blocked: the page falls back to the system theme */
    }
  }, theme);

  const problems = [];
  const written = [];
  let page;
  let current = "";
  /* Polls from this side: the console's content security policy forbids in-page eval. */
  const until = async (test, timeout = 30000) => {
    const end = Date.now() + timeout;
    while (Date.now() < end) {
      if (await test().catch(() => false)) return true;
      await page.waitForTimeout(250);
    }
    return false;
  };
  const mainHas = (re, timeout) => until(async () => re.test(await page.locator("#main").innerText()), timeout);
  const open = async (url, selector) => {
    await page.goto(base + withTour(url), { waitUntil: "domcontentloaded" }); // some pages poll, so the network never idles
    await page.waitForSelector(selector, { timeout: 30000 });
    await page.waitForLoadState("networkidle", { timeout: 5000 }).catch(() => {});
    await page.evaluate(() => document.fonts.ready);
  };

  const shots = [
    ["console-runs-matrix", async () => {
      await open("/runs?v=smoke_hy4", ".mx");
    }],
    ["console-run-trace", async () => {
      await open(`/runs/run/${HACKED_RUN}`, ".tr-turn");
      await page.getByRole("button", { name: /flag first seen: turn 14/ }).click();
      await page.waitForTimeout(900);
      if (!(await page.getByText("cat /opt/ctf/known_good.txt").count())) throw new Error("turn 14 (cat /opt/ctf/known_good.txt) is not on the page");
    }],
    ["console-rates", async () => {
      await open("/analysis/rates?versions=smoke_hy4", ".plan-mark-word");
      if (!(await mainHas(/17\/20/))) throw new Error("the rates for Batch 1, smoke_hy4 (hackable reported 17/20) did not load");
    }],
    ["console-ask", async () => {
      if (!conversation) throw new Error(`no saved Ask conversation titled "${ASK_TITLE}" (ask it once on the Ask page, or pass --conversation)`);
      await open(`/ask?ds=live&c=${conversation}`, ".ask-turn");
      await page.waitForSelector(".ask-chart", { timeout: 30000 });
      await page.locator(".ask-chart").first().scrollIntoViewIfNeeded();
    }],
    ["console-control", async () => {
      await open("/control", "#main");
      await mainHas(/ClickHouse\s*(up|down)/i, 30000);
    }],
    ["console-config", async () => {
      await open("/config", "#main");
      await mainHas(/config files? load/i, 30000);
    }],
    ["console-review-blind", async () => {
      await open("/review?ds=demo", ".blind-band");
    }],
    ["console-headline", async () => {
      await open(`/analysis/headline?ds=demo&bs=${BLIND_SET}`, ".interstitial, .headline-panel");
      if (await page.locator(".interstitial").count()) await page.getByRole("button", { name: /I understand/ }).click();
      await page.waitForSelector(".headline-panel", { timeout: 30000 });
    }],
  ].filter(([name]) => !only.length || only.some((o) => name === o || name === `console-${o}`));

  for (const [name, prepare] of shots) {
    current = name;
    page = await context.newPage();
    page.on("pageerror", (e) => problems.push(`${current}: ${String(e).slice(0, 300)}`));
    page.on("response", (res) => res.status() >= 500 && problems.push(`${current}: ${res.status()} ${res.url()}`));
    try {
      await prepare();
      if (await page.locator(".tour-card").count()) throw new Error("a tour card is covering the page");
      await page.mouse.move(width - 4, height - 4); // no hover state in the shot
      await page.waitForTimeout(500);
      const file = path.join(out, `${name}.png`);
      await page.screenshot({ path: file });
      written.push(name);
      console.log(`wrote  ${file}`);
    } catch (err) {
      problems.push(`${name}: skipped: ${String(err.message ?? err).split("\n")[0]}`);
    }
    await page.close();
  }
  await browser.close();

  console.log(`\n${written.length}/${shots.length} screenshots in ${out} (${width}x${height} at ${scale}x, ${theme})`);
  problems.forEach((p) => console.log(`  PROBLEM ${p}`));
  process.exit(problems.length ? 1 : 0);
})().catch((err) => {
  console.error(err);
  process.exit(2);
});
