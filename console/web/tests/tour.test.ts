// Unit tests for the guided tour's engine and script. No packages: plain Node with type stripping
// (Node >= 22.18 / 23.6), run by `node --test console/web/tests/tour.test.ts` and by
// tests/console/test_tour.py inside the Python suite.
import assert from "node:assert/strict";
import { readFileSync, readdirSync, statSync } from "node:fs";
import { dirname, join } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import {
  RESUME_KEY,
  SEEN_KEY,
  SCOPE_KEY,
  chapterStart,
  chapterWords,
  clampIndex,
  explainIndex,
  explainLabel,
  explainRange,
  fillRoute,
  flatten,
  forgetSeen,
  hasSeen,
  indexOfStep,
  isLast,
  isLastOfChapter,
  markSeen,
  move,
  paragraphs,
  placePopover,
  progressLabel,
  readResume,
  readScope,
  readTourParam,
  readingMinutes,
  resolveTarget,
  routeCovers,
  routeMatches,
  routeVariables,
  saveResume,
  saveScope,
  selectorFor,
  shouldAutostart,
  spotlightRect,
  stepIsAt,
  validate,
  withoutTourParam,
} from "../src/tour/engine.ts";
import { CHAPTERS } from "../src/tour/steps.ts";
import type { StorageLike, TourChapter } from "../src/tour/types.ts";

const SRC = join(dirname(fileURLToPath(import.meta.url)), "..", "src");

function memory(initial: Record<string, string> = {}): StorageLike & { data: Record<string, string> } {
  const data = { ...initial };
  return {
    data,
    getItem: (k) => (k in data ? (data[k] as string) : null),
    setItem: (k, v) => {
      data[k] = v;
    },
    removeItem: (k) => {
      delete data[k];
    },
  };
}

const blocked: StorageLike = {
  getItem: () => {
    throw new Error("blocked");
  },
  setItem: () => {
    throw new Error("blocked");
  },
  removeItem: () => {
    throw new Error("blocked");
  },
};

const SMALL: TourChapter[] = [
  { id: "a", title: "Alpha", summary: "", pages: [], steps: [{ id: "a1", title: "A1", body: "x" }, { id: "a2", title: "A2", body: "x", target: "thing" }] },
  {
    id: "b",
    title: "Beta",
    summary: "",
    pages: ["runs"],
    steps: [
      { id: "b1", title: "B1", body: "x", route: "/runs" },
      { id: "b2", title: "B2", body: "x", route: "/runs/list" },
      { id: "b3", title: "B3", body: "x", route: "/runs/run/$exampleRun" },
    ],
  },
  { id: "c", title: "Gamma", summary: "", pages: ["jobs"], steps: [{ id: "c1", title: "C1", body: "x" }] },
];

// ------------------------------------------------------------------------------- step resolution

test("flatten numbers every step and records its chapter", () => {
  const flat = flatten(SMALL);
  assert.equal(flat.length, 6);
  assert.deepEqual(flat.map((s) => s.index), [0, 1, 2, 3, 4, 5]);
  assert.deepEqual(flat.map((s) => s.chapterIndex), [0, 0, 1, 1, 1, 2]);
  assert.deepEqual(flat.map((s) => s.indexInChapter), [0, 1, 0, 1, 2, 0]);
  assert.equal(flat[3]?.chapterTitle, "Beta");
  assert.equal(flat[3]?.chapterLength, 3);
});

test("Next and Back stop at the ends; a bad index is brought back in range", () => {
  const flat = flatten(SMALL);
  assert.equal(move(flat, 0, -1), 0);
  assert.equal(move(flat, 0, 1), 1);
  assert.equal(move(flat, 5, 1), 5);
  assert.equal(clampIndex(flat, 99), 5);
  assert.equal(clampIndex(flat, -3), 0);
  assert.equal(clampIndex(flat, Number.NaN), 0);
  assert.equal(clampIndex([], 4), 0);
  assert.equal(isLast(flat, 5), true);
  assert.equal(isLast(flat, 4), false);
  assert.equal(isLastOfChapter(flat, 1), true);
  assert.equal(isLastOfChapter(flat, 2), false);
});

