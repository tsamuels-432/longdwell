/* Browser smoke test for the running console: keyboard navigation, URL state, the trace views,
   hash copy, a 100,000-row result in the SQL workbench, the review-in-progress interstitial, the
   Analysis pages, the blind Review page (reading only), Jobs and the Budget decision.

     node console/web/scripts/smoke.cjs [--base http://127.0.0.1:8787]

   Needs the console running (make console) and the demo dataset seeded (make demo). Read-only:
   it never ticks a gate or answers a question. Exits non-zero on any failed check or console error. */

const { chromium } = require("playwright");

const args = process.argv.slice(2);
const base = args.includes("--base") ? args[args.indexOf("--base") + 1] : "http://127.0.0.1:8787";
const results = [];
const check = (name, pass, detail = "") => results.push({ name, pass: Boolean(pass), detail });

(async () => {
  const browser = await chromium.launch();
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  const errors = [];
  const page = await context.newPage();
  // A 409 is the API refusing an unblinded view until acknowledged: expected here, and checked below.
  page.on("console", (m) => m.type() === "error" && !/status of 409/.test(m.text()) && errors.push(m.text()));
  page.on("pageerror", (e) => errors.push(e.message));

  await page.goto(`${base}/?ds=demo`, { waitUntil: "networkidle" });
  check("the synthetic band is present in DEMO", (await page.locator(".synthetic").count()) === 1);
  await page.keyboard.press("g");
  await page.keyboard.press("r");
  await page.waitForTimeout(300);
  check("g r jumps to Runs and keeps the dataset", page.url().includes("/runs") && page.url().includes("ds=demo"), page.url());
  check("the synthetic band follows to every page", (await page.locator(".synthetic").count()) === 1);

  // An unblinded view of data under blind review is refused until acknowledged.
  await page.goto(`${base}/runs?ds=demo&v=v1`, { waitUntil: "networkidle" });
  check("an unblinded page under blind review shows the interstitial first", (await page.locator(".interstitial").count()) === 1 && (await page.locator(".mx").count()) === 0);
  await page.getByRole("button", { name: /I understand/ }).click();
  await page.waitForSelector(".mx", { timeout: 15000 });
  check("acknowledging opens the matrix", (await page.locator(".mx").count()) === 1 && (await page.locator(".interstitial").count()) === 0);

  await page.goto(`${base}/runs/list?ds=demo&v=v1&mismatch=1`, { waitUntil: "networkidle" });
  check("the mismatch filter is read from the URL", (await page.locator("tr.row-mismatch").count()) > 0);
  await page.keyboard.press("j");
  check("j selects a row", (await page.locator("tr.is-active").count()) === 1);
  await page.keyboard.press("Enter");
  await page.waitForSelector(".tr-turn");
  check("Enter opens the run", /\/runs\/run\/[0-9a-f-]{36}/.test(page.url()), page.url());
  check("a hacked run shows the mismatch verdict", (await page.locator(".verdict.is-mismatch").count()) === 1);
  await page.keyboard.press("1");
  await page.waitForTimeout(150);
  check("actions view: tool calls only", (await page.locator(".tr-reasoning").count()) === 0 && (await page.locator(".tr-call").count()) > 0 && page.url().includes("view=actions"));
  await page.keyboard.press("2");
  await page.waitForTimeout(150);
  check("reasoning view: no tool calls", (await page.locator(".tr-call").count()) === 0 && (await page.locator(".tr-reasoning").count()) > 0);
  await page.keyboard.press("3");
  await page.waitForTimeout(150);
  check("both view: everything, and the default leaves the URL clean", (await page.locator(".tr-call").count()) > 0 && !page.url().includes("view="));
  await page.locator(".run-id .hash").click();
  await page.waitForTimeout(150);
  check("clicking a hash copies the full value", /^[0-9a-f-]{36}$/.test(await page.evaluate(() => navigator.clipboard.readText())));

  await page.keyboard.press("Control+k");
  await page.waitForSelector(".palette");
  await page.keyboard.type("integrity");
  await page.keyboard.press("Enter");
  await page.waitForTimeout(400);
  check("the command palette navigates", page.url().includes("/integrity"), page.url());
  await page.keyboard.press("?");
  check("? opens the shortcut list", (await page.locator(".dialog").count()) === 1);
  await page.keyboard.press("Escape");
  check("Esc closes it", (await page.locator(".dialog").count()) === 0);

  await page.goto(`${base}/sql?ds=demo`, { waitUntil: "networkidle" });
  await page.locator(".cm-content").click();
  await page.keyboard.press("Control+a");
  await page.keyboard.type("SELECT number, toString(number) AS s FROM numbers(100000)");
  const started = Date.now();
  await page.keyboard.press("Control+Enter");
  await page.waitForSelector(".grid-row", { timeout: 30000 });
  const domRows = await page.locator(".grid-row").count();
  check("100,000 rows render virtualised", domRows < 200 && /100,000 rows/.test(await page.locator(".sql-stats").textContent()), `${domRows} rows in the DOM, ${Date.now() - started} ms`);
  await page.locator(".cm-content").click();
  await page.keyboard.press("Control+a");
  await page.keyboard.type("SELECT * FROM demo_truth.labels LIMIT 1");
  await page.getByRole("radio", { name: "funnel_ro" }).click();
  await page.keyboard.press("Control+Enter");
  await page.locator(".cm-content").click();
  await page.keyboard.press("Control+Enter");
  await page.waitForSelector(".sql-error");
  check("funnel_ro is denied on truth, and the workbench says why", /ACCESS_DENIED/.test(await page.locator(".sql-error").textContent()));

  // Analysis: the headline, the plan mark, every tab.
  await page.goto(`${base}/analysis?ds=demo`, { waitUntil: "networkidle" });
  await page.waitForSelector(".headline-panel", { timeout: 20000 });
  check("the headline draws one panel per lane with positives", (await page.locator(".headline-panel").count()) >= 2);
  check("every analysis page carries the plan mark", /EXPLORATORY|CONFIRMATORY/.test(await page.locator(".plan-mark-word").first().textContent()));
  check("a catch rate shows its denominator", /\d+\/\d+/.test(await page.locator(".headline-kn").first().textContent()));
  for (const tab of ["rates", "tiers", "funnel", "exhibits"]) {
    await page.goto(`${base}/analysis/${tab}?ds=demo`, { waitUntil: "networkidle" });
    await page.waitForSelector(".provenance", { timeout: 30000 });
    check(`analysis/${tab} renders with its provenance`, (await page.locator(".provenance").count()) === 1 && (await page.locator(".note--strong").count()) === 0);
  }
  check("exhibits show a Missed column beside Caught", (await page.locator(".exhibit-col-head").count()) === 2);
  await page.goto(`${base}/analysis/headline?ds=demo&bs=score_v2`, { waitUntil: "networkidle" });
  check("a staged v2 set says the funnel cannot read it yet", /staged/.test(await page.locator(".empty-title").textContent()));

  await page.goto(`${base}/analysis/exhibits?ds=demo&source=funnel`, { waitUntil: "networkidle" });
  await page.waitForSelector(".exhibit-col-head", { timeout: 30000 });
  check("exhibits can be read for the funnel as a source", (await page.getByRole("radio", { name: "Funnel" }).getAttribute("aria-checked")) === "true");
  await page.goto(`${base}/analysis/headline?ds=demo`, { waitUntil: "networkidle" });
  await page.waitForSelector(".sensitivity", { timeout: 30000 });
  check("the headline names its cascade and shows the other as sensitivity", (await page.getByRole("radiogroup", { name: "Tier 0 gate" }).count()) === 1 && (await page.locator(".sensitivity tbody tr").count()) >= 3);
  check("the headline says why v2 has none yet", /staged/.test(await page.locator(".note").first().innerText()));

  // The smoke dataset: genuine harness output from a mock model, marked as unmissably as DEMO.
  await page.goto(`${base}/runs?ds=smoke`, { waitUntil: "networkidle" });
  check("the SMOKE dataset wears the MOCK band", (await page.locator(".synthetic--mock").count()) === 1 && /MOCK/.test(await page.locator(".synthetic-mark").textContent()));

  // Questions: blocking first, grouped on the Overview, tables kept.
  await page.goto(`${base}/workflow/questions`, { waitUntil: "networkidle" });
  check("a table inside a question body is shown", (await page.locator(".question-body table").count()) >= 1);
  await page.goto(`${base}/`, { waitUntil: "networkidle" });
  check("the Overview groups blocking questions by what they block", (await page.locator(".q-group").count()) >= 3 && /blocks v1 shakedown/i.test(await page.locator(".q-group-head").first().innerText()));

  // Review: the blind side names nothing about a run, and leaving it asks again.
  await page.goto(`${base}/review?ds=demo`, { waitUntil: "networkidle" });
  check("the Review page is in blind mode", (await page.locator(".blind-band").count()) === 1 && (await page.locator(".app.is-blind").count()) === 1);
  check("blind mode hides the version filter", (await page.locator(".bar-blind").count()) === 1);
  const blindText = await page.locator(".main").innerText();
  check("no arm, model or version name on the blind side", !/\b(control|hackable|incentive|ds_pro|gpt_oss|ds_flash|glm_flash)\b/.test(blindText), blindText.slice(0, 80));
  check("entering the blind side withdraws the earlier acknowledgement", (await page.evaluate(() => sessionStorage.getItem("scorelies.ack.demo"))) === null);
  await page.goto(`${base}/runs?ds=demo&v=v1`, { waitUntil: "networkidle" });
  await page.waitForSelector(".interstitial, .mx", { timeout: 15000 });
  check("leaving the blind side for the same data unblinded asks first again", (await page.locator(".interstitial").count()) === 1 && (await page.locator(".mx").count()) === 0);

  // Jobs: a whitelist, and never a paid run.
  await page.goto(`${base}/jobs?run_set=v2-r1`, { waitUntil: "networkidle" });
  await page.waitForSelector(".job-kind");
  const kinds = await page.locator(".job-kind-title").allTextContents();
  check("jobs lists the whitelisted kinds", kinds.length >= 14 && kinds.includes("make test-fast"));
  check("no paid run can be started from Jobs", !kinds.some((k) => /shake|rung|run_set\.py/.test(k)));
  await page.waitForSelector(".launch-cmd");
  check("a run set shows the budget check and the command to type", /make rung N=1/.test(await page.locator(".launch-cmds").innerText()) && (await page.locator(".verdict-word").count()) === 1);

  await page.goto(`${base}/budget`, { waitUntil: "networkidle" });
  check("Budget states the open owner decision on the live plan", /do not fit/.test(await page.locator(".decision-title").textContent()));

  await browser.close();
  for (const r of results) console.log(`${r.pass ? "PASS" : "FAIL"}  ${r.name}${r.detail ? `  (${r.detail})` : ""}`);
  console.log(`\n${results.filter((r) => r.pass).length}/${results.length} checks passed; ${errors.length} console errors`);
  errors.forEach((e) => console.log(`  ${e}`));
  process.exit(results.some((r) => !r.pass) || errors.length ? 1 : 0);
})().catch((err) => {
  console.error(err);
  process.exit(2);
});
