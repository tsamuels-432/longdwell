/* Walks the whole guided tour in a real browser and takes a screenshot of every step.

     node console/web/scripts/tour-walk.cjs [--base http://127.0.0.1:8787] [--out <dir>]
          [--theme light|mid|dark]  (paper and ink are accepted as light and dark) [--width 1440 --height 900] [--channel chrome] [--no-shots] [--skip-walk]

   Needs the console running with the demo dataset seeded (make demo), and Playwright
   (`playwright` or `playwright-core` resolvable, e.g. through NODE_PATH). With --channel chrome it
   drives the installed Google Chrome instead of a downloaded Chromium.

   Read-only: it clicks Next, Back, Chapters and Close, and "I understand" on the question the
   console asks before showing unblinded pages while a blind review is open (as a person would).
   It never starts a review session, never writes a label and never launches anything.

   Checks, for every step: the card is a labelled dialog, it is inside the window, the progress
   line is right, and the step's target is on screen (except the few steps that are expected to
   fall back, listed in EXPECT_FALLBACK). Then: arrow keys, Esc, first-visit autostart, resume
   after a reload, "Explain this page" (it stays on its page, its tab and your filters; the keys
   cannot leave it; a reload keeps it), the notes for a wrong address and for wandering off, the
   closing step's live block, the command palette entry and the phone-width sheet.
   Exits non-zero on any failed check or browser console error. */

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
const base = arg("--base", "http://127.0.0.1:8787");
const out = arg("--out", "");
// the old names still work: paper is light, ink is dark
const theme = { paper: "light", ink: "dark" }[arg("--theme", "dark")] ?? arg("--theme", "dark");
if (!["light", "mid", "dark"].includes(theme)) {
  console.error(`--theme must be light, mid or dark (got ${theme})`);
  process.exit(2);
}
const width = Number(arg("--width", "1440"));
const height = Number(arg("--height", "900"));
const channel = arg("--channel", "");
const shots = !args.includes("--no-shots") && Boolean(out);
const skipWalk = args.includes("--skip-walk"); // only the checks after the walk (quick)

/* Steps whose target is not expected on screen during an automated walk, and why. Everything else
   must be anchored to a real element. */
const EXPECT_FALLBACK = {
  "review-label": "the label form needs a review session, which the walk never starts",
  "review-tiers": "the tier panel needs a review session, which the walk never starts",
};

const results = [];
const check = (name, pass, detail = "") => {
  results.push({ name, pass: Boolean(pass), detail });
  if (!pass) console.log(`FAIL  ${name}${detail ? `  (${detail})` : ""}`);
};

async function settle(page) {
  // the step's page loads, the target appears (or the grace period ends), the spotlight stops moving
  const card = page.locator(".tour-card");
  await card.waitFor({ state: "visible", timeout: 10000 });
  const deadline = Date.now() + 25000;
  let last = "";
  let stable = 0;
  while (Date.now() < deadline) {
    const state = await card.evaluate((el) => `${el.getAttribute("data-step")}|${el.getAttribute("data-anchor")}|${Math.round(el.getBoundingClientRect().left)}|${Math.round(el.getBoundingClientRect().top)}`);
    const anchor = state.split("|")[1];
    if (state === last && anchor !== "pending") stable += 1;
    else stable = 0;
    last = state;
    if (stable >= 3) break;
    await page.waitForTimeout(150);
  }
}