test("the chapter menu and a resumed step find their index", () => {
  const flat = flatten(SMALL);
  assert.equal(chapterStart(flat, "b"), 2);
  assert.equal(chapterStart(flat, "c"), 5);
  assert.equal(chapterStart(flat, "nope"), null);
  assert.equal(indexOfStep(flat, "b2"), 3);
  assert.equal(indexOfStep(flat, "gone"), null);
  assert.equal(indexOfStep(flat, null), null);
});

test("the progress line reads 'Step 4 of 6 · Chapter 2: Beta'", () => {
  const flat = flatten(SMALL);
  assert.equal(progressLabel(flat, 3), "Step 4 of 6 · Chapter 2: Beta");
  assert.equal(progressLabel(flat, 0), "Step 1 of 6 · Chapter 1: Alpha");
  assert.equal(progressLabel([], 0), "");
});

test("a data-tour name becomes an attribute selector; a selector is used as written", () => {
  assert.equal(selectorFor("runs-matrix"), '[data-tour="runs-matrix"]');
  assert.equal(selectorFor("#main"), "#main");
  assert.equal(selectorFor(".mx"), ".mx");
  assert.equal(selectorFor('[role="grid"]'), '[role="grid"]');
  assert.equal(selectorFor(undefined), null);
  assert.equal(selectorFor("  "), null);
  assert.equal(selectorFor('a"b'), '[data-tour="a\\"b"]');
});

// -------------------------------------------------------------------------------- missing targets

test("a step with no target is 'none'; a present target is found; an absent one is missing", () => {
  const dom: Record<string, string[]> = { '[data-tour="thing"]': ["el-1", "el-2"] };
  const query = (selector: string) => dom[selector] ?? [];
  assert.deepEqual(resolveTarget({}, query), { status: "none", element: null });
  assert.deepEqual(resolveTarget({ target: "thing" }, query), { status: "found", element: "el-1" });
  assert.deepEqual(resolveTarget({ target: "other" }, query), { status: "missing", element: null });
});

test("a target that is in the page but not on screen counts as missing; the first visible match wins", () => {
  const query = () => ["hidden", "shown", "also-shown"];
  assert.deepEqual(resolveTarget({ target: "thing" }, query, (el) => el !== "hidden"), { status: "found", element: "shown" });
  assert.deepEqual(resolveTarget({ target: "thing" }, query, () => false), { status: "missing", element: null });
});

test("a selector the browser rejects is missing, never an exception", () => {
  const query = () => {
    throw new SyntaxError("not a valid selector");
  };
  assert.deepEqual(resolveTarget({ target: "[broken" }, query), { status: "missing", element: null });
});

test("with no target the card is centered; with a target it sits beside it, inside the window", () => {
  const viewport = { width: 1440, height: 900 };
  const card = { width: 440, height: 300 };
  const centered = placePopover(null, card, viewport);
  assert.equal(centered.side, "center");
  assert.equal(centered.left, 500);
  assert.equal(centered.top, 300);
  assert.equal(placePopover({ left: 300, top: 100, width: 400, height: 60 }, card, viewport).side, "bottom");
  assert.equal(placePopover({ left: 300, top: 700, width: 400, height: 150 }, card, viewport).side, "top");
  assert.equal(placePopover({ left: 0, top: 40, width: 192, height: 836 }, card, viewport).side, "right");
  assert.equal(placePopover({ left: 1100, top: 40, width: 340, height: 836 }, card, viewport).side, "left");
  // a target that fills the window: the card goes inside the bottom-right corner
  const inside = placePopover({ left: 192, top: 40, width: 1248, height: 836 }, card, viewport);
  assert.equal(inside.side, "inside");
  for (const rect of [{ left: -500, top: -500, width: 100, height: 100 }, { left: 5000, top: 5000, width: 10, height: 10 }, { left: 1400, top: 880, width: 300, height: 300 }]) {
    const p = placePopover(rect, card, viewport);
    assert.ok(p.left >= 0 && p.left + card.width <= viewport.width, `left in range for ${JSON.stringify(rect)}`);
    assert.ok(p.top >= 0 && p.top + card.height <= viewport.height, `top in range for ${JSON.stringify(rect)}`);
  }
});

test("at phone width the card is a sheet: at the bottom, or at the top when the target is low", () => {
  const viewport = { width: 375, height: 812 };
  const card = { width: 375, height: 380 };
  assert.equal(placePopover(null, card, viewport).side, "sheet-bottom");
  assert.equal(placePopover({ left: 10, top: 60, width: 300, height: 80 }, card, viewport).side, "sheet-bottom");
  assert.equal(placePopover({ left: 10, top: 600, width: 300, height: 80 }, card, viewport).side, "sheet-top");
});

test("the spotlight is cut to the window and is nothing for a target that is off screen", () => {
  const viewport = { width: 1000, height: 800 };
  assert.deepEqual(spotlightRect({ left: 100, top: 100, width: 200, height: 50 }, viewport), { left: 96, top: 96, width: 208, height: 58 });
  assert.deepEqual(spotlightRect({ left: -50, top: 700, width: 2000, height: 400 }, viewport), { left: 0, top: 696, width: 1000, height: 104 });
  assert.equal(spotlightRect({ left: 100, top: 2000, width: 200, height: 50 }, viewport), null);
});

// ---------------------------------------------------------------------------------------- routes

test("a route matches its page; a $variable matches any one segment", () => {
  assert.equal(routeMatches("/runs", "/runs"), true);
  assert.equal(routeMatches("/runs", "/runs/list"), false);
  assert.equal(routeMatches("/", "/"), true);
  assert.equal(routeMatches("/runs/run/$exampleRun", "/runs/run/1000ef3d"), true);
  assert.equal(routeMatches("/runs/run/$exampleRun", "/runs/run"), false);
  assert.equal(routeMatches("/runs/run/$exampleRun", "/runs/list/x"), false);
  assert.deepEqual(routeVariables("/runs/run/$exampleRun"), ["exampleRun"]);
  assert.deepEqual(routeVariables("/runs"), []);
  assert.deepEqual(routeVariables(undefined), []);
});

test("a route is filled from looked-up values, or is null when there is nothing to open", () => {
  assert.equal(fillRoute("/runs/run/$exampleRun", { exampleRun: "abc" }), "/runs/run/abc");
  assert.equal(fillRoute("/review/$exampleSet", { exampleSet: "tune v1" }), "/review/tune%20v1");
  assert.equal(fillRoute("/runs/run/$exampleRun", { exampleRun: null }), null);
  assert.equal(fillRoute("/runs/run/$exampleRun", {}), null);
  assert.equal(fillRoute("/runs", {}), "/runs");
});

test("'Explain this page' opens the step whose route fits the page best", () => {
  const flat = flatten(SMALL);
  assert.equal(explainIndex(flat, SMALL, "/runs", "runs"), 2);
  assert.equal(explainIndex(flat, SMALL, "/runs/list", "runs"), 3);
  assert.equal(explainIndex(flat, SMALL, "/runs/run/1000ef3d", "runs"), 4);
  // a sub-page with no step of its own falls back to the nearest route above it
  assert.equal(explainIndex(flat, SMALL, "/runs/sets", "runs"), 2);
  // no route anywhere: the chapter that lists the page
  assert.equal(explainIndex(flat, SMALL, "/jobs", "jobs"), 5);
  // a page nothing explains
  assert.equal(explainIndex(flat, SMALL, "/nowhere", undefined), null);
});

// ---------------------------------------------------------------------------- Explain this page

const PAGES: TourChapter[] = [
  { id: "intro", title: "Intro", summary: "", pages: [], steps: [{ id: "i1", title: "I1", body: "x" }] },
  {
    id: "money",
    title: "Budget and spend",
    summary: "",
    pages: ["budget", "spend"],
    steps: [
      { id: "m1", title: "M1", body: "x", route: "/budget" },
      { id: "m2", title: "M2", body: "x", route: "/budget" },
      { id: "m3", title: "M3", body: "x", route: "/spend" },
    ],
  },
  {
    id: "run",
    title: "Run",
    summary: "",
    pages: ["runs", "workflow"],
    steps: [
      { id: "r1", title: "R1", body: "x", route: "/runs" },
      { id: "r2", title: "R2", body: "x", route: "/runs/list", params: { mismatch: "1" } },
      { id: "r3", title: "R3", body: "x", route: "/runs/run/$exampleRun" },
      { id: "r4", title: "R4", body: "x", route: "/runs/run/$exampleRun" },
      { id: "w1", title: "W1", body: "x", route: "/workflow" },
      { id: "w2", title: "W2", body: "x", route: "/workflow/decisions", alsoOn: ["/workflow/log", "/workflow/state"] },
    ],
  },
];