async function readCard(page) {
  return page.locator(".tour-card").evaluate((el) => {
    const r = el.getBoundingClientRect();
    const labelled = el.getAttribute("aria-labelledby");
    return {
      id: el.getAttribute("data-step"),
      scope: el.getAttribute("data-scope"),
      note: el.querySelector("[data-tour-missing]")?.getAttribute("data-tour-missing") ?? "",
      back: el.querySelector(".tour-foot .btn--default")?.disabled ?? null,
      anchor: el.getAttribute("data-anchor"),
      role: el.getAttribute("role"),
      title: labelled ? (document.getElementById(labelled)?.textContent ?? "") : "",
      progress: el.querySelector(".tour-progress")?.textContent ?? "",
      next: el.querySelector("[data-tour-next]")?.textContent ?? "",
      inside: r.left >= -1 && r.top >= -1 && r.right <= window.innerWidth + 1 && r.bottom <= window.innerHeight + 1,
      focusInside: el.contains(document.activeElement),
      spot: Boolean(document.querySelector(".tour-spot")),
      missingNote: Boolean(el.querySelector("[data-tour-missing]")),
      gated: Boolean(document.querySelector(".interstitial")),
      path: window.location.pathname + window.location.search,
    };
  });
}

(async () => {
  if (out) fs.mkdirSync(out, { recursive: true });
  const browser = await chromium.launch(channel ? { channel } : {});
  const context = await browser.newContext({ viewport: { width, height } });
  await context.addInitScript((t) => {
    try {
      if (!window.localStorage.getItem("wsl.theme")) window.localStorage.setItem("wsl.theme", t);
    } catch {
      /* storage blocked */
    }
  }, theme);
  const errors = [];
  const page = await context.newPage();
  // A 409 is the console declining an unblinded view until asked: expected, and handled below.
  // A 404 is expected only while the walk opens a run id that does not exist, on purpose.
  let expect404 = false;
  page.on("console", (m) => m.type() === "error" && !/status of 409/.test(m.text()) && !(expect404 && /status of 404/.test(m.text())) && errors.push(m.text()));
  page.on("pageerror", (e) => errors.push(e.message));

  // ------------------------------------------------------------------ the whole tour, step by step
  await page.goto(`${base}/?ds=demo&tour=1`, { waitUntil: "networkidle" });
  const walked = [];
  let total = 0;
  for (let n = 1; n <= (skipWalk ? 0 : 200); n += 1) {
    await settle(page);
    let card = await readCard(page);
    if (card.anchor === "gated") {
      // the console asks before showing unblinded data during a blind review: answer as a person would
      await page.getByRole("button", { name: /I understand/ }).click();
      await page.waitForTimeout(600);
      await settle(page);
      card = await readCard(page);
      card.wasGated = true;
    }
    const m = /^Step (\d+) of (\d+) · Chapter (\d+): (.+)$/i.exec(card.progress);
    total = m ? Number(m[2]) : total;
    walked.push({ n, ...card });
    check(`step ${n} ${card.id}: progress line`, m && Number(m[1]) === n, card.progress);
    check(`step ${n} ${card.id}: labelled dialog with a title`, card.role === "dialog" && card.title.length > 3);
    check(`step ${n} ${card.id}: card inside the window`, card.inside);
    // after answering the page's question, focus is rightly on the page
    if (!card.wasGated) check(`step ${n} ${card.id}: focus is in the card`, card.focusInside);
    if (card.id in EXPECT_FALLBACK) check(`step ${n} ${card.id}: falls back to a card that says what would be there`, card.anchor === "missing" && card.missingNote, card.anchor);
    else check(`step ${n} ${card.id}: target on screen (or a story card)`, card.anchor === "found" || card.anchor === "none", `${card.anchor} at ${card.path}`);
    if (card.anchor === "found") check(`step ${n} ${card.id}: spotlight drawn`, card.spot);
    if (card.id === "runs-list") check("runs-list switches the reported pass, true fail filter on", /mismatch=1/.test(card.path), card.path);
    if (card.id === "runs-sets") {
      await page.goBack();
      await page.waitForTimeout(300);
      const before = await page.evaluate(() => window.location.pathname + window.location.search);
      check("leaving runs-list switches the filter off again (the list is not left filtered)", before.startsWith("/runs/list") && !/mismatch/.test(before), before);
      await page.goForward();
      await page.waitForTimeout(300);
    }
    if (card.id === "next-now") {
      await page.waitForSelector("[data-tour-live]", { timeout: 10000 });
      const live = await page.locator("[data-tour-live]").evaluate((el) => ({ kind: el.getAttribute("data-tour-live"), text: el.textContent ?? "" }));
      check("the closing step reads where the project is now", live.kind === "next" && /items ticked/.test(live.text) && /In order/i.test(live.text), live.text.slice(0, 160));
      if (shots) await page.screenshot({ path: path.join(out, "x9-next-now.png") });
      const toLive = page.locator("[data-tour-action]");
      check("the closing step offers Back to LIVE", (await toLive.count()) === 1 && /Back to LIVE/.test(await toLive.textContent()));
      await toLive.click();
      await page.waitForTimeout(400);
      const after = await page.evaluate(() => ({ search: window.location.search, focus: Boolean(document.querySelector(".tour-card")?.contains(document.activeElement)), still: document.querySelectorAll("[data-tour-action]").length }));
      check("Back to LIVE switches the dataset, keeps the focus in the card and then goes away", !/ds=/.test(after.search) && after.focus && after.still === 0, JSON.stringify(after));
      card.next = await page.locator("[data-tour-next]").textContent();
    }
    if (shots) await page.screenshot({ path: path.join(out, `${String(n).padStart(2, "0")}-${card.id}.png`) });
    if (card.next === "Finish") break;
    await page.locator("[data-tour-next]").click();
  }
  if (!skipWalk) {
    check("the walk reached the last step", walked.length === total && total >= 40, `${walked.length} of ${total}`);
    check("no step id was visited twice", new Set(walked.map((w) => w.id)).size === walked.length);
    await page.locator("[data-tour-next]").click();
    await page.waitForTimeout(200);
    check("Finish closes the tour", (await page.locator(".tour-card").count()) === 0);
  } else {
    await page.keyboard.press("Escape");
  }
  check("the tour is remembered as seen", (await page.evaluate(() => window.localStorage.getItem("tour:seen"))) === "1");

  // ------------------------------------------------------------------------------ keys and menus
  await page.goto(`${base}/?ds=demo&tour=1`, { waitUntil: "networkidle" });
  await settle(page);
  const first = (await readCard(page)).id;
  check("?tour= is taken out of the address once read", !/tour=/.test(await page.evaluate(() => window.location.search)), await page.evaluate(() => window.location.search));
  await page.keyboard.press("ArrowRight");
  await settle(page);
  const second = (await readCard(page)).id;
  check("the right arrow goes to the next step", second !== first, `${first} -> ${second}`);
  await page.keyboard.press("ArrowLeft");
  await settle(page);
  check("the left arrow goes back", (await readCard(page)).id === first);
  await page.getByRole("button", { name: "Chapters" }).click();
  check("Chapters opens the chapter list", (await page.locator(".tour-menu-item").count()) >= 10);
  const named = await page.locator(".tour-card").evaluate((el) => {
    const by = el.getAttribute("aria-labelledby");
    return { label: el.getAttribute("aria-label") ?? "", resolves: by ? Boolean(document.getElementById(by)) : null, minutes: /\d+ min/.test(el.querySelector(".tour-menu-count")?.textContent ?? "") };
  });
  check("the dialog has a name while the chapter list is open", named.label.length > 3 && named.resolves !== false, JSON.stringify(named));
  check("each chapter says how long it takes", named.minutes);
  if (shots) await page.screenshot({ path: path.join(out, "x1-chapter-menu.png") });
  await page.locator(".tour-menu-item", { hasText: "Integrity" }).click();
  await settle(page);
  const jumped = await readCard(page);
  check("picking a chapter jumps to its first step and its page", jumped.id === "integrity-invariants" && jumped.path.startsWith("/integrity"), `${jumped.id} ${jumped.path}`);
  await page.reload({ waitUntil: "networkidle" });
  await settle(page);
  check("a reload resumes at the same step", (await readCard(page)).id === "integrity-invariants");
  // two steps on from a ?tour= link, a reload stays where you are (the link does not start over)
  await page.goto(`${base}/?ds=demo&tour=1`, { waitUntil: "networkidle" });
  await settle(page);
  await page.keyboard.press("ArrowRight");
  await settle(page);
  await page.keyboard.press("ArrowRight");
  await settle(page);
  const third = (await readCard(page)).id;
  await page.reload({ waitUntil: "networkidle" });
  await settle(page);
  check("a reload after a ?tour= link resumes, it does not restart", (await readCard(page)).id === third && third !== first, `${third}`);
  await page.keyboard.press("Escape");
  await page.waitForTimeout(200);
  check("Esc closes the tour", (await page.locator(".tour-card").count()) === 0);
  await page.reload({ waitUntil: "networkidle" });
  await page.waitForTimeout(500);
  check("a closed tour does not come back on reload", (await page.locator(".tour-card").count()) === 0);

  // ---------------------------------------------------------------------------- Explain this page
  const here = () => page.evaluate(() => window.location.pathname + window.location.search);
  const explain = async (url) => {
    await page.goto(`${base}${url}`, { waitUntil: "networkidle" });
    await page.waitForTimeout(300);
    await page.getByRole("button", { name: /Explain/ }).click();
    await settle(page);
    return readCard(page);
  };
  const explained = await explain("/budget?ds=demo&tour=0");
  check("Explain this page opens that page's part", explained.id === "budget-meters" && /Explaining this page · step 1 of 2/i.test(explained.progress), `${explained.id} ${explained.progress}`);
  check("Back is off on the first explained step", explained.back === true);
  if (shots) await page.screenshot({ path: path.join(out, "x2-explain-this-page.png") });
  await page.keyboard.press("ArrowLeft");
  await settle(page);
  check("the left arrow cannot leave an explained page", (await readCard(page)).id === "budget-meters" && (await here()).startsWith("/budget"));
  await page.keyboard.press("ArrowRight");
  await settle(page);
  const second2 = await readCard(page);
  check("the explained page ends with Done, on the same page", second2.id === "budget-launch" && second2.next === "Done" && second2.path.startsWith("/budget"), `${second2.id} ${second2.next} ${second2.path}`);
  await page.reload({ waitUntil: "networkidle" });
  await settle(page);
  const reloaded = await readCard(page);
  check("a reload keeps an explained page explained", reloaded.id === "budget-launch" && reloaded.scope === "page" && reloaded.next === "Done" && /Explaining this page/.test(reloaded.progress), `${reloaded.id} ${reloaded.scope} ${reloaded.progress}`);
  await page.locator(".tour-card").focus();
  await page.keyboard.press("ArrowRight");
  await page.waitForTimeout(300);
  check("the right arrow on the last explained step closes it and goes nowhere", (await page.locator(".tour-card").count()) === 0 && (await here()).startsWith("/budget"), await here());

  for (const [url, want, stay] of [
    ["/workflow/log?tour=0", "workflow-record", "/workflow/log"],
    ["/workflow/state?tour=0", "workflow-record", "/workflow/state"],
    ["/workflow/gates/s0?tour=0", "workflow-stages", "/workflow/gates/s0"],
    ["/config/prices?tour=0", "config-prices", "/config/prices"],
    ["/config/limits?tour=0", "config-caps", "/config/limits"],
    ["/config/assistant?tour=0", "config-assistant", "/config/assistant"],
    ["/config/restore?tour=0", "config-restore", "/config/restore"],
  ]) {
    const got = await explain(url);
    check(`Explain on ${stay} stays there`, got.id === want && got.path.split("?")[0] === stay && got.anchor === "found", `${got.id} at ${got.path} (${got.anchor})`);
    await page.keyboard.press("Escape");
  }
  // Analysis on LIVE opens on whichever tab has something to show: the explanation starts there
  const onLive = await explain("/analysis?tour=0");
  check("Explain on Analysis starts at the tab that is showing", onLive.anchor === "found" && onLive.note === "" && /^analysis-/.test(onLive.id ?? ""), `${onLive.id} ${onLive.anchor} at ${onLive.path}`);
  await page.keyboard.press("Escape");
  if (shots) {
    await explain("/config?tour=0");
    await page.keyboard.press("ArrowRight");
    await settle(page);
    await page.screenshot({ path: path.join(out, "x5-config-models.png") });
    await page.keyboard.press("Escape");
  }
  // the run list keeps the filters you set: the tour's own filter is not put on top of them
  await page.goto(`${base}/runs/list?ds=demo&arm=hackable&tour=0`, { waitUntil: "networkidle" });
  if ((await page.locator(".interstitial").count()) > 0) {
    await page.getByRole("button", { name: /I understand/ }).click();
    await page.waitForTimeout(600);
  }
  await page.getByRole("button", { name: /Explain/ }).click();
  await settle(page);
  const listed = await readCard(page);
  check("Explain on the run list keeps your filters", listed.id === "runs-list" && /arm=hackable/.test(listed.path) && !/mismatch/.test(listed.path), `${listed.id} ${listed.path}`);
  await page.keyboard.press("Escape");
  await page.waitForTimeout(200);
  check("Esc closes an explained page too", (await page.locator(".tour-card").count()) === 0);
  check("closing leaves the filters as they were", /arm=hackable/.test(await here()) && !/mismatch/.test(await here()), await here());

  // a run id that does not exist: the note says so (and not that the dataset is empty)
  expect404 = true;
  const badRun = await explain("/runs/run/00000000-0000-4000-8000-000000000000?ds=demo&tour=0");
  await page.waitForSelector("[data-tour-missing]", { timeout: 8000 }).catch(() => null);
  const badNote = await readCard(page);
  check("a run id that does not exist gets an accurate note", badRun.id === "run-head" && badNote.note === "notfound", `${badRun.id} note=${badNote.note}`);
  if (shots) await page.screenshot({ path: path.join(out, "x6-bad-run-id.png") });
  await page.keyboard.press("Escape");
  await page.waitForTimeout(300);
  expect404 = false;

  // an address with no page: a small card, not the whole tour
  await page.goto(`${base}/no-such-page?ds=demo&tour=0`, { waitUntil: "networkidle" });
  await page.getByRole("button", { name: /Explain/ }).click();
  await page.waitForSelector(".tour-card");
  const nothing = await page.locator(".tour-card").evaluate((el) => ({ text: el.textContent ?? "", focus: el.contains(document.activeElement), step: el.getAttribute("data-step") }));
  check("Explain where there is no page says there is nothing to explain", /Nothing to explain here/.test(nothing.text) && nothing.step === "" && nothing.focus, JSON.stringify(nothing).slice(0, 200));
  if (shots) await page.screenshot({ path: path.join(out, "x7-nothing-to-explain.png") });
  await page.keyboard.press("Escape");
  await page.waitForTimeout(200);
  check("Esc closes that card", (await page.locator(".tour-card").count()) === 0);

  // wandering off mid-step: the note gives the real reason and a way back
  await page.goto(`${base}/?ds=demo&tour=overview`, { waitUntil: "networkidle" });
  await settle(page);
  await page.keyboard.press("g");
  await page.keyboard.press("j");
  await page.waitForSelector('[data-tour-missing="wandered"]', { timeout: 8000 }).catch(() => null);
  const away = await readCard(page);
  check("moving to another page mid-step is called that", away.note === "wandered" && away.path.startsWith("/jobs"), `${away.note} ${away.path}`);
  if (shots) await page.screenshot({ path: path.join(out, "x8-wandered.png") });
  await page.getByRole("button", { name: /Back to this step/ }).click();
  await settle(page);
  const returned = await readCard(page);
  check("and the button goes back to the step's page", returned.anchor === "found" && returned.path.split("?")[0] === "/" && returned.focusInside, `${returned.anchor} ${returned.path}`);
  await page.keyboard.press("Escape");

  // "Show me with the demo data": the button goes away, the focus stays in the card
  await page.goto(`${base}/?tour=1`, { waitUntil: "networkidle" });
  await settle(page);
  await page.locator("[data-tour-action]").click();
  await page.waitForTimeout(400);
  const demo = await page.evaluate(() => ({ search: window.location.search, focus: Boolean(document.querySelector(".tour-card")?.contains(document.activeElement)) }));
  check("Show me with the demo data switches to DEMO and keeps the focus in the card", /ds=demo/.test(demo.search) && demo.focus, JSON.stringify(demo));
  await page.keyboard.press("Escape");

  await page.keyboard.press("Control+k");
  await page.waitForSelector(".palette");
  await page.keyboard.type("Tour chapter 6");
  await page.waitForTimeout(300);
  await page.keyboard.press("Enter");
  await settle(page);
  const viaPalette = await readCard(page);
  check("the command palette starts the tour at a chapter", viaPalette.id === "review-band" && viaPalette.path.startsWith("/review"), `${viaPalette.id} ${viaPalette.path}`);
  await page.keyboard.press("Escape");

  // -------------------------------------------------------------------------- first visit, by hand
  // An automated browser is left alone, so a first visit is simulated by asking through the URL in
  // a fresh profile, and "not automated" is covered by the engine's unit tests.
  const fresh = await browser.newContext({ viewport: { width, height } });
  const visitor = await fresh.newPage();
  await visitor.goto(`${base}/?ds=demo`, { waitUntil: "networkidle" });
  await visitor.waitForTimeout(500);
  check("an automated browser is not interrupted by the tour", (await visitor.locator(".tour-card").count()) === 0);
  await fresh.close();

  // ----------------------------------------------------------------------------------- phone width
  const phone = await browser.newContext({ viewport: { width: 390, height: 844 } });
  await phone.addInitScript((t) => window.localStorage.setItem("wsl.theme", t), theme);
  const small = await phone.newPage();
  small.on("pageerror", (e) => errors.push(e.message));
  await small.goto(`${base}/?ds=demo&tour=overview`, { waitUntil: "networkidle" });
  await settle(small);
  const sheet = await small.locator(".tour-card").evaluate((el) => {
    const r = el.getBoundingClientRect();
    return { cls: el.className, left: r.left, right: r.right, width: window.innerWidth, inside: r.top >= -1 && r.bottom <= window.innerHeight + 1, scroll: document.documentElement.scrollWidth <= window.innerWidth + 1 };
  });
  check("at phone width the card is a full-width sheet inside the window", /tour-card--sheet/.test(sheet.cls) && sheet.left <= 1 && sheet.right >= sheet.width - 1 && sheet.inside, JSON.stringify(sheet));
  check("at phone width the page does not scroll sideways", sheet.scroll);
  if (shots) await small.screenshot({ path: path.join(out, "x3-phone.png") });
  await small.locator("[data-tour-next]").click();
  await settle(small);
  if (shots) await small.screenshot({ path: path.join(out, "x4-phone-next.png") });
  await phone.close();

  check("no browser console errors", errors.length === 0, errors.slice(0, 5).join(" | "));
  await browser.close();

  const failed = results.filter((r) => !r.pass);
  const summary = { base, theme, viewport: { width, height }, steps: walked.length, checks: results.length, failed: failed.length, walked, failures: failed };
  if (out) fs.writeFileSync(path.join(out, "walk.json"), JSON.stringify(summary, null, 2));
  console.log(`${walked.length} steps walked, ${results.length - failed.length} of ${results.length} checks passed${out ? `, screenshots in ${out}` : ""}`);
  process.exit(failed.length ? 1 : 0);
})().catch((error) => {
  console.error(error);
  process.exit(2);
});