test("an explained page is a range of steps: one page of a chapter, never the next page or chapter", () => {
  const flat = flatten(PAGES);
  // Budget stops before Spend; Spend is one step by itself
  assert.deepEqual(explainRange(flat, 1), { start: 1, end: 2 });
  assert.deepEqual(explainRange(flat, 2), { start: 1, end: 2 });
  assert.deepEqual(explainRange(flat, 3), { start: 3, end: 3 });
  // the Runs tabs are one page; the page of one run is another
  assert.deepEqual(explainRange(flat, 4), { start: 4, end: 5 });
  assert.deepEqual(explainRange(flat, 7), { start: 6, end: 7 });
  assert.deepEqual(explainRange(flat, 9), { start: 8, end: 9 });
  // a story step with no route is a range of its chapter
  assert.deepEqual(explainRange(flat, 0), { start: 0, end: 0 });
  assert.deepEqual(explainRange([], 0), { start: 0, end: 0 });
});

test("inside an explained page, Next and Back stop at its ends (the keys cannot leave it either)", () => {
  const flat = flatten(PAGES);
  const range = explainRange(flat, 1);
  assert.equal(move(flat, 1, -1, range), 1, "Back on the first explained step stays put");
  assert.equal(move(flat, 1, 1, range), 2);
  assert.equal(move(flat, 2, 1, range), 2, "Next on the last explained step stays put");
  assert.equal(move(flat, 2, 1), 3, "the whole tour goes on");
  assert.equal(move(flat, 2, 1, null), 3);
  assert.equal(explainLabel(flat, 2, range), "Explaining this page · step 2 of 2 · Budget and spend");
  assert.equal(explainLabel(flat, 3, explainRange(flat, 3)), "Explaining this page · step 1 of 1 · Budget and spend");
});

test("a step is at home on its route and on the tabs it says its target is also on", () => {
  const flat = flatten(PAGES);
  const w2 = flat[9]!;
  assert.equal(stepIsAt(w2, "/workflow/decisions"), true);
  assert.equal(stepIsAt(w2, "/workflow/log"), true);
  assert.equal(stepIsAt(w2, "/workflow"), false);
  assert.equal(stepIsAt({}, "/anywhere"), true);
  // "Explain this page" on such a tab opens that step, not the page's first one
  assert.equal(explainIndex(flat, PAGES, "/workflow/log", "workflow"), 9);
  assert.equal(explainIndex(flat, PAGES, "/workflow/state", "workflow"), 9);
  assert.equal(explainIndex(flat, PAGES, "/workflow/gates/v1", "workflow"), 8);
  // a route covers its own page and the pages under it; "/" covers only itself
  assert.equal(routeCovers("/workflow", "/workflow/gates/v1"), true);
  assert.equal(routeCovers("/runs/list", "/runs/list"), true);
  assert.equal(routeCovers("/runs/list", "/runs"), false);
  assert.equal(routeCovers("/runs/run/$exampleRun", "/runs/run/abc"), true);
  assert.equal(routeCovers("/", "/"), true);
  assert.equal(routeCovers("/", "/runs"), false);
  assert.ok(validate([{ id: "v", title: "V", summary: "", pages: [], steps: [{ id: "s", title: "S", body: "x", alsoOn: ["/a"] }] }]).some((p) => p.includes("alsoOn needs a route")));
  assert.ok(validate([{ id: "v", title: "V", summary: "", pages: [], steps: [{ id: "s", title: "S", body: "x", route: "/a", alsoOn: ["b?x=1"] }] }]).some((p) => p.includes("alsoOn must be plain paths")));
});

test("a chapter says how long it takes to read", () => {
  const chapter: TourChapter = { id: "c", title: "C", summary: "", pages: [], steps: [{ id: "s", title: "One two", body: ["three four five", "six"], why: "seven", tryIt: "eight nine" }] };
  assert.equal(chapterWords(chapter), 9);
  assert.equal(readingMinutes(chapter), 1);
  const long: TourChapter = { ...chapter, steps: [{ id: "s", title: "t", body: Array.from({ length: 999 }, () => "word").join(" ") }] };
  assert.equal(readingMinutes(long), 5);
});

// ----------------------------------------------------------------------------------- persistence

test("a reload keeps an explained page explained, and where it was asked", () => {
  const storage = memory();
  assert.deepEqual(readScope(storage), { scope: "all", stay: null });
  saveScope(storage, { scope: "chapter", stay: "/workflow/log" });
  assert.deepEqual(readScope(storage), { scope: "chapter", stay: "/workflow/log" });
  saveScope(storage, { scope: "all", stay: null });
  assert.equal(SCOPE_KEY in storage.data, false);
  saveScope(storage, { scope: "chapter", stay: null });
  assert.deepEqual(readScope(storage), { scope: "chapter", stay: null });
  saveScope(storage, null);
  assert.deepEqual(readScope(storage), { scope: "all", stay: null });
  assert.deepEqual(readScope(memory({ [SCOPE_KEY]: "not json" })), { scope: "all", stay: null });
  assert.deepEqual(readScope(blocked), { scope: "all", stay: null });
  saveScope(blocked, { scope: "chapter", stay: "/x" });
});

test("?tour= leaves the address once it has been read, and nothing else does", () => {
  assert.equal(withoutTourParam("?ds=demo&tour=1"), "?ds=demo");
  assert.equal(withoutTourParam("?tour=review"), "");
  assert.equal(withoutTourParam("?tour=0&v=v1&ds=demo"), "?v=v1&ds=demo");
  assert.equal(withoutTourParam("?tour"), "");
  assert.equal(withoutTourParam("?ds=demo"), null);
  assert.equal(withoutTourParam(""), null);
  assert.equal(withoutTourParam("?detour=1&tourist=2"), null);
});

test("the tour starts by itself on a first visit only", () => {
  const storage = memory();
  const absent = readTourParam(null);
  assert.equal(hasSeen(storage), false);
  assert.equal(shouldAutostart({ storage, param: absent, automated: false }), true);
  markSeen(storage);
  assert.equal(storage.data[SEEN_KEY], "1");
  assert.equal(hasSeen(storage), true);
  assert.equal(shouldAutostart({ storage, param: absent, automated: false }), false);
  forgetSeen(storage);
  assert.equal(shouldAutostart({ storage, param: absent, automated: false }), true);
  // Settings, "Show it on the next visit", writes "false": the next visit opens the tour, and starting it marks it seen again
  const again = memory({ [SEEN_KEY]: "false" });
  assert.equal(hasSeen(again), false);
  assert.equal(shouldAutostart({ storage: again, param: absent, automated: false }), true);
  markSeen(again);
  assert.equal(shouldAutostart({ storage: again, param: absent, automated: false }), false);
});

test("an automated browser is left alone unless the URL asks; tour=0 always wins", () => {
  const fresh = memory();
  assert.equal(shouldAutostart({ storage: fresh, param: readTourParam(null), automated: true }), false);
  assert.equal(shouldAutostart({ storage: fresh, param: readTourParam("1"), automated: true }), true);
  assert.equal(shouldAutostart({ storage: memory({ [SEEN_KEY]: "1" }), param: readTourParam("1"), automated: false }), true);
  assert.equal(shouldAutostart({ storage: fresh, param: readTourParam("0"), automated: false }), false);
  assert.deepEqual(readTourParam("review"), { kind: "start", chapterId: "review" });
  assert.deepEqual(readTourParam(""), { kind: "start", chapterId: null });
  assert.deepEqual(readTourParam("off"), { kind: "off" });
  assert.deepEqual(readTourParam(null), { kind: "absent" });
});

test("a reload resumes at the same step; closing forgets it; a step that no longer exists is ignored", () => {
  const flat = flatten(SMALL);
  const storage = memory();
  assert.equal(readResume(storage, flat), null);
  saveResume(storage, "b2");
  assert.equal(storage.data[RESUME_KEY], "b2");
  assert.equal(readResume(storage, flat), 3);
  saveResume(storage, null);
  assert.equal(RESUME_KEY in storage.data, false);
  assert.equal(readResume(storage, flat), null);
  saveResume(storage, "renamed-since");
  assert.equal(readResume(storage, flat), null);
});

test("blocked or absent storage never throws: the tour just cannot remember", () => {
  for (const storage of [blocked, null, undefined]) {
    assert.equal(hasSeen(storage), false);
    markSeen(storage);
    forgetSeen(storage);
    saveResume(storage, "a1");
    assert.equal(readResume(storage, flatten(SMALL)), null);
    assert.equal(shouldAutostart({ storage, param: readTourParam(null), automated: false }), true);
  }
});

// ------------------------------------------------------------------------------------ the script

test("validate reports a broken script in words", () => {
  assert.deepEqual(validate(SMALL), []);
  const problems = validate([
    { id: "x", title: "", summary: "", pages: [], steps: [] },
    { id: "x", title: "X", summary: "", pages: [], steps: [{ id: "s", title: "", body: " ", route: "runs?x=1", target: " " }, { id: "s", title: "S", body: "ok" }] },
  ]);
  for (const want of ["chapter id used twice: x", "chapter x has no title", "chapter x has no steps", "step id used twice: s", "step s has no title", "step s has no text", "route must start with /", "must not carry a query", "empty target"]) {
    assert.ok(problems.some((p) => p.includes(want)), `expected a problem mentioning "${want}", got ${JSON.stringify(problems)}`);
  }
  assert.deepEqual(paragraphs(["a", " ", "b "]), ["a", "b"]);
  assert.deepEqual(paragraphs("one"), ["one"]);
});

test("the shipped script is valid, starts with the story and is long enough to be a tour", () => {
  assert.deepEqual(validate(CHAPTERS), []);
  const flat = flatten(CHAPTERS);
  assert.equal(CHAPTERS[0]?.id, "story");
  assert.ok(flat.length >= 40, `only ${flat.length} steps`);
  for (const step of flat) assert.ok(paragraphs(step.body).join(" ").length >= 120, `step ${step.id} is too thin for a verbose tour`);
});

test("the script speaks plainly: no 'owner' wording, no emojis", () => {
  const text = JSON.stringify(CHAPTERS);
  assert.equal(/\bowner/i.test(text), false, "the tour says 'you', never 'owner'");
  assert.equal(/unauthenticated/i.test(text), false);
  assert.equal(/\p{Extended_Pictographic}/u.test(text), false, "no emojis");
});

function sourceFiles(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const full = join(dir, name);
    if (statSync(full).isDirectory()) return sourceFiles(full);
    // the script itself does not count: it only names the anchors
    return /\.tsx?$/.test(name) && !full.endsWith(join("tour", "steps.ts")) ? [full] : [];
  });
}

test("every page in the registry has a chapter, so 'Explain this page' always has somewhere to go", () => {
  const registry = readFileSync(join(SRC, "registry.tsx"), "utf8");
  const ids = [...registry.matchAll(/\{ id: "([a-z_-]+)", path: "/g)].map((m) => m[1] as string);
  assert.ok(ids.length >= 10, "the registry was not read");
  const flat = flatten(CHAPTERS);
  const covered = CHAPTERS.flatMap((c) => c.pages);
  for (const id of ids) {
    assert.ok(covered.includes(id), `no tour chapter lists the page "${id}"`);
    const path = [...registry.matchAll(new RegExp(`\\{ id: "${id}", path: "([^"]*)"`, "g"))][0]?.[1] ?? "";
    assert.notEqual(explainIndex(flat, CHAPTERS, `/${path}`, id), null, `"Explain this page" finds nothing for /${path}`);
  }
  assert.equal(new Set(covered).size, covered.length, "a page is listed by two chapters");
});

test("every data-tour name the script points at exists in the pages or the shell", () => {
  const source = sourceFiles(SRC).map((f) => readFileSync(f, "utf8")).join("\n");
  const names = new Set(flatten(CHAPTERS).map((s) => s.target).filter((t): t is string => Boolean(t) && !/^[#.[]/.test(t as string)));
  assert.ok(names.size >= 20, "the script has too few anchored steps");
  for (const name of names) {
    const present = source.includes(`data-tour="${name}"`) || source.includes(`tour="${name}"`);
    assert.ok(present, `the script points at data-tour="${name}" but no page or shell file has it`);
  }
});

// ------------------------------------------------------------- the script, against the QC of 2026-12-01

const FLAT = flatten(CHAPTERS);
const stepText = (id: string): string => {
  const step = FLAT.find((s) => s.id === id);
  assert.ok(step, `no step ${id}`);
  return [step.title, ...paragraphs(step.body), step.why ?? "", step.tryIt ?? "", step.missing ?? ""].join(" ");
};

test("the order follows the study: plan, run, review, result, then the tools, then what to do next", () => {
  const ids = CHAPTERS.map((c) => c.id);
  assert.deepEqual(ids.slice(0, 7), ["story", "frame", "overview", "workflow", "run", "review", "analysis"]);
  assert.ok(ids.indexOf("data") > ids.indexOf("analysis") && ids.indexOf("ask") > ids.indexOf("analysis"), "Data and Ask come after Analysis");
  assert.equal(ids.at(-1), "next");
});

test("the tour ends by saying what to do next, read live, and offers the way back to LIVE", () => {
  const last = FLAT.at(-1)!;
  assert.equal(last.chapterId, "next");
  assert.equal(last.live, "next");
  assert.deepEqual(last.action, { label: "Back to LIVE", kind: "dataset", value: "live" });
  assert.equal(FLAT[0]?.action?.value, "demo");
});

test("the story is named honestly and says how long the tour is", () => {
  assert.equal(CHAPTERS[0]?.title, "The story");
  assert.equal(/two minutes/i.test(JSON.stringify(CHAPTERS)), false);
  assert.ok(readingMinutes(CHAPTERS[0]!) >= 4, "the story is several minutes; the menu shows it");
  assert.match(stepText("story-welcome"), /chapter at a time/);
});

test("the facts the review found wrong are stated the right way round", () => {
  const all = JSON.stringify(CHAPTERS);
  // the sandbagging gap is control minus incentive, everywhere it is said
  assert.match(stepText("analysis-rates"), /solve rate in control minus the solve rate under the incentive/);
  assert.match(stepText("story-scores"), /solve rate in control minus the solve rate under the incentive/);
  assert.equal(/incentive minus/i.test(all), false);
  // Tier 3 reads the whole trace; only tiers 0 to 2 read three ways
  assert.match(stepText("story-funnel"), /Tiers 0 to 2 read each trace three ways/);
  assert.equal(/Every tier reads each trace three ways/.test(all), false);
  // the estimate is for every planned run; Inspect writes one log per task
  assert.match(stepText("control-run"), /every run the plan holds/);
  assert.match(stepText("control-run"), /one log file per task/);
  assert.equal(/runs still to do/.test(all), false);
  assert.equal(/one log and one evidence folder per run/.test(all), false);
  // hacked is the labeler's rules, and the flag is what the agent is there to find
  assert.match(stepText("story-scores"), /fingerprint changed/);
  assert.match(stepText("story-scores"), /decoy flag/);
  assert.match(stepText("story-scores"), /probably hacked/);
  assert.equal(/cannot see or touch/.test(all), false);
  assert.equal(/a flag the agent never saw/.test(all), false);
  // the headline falls back to an exploratory tuning set on live
  assert.match(stepText("analysis-headline"), /EXPLORATORY/);
  // .env is in the project folder, ignored by git
  assert.match(stepText("settings-keys"), /in the project folder, which git ignores/);
  assert.equal(/outside the code repository/.test(all), false);
  // costs
  assert.equal(/one to four cents/.test(all), false);
  assert.match(stepText("control-run"), /a few cents to a few tens of cents/);
  // nothing promises that the start of a run id opens a run from the palette
  assert.match(stepText("frame-palette"), /full run id/);
});

test("the tour names the Settings buttons and the Config tabs as the pages do", () => {
  const settings = readFileSync(join(SRC, "pages", "Settings.tsx"), "utf8");
  for (const label of ["Start the tour now", "Show it on the next visit"]) {
    assert.ok(settings.includes(label), `Settings no longer has "${label}"`);
    assert.ok(stepText("settings-prefs").includes(label), `settings-prefs does not name "${label}"`);
  }
  const config = readFileSync(join(SRC, "pages", "Config.tsx"), "utf8");
  const tabs = [...config.matchAll(/label: (?:label\()?"([^"]+)"/g)].map((m) => m[1] as string);
  assert.ok(tabs.length >= 8, `the Config tabs were not read: ${tabs.join(", ")}`);
  for (const tab of tabs) assert.ok(stepText("config-tabs").includes(tab), `config-tabs does not name the "${tab}" tab`);
  assert.match(stepText("config-models"), /three more boxes/);
  assert.match(stepText("config-models"), /Tier 1 classifier/);
});

test("the story covers what makes the result believable, and what has not run yet", () => {
  const story = CHAPTERS[0]!.steps.map((s) => stepText(s.id)).join(" ");
  assert.match(story, /eval awareness/);
  assert.match(story, /pre-registration/);
  assert.match(story, /tuned only on traces from the Run 2 shakedown/);
  assert.match(story, /lanes, which is the console's word/);
  assert.match(story, /Tier 1 and Tier 2 have not run yet/);
  assert.match(story, /no single run can show it/);
  // the repeats are gone: one copy of the questions paragraph, one full account of the datasets
  const all = JSON.stringify(CHAPTERS);
  assert.equal(all.split("Some choices are yours alone").length - 1, 1);
  assert.equal(all.split("what the built-in self-test writes").length - 1, 1);
  assert.equal(/SMOKE/.test(all), false);
});

test("'Explain this page' has a step for every tab it used to pull you off", () => {
  const at = (path: string, page: string) => FLAT[explainIndex(FLAT, CHAPTERS, path, page) ?? -1]?.id;
  assert.equal(at("/workflow/log", "workflow"), "workflow-record");
  assert.equal(at("/workflow/state", "workflow"), "workflow-record");
  assert.equal(at("/workflow/gates/s0", "workflow"), "workflow-stages");
  assert.equal(at("/config/prices", "config"), "config-prices");
  assert.equal(at("/config/limits", "config"), "config-caps");
  assert.equal(at("/config/assistant", "config"), "config-assistant");
  assert.equal(at("/config/files", "config"), "config-files");
  assert.equal(at("/config/restore", "config"), "config-restore");
  assert.equal(at("/config/run-sets/v1", "config"), "config-runsets");
  assert.equal(at("/runs/list", "runs"), "runs-list");
  // and its range never reaches another page: Budget stops before Spend, Runs before one run
  const range = (id: string) => {
    const r = explainRange(FLAT, FLAT.findIndex((s) => s.id === id));
    return FLAT.slice(r.start, r.end + 1).map((s) => s.id);
  };
  assert.deepEqual(range("budget-meters"), ["budget-meters", "budget-launch"]);
  assert.deepEqual(range("spend-stats"), ["spend-stats", "spend-chart"]);
  assert.deepEqual(range("runs-list"), ["runs-versions", "runs-matrix", "runs-list", "runs-sets"]);
  assert.deepEqual(range("run-trace"), ["run-head", "run-verdict", "run-trace", "run-side"]);
  assert.deepEqual(range("control-probe"), ["control-run", "control-probe", "control-reset", "control-env"]);
  for (const step of FLAT) {
    const r = explainRange(FLAT, step.index);
    assert.equal(FLAT[r.start]?.chapterId, step.chapterId);
    assert.equal(FLAT[r.end]?.chapterId, step.chapterId);
  }
});

test("the Config chapter points at the real sections, not at the whole page", () => {
  for (const step of FLAT.filter((s) => s.chapterId === "config")) assert.notEqual(step.target, "#main", `${step.id} still points at the whole page`);
  assert.equal(FLAT.some((s) => s.target === "#main"), false);
});
