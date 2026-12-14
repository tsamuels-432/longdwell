/* The tour engine: pure logic, no DOM and no React, so `node --test` can run it as it is.

     flatten            chapters -> one numbered list of steps
     selectorFor        a step's target -> a CSS selector
     resolveTarget      found / missing / none, through a query function the caller passes in
     routeMatches …     which page a step is told on, and which step explains the page you are on
     move, chapterStart where Next, Back and the chapter menu go
     explainRange       the steps "Explain this page" walks: one page's part of a chapter, never beyond
     progressLabel      "Step 7 of 42 · Chapter 3: Run a study"
     readingMinutes     how long a chapter takes to read, for the chapter menu
     placePopover       where the card goes beside the spotlight (or as a sheet at phone width)
     seen / resume      first-visit autostart and picking up after a reload (and in which scope)
     withoutTourParam   the URL once `?tour=` has been read, so a reload does not start over */

import type { FlatStep, Placement, Rect, Size, StepRange, StorageLike, TourChapter, TourStep } from "./types";

export const SEEN_KEY = "tour:seen";
export const RESUME_KEY = "tour:at";
export const SCOPE_KEY = "tour:scope";

// ------------------------------------------------------------------------------------ the list

export function flatten(chapters: TourChapter[]): FlatStep[] {
  const out: FlatStep[] = [];
  chapters.forEach((chapter, chapterIndex) => {
    chapter.steps.forEach((step, indexInChapter) => {
      out.push({
        ...step,
        index: out.length,
        chapterId: chapter.id,
        chapterTitle: chapter.title,
        chapterIndex,
        indexInChapter,
        chapterLength: chapter.steps.length,
      });
    });
  });
  return out;
}

/** Problems in a script, as sentences. An empty list means it can be shipped. */
export function validate(chapters: TourChapter[]): string[] {
  const problems: string[] = [];
  const stepIds = new Set<string>();
  const chapterIds = new Set<string>();
  if (!chapters.length) problems.push("the tour has no chapters");
  for (const chapter of chapters) {
    if (chapterIds.has(chapter.id)) problems.push(`chapter id used twice: ${chapter.id}`);
    chapterIds.add(chapter.id);
    if (!chapter.title.trim()) problems.push(`chapter ${chapter.id} has no title`);
    if (!chapter.steps.length) problems.push(`chapter ${chapter.id} has no steps`);
    for (const step of chapter.steps) {
      if (stepIds.has(step.id)) problems.push(`step id used twice: ${step.id}`);
      stepIds.add(step.id);
      if (!step.title.trim()) problems.push(`step ${step.id} has no title`);
      if (!paragraphs(step.body).length) problems.push(`step ${step.id} has no text`);
      if (step.route !== undefined && !step.route.startsWith("/")) problems.push(`step ${step.id}: route must start with /`);
      if (step.route?.includes("?")) problems.push(`step ${step.id}: route must not carry a query (use params)`);
      if (step.target !== undefined && !step.target.trim()) problems.push(`step ${step.id}: empty target`);
      for (const also of step.alsoOn ?? []) {
        if (!also.startsWith("/") || also.includes("?") || also.includes("$")) problems.push(`step ${step.id}: alsoOn must be plain paths starting with /`);
      }
      if (step.alsoOn?.length && step.route === undefined) problems.push(`step ${step.id}: alsoOn needs a route`);
    }
  }
  return problems;
}

export function paragraphs(body: string | string[]): string[] {
  return (Array.isArray(body) ? body : [body]).map((p) => p.trim()).filter(Boolean);
}

// ------------------------------------------------------------------------------------- targets

/** A `data-tour` name becomes an attribute selector; anything starting with `#`, `.` or `[` is
    already a selector and is used as written. */
export function selectorFor(target: string | undefined): string | null {
  const t = target?.trim();
  if (!t) return null;
  if (t.startsWith("#") || t.startsWith(".") || t.startsWith("[")) return t;
  return `[data-tour="${t.replace(/["\\]/g, "\\$&")}"]`;
}

export type TargetState<E> = { status: "none"; element: null } | { status: "found"; element: E } | { status: "missing"; element: null };

/** Look a step's target up. `query` returns every match in document order; `visible` says whether
    one is really on screen (has a box). The first visible match wins. A selector the browser
    rejects counts as missing: a typo in the script must never break the tour. */
export function resolveTarget<E>(step: Pick<TourStep, "target">, query: (selector: string) => E[], visible: (element: E) => boolean = () => true): TargetState<E> {
  const selector = selectorFor(step.target);
  if (!selector) return { status: "none", element: null };
  let matches: E[];
  try {
    matches = query(selector);
  } catch {
    return { status: "missing", element: null };
  }
  const element = matches.find((m) => visible(m));
  return element === undefined ? { status: "missing", element: null } : { status: "found", element };
}

// -------------------------------------------------------------------------------------- routes

function segmentsOf(path: string): string[] {
  return path.split("?")[0]!.split("/").filter(Boolean);
}

/** Names in a route that are filled in when the step opens ("$exampleRun"). */
export function routeVariables(route: string | undefined): string[] {
  return route ? segmentsOf(route).filter((s) => s.startsWith("$")).map((s) => s.slice(1)) : [];
}

/** Put looked-up values into a route. Null when one is not known (the step then stays on the page
    you are on and says what would be there). */
export function fillRoute(route: string, values: Record<string, string | null | undefined>): string | null {
  const out: string[] = [];
  for (const segment of segmentsOf(route)) {
    if (!segment.startsWith("$")) {
      out.push(segment);
      continue;
    }
    const value = values[segment.slice(1)];
    if (!value) return null;
    out.push(encodeURIComponent(value));
  }
  return `/${out.join("/")}`;
}

/** Whether `pathname` is the page a route names. A `$variable` segment matches any one segment. */
export function routeMatches(route: string, pathname: string): boolean {
  const want = segmentsOf(route);
  const have = segmentsOf(pathname);
  if (want.length !== have.length) return false;
  return want.every((segment, i) => segment.startsWith("$") || segment === have[i]);
}

/** How well a route describes a path: -1 if it does not, else the number of segments it pins down
    (so "/runs/run/$exampleRun" beats "/runs" for a run page). */
function routeScore(route: string, pathname: string): number {
  const want = segmentsOf(route);
  const have = segmentsOf(pathname);
  if (want.length > have.length) return -1;
  let score = 0;
  for (let i = 0; i < want.length; i += 1) {
    const segment = want[i]!;
    if (segment.startsWith("$")) score += 1;
    else if (segment === have[i]) score += 2;
    else return -1;
  }
  // an exact-length match is better than a prefix
  return score * 2 + (want.length === have.length ? 1 : 0);
}

/** Whether `pathname` is the route's page or a page under it ("/workflow" covers
    "/workflow/gates/v1"). "/" covers only itself. */
export function routeCovers(route: string, pathname: string): boolean {
  if (segmentsOf(route).length === 0) return segmentsOf(pathname).length === 0;
  return routeScore(route, pathname) >= 0;
}

/** Whether a step is at home on `pathname`: its own route, or one of the other pages it says its
    target is also on (`alsoOn`). The tour does not move you off such a page. */
export function stepIsAt(step: Pick<TourStep, "route" | "alsoOn">, pathname: string): boolean {
  if (step.route === undefined) return true;
  return routeMatches(step.route, pathname) || (step.alsoOn ?? []).some((route) => routeMatches(route, pathname));
}

/** "Explain this page": the step to open for the page at `pathname`. The best-matching route wins
    (the first such step; a step's `alsoOn` pages count as its own); failing that, the first step of
    a chapter that lists `pageId`; else null, and there is nothing to explain. */
export function explainIndex(steps: FlatStep[], chapters: TourChapter[], pathname: string, pageId: string | undefined): number | null {
  let best = -1;
  let bestScore = 0;
  for (const step of steps) {
    if (step.route === undefined) continue;
    for (const route of [step.route, ...(step.alsoOn ?? [])]) {
      // "/" only ever explains the overview itself
      if (segmentsOf(route).length === 0 && segmentsOf(pathname).length !== 0) continue;
      const score = segmentsOf(route).length === 0 ? 1 : routeScore(route, pathname);
      if (score > bestScore) {
        best = step.index;
        bestScore = score;
      }
    }
  }
  if (best >= 0) return best;
  if (pageId) {
    const chapter = chapters.find((c) => c.pages.includes(pageId));
    if (chapter) return chapterStart(steps, chapter.id);
  }
  return null;
}

/** Which page of the console a step is told on: the first path segment, or the first two for a
    page that sits three deep ("/runs/run/$exampleRun" is the run page, not the Runs page). */
function pageKey(step: Pick<TourStep, "route">): string | null {
  if (step.route === undefined) return null;
  const segments = segmentsOf(step.route);
  return segments.length >= 3 ? `${segments[0]}/${segments[1]}` : (segments[0] ?? "");
}

/** The steps "Explain this page" walks, given the one it opened on: the unbroken run of steps in
    the same chapter that are told on the same page (its tabs included; a step with no route of its own
    belongs to whatever is beside it). So explaining Budget stops before Spend, explaining Runs stops
    before the page of one run, and nothing in the range ever leads to another page of the console. */
export function explainRange(steps: FlatStep[], index: number): StepRange {
  const at = steps[clampIndex(steps, index)];
  if (!at) return { start: 0, end: 0 };
  const page = pageKey(at);
  const same = (step: FlatStep | undefined) => step !== undefined && step.chapterId === at.chapterId && (page === null || pageKey(step) === null || pageKey(step) === page);
  let start = at.index;
  let end = at.index;
  while (same(steps[start - 1])) start -= 1;
  while (same(steps[end + 1])) end += 1;
  return { start, end };
}

// ---------------------------------------------------------------------------------- moving about

export function clampIndex(steps: FlatStep[], index: number): number {
  if (!steps.length || !Number.isFinite(index)) return 0;
  return Math.min(steps.length - 1, Math.max(0, Math.trunc(index)));
}

/** Next (+1) or Back (-1). Stays put at either end; with a range (an explained page), at either
    end of the range. */
export function move(steps: FlatStep[], index: number, delta: 1 | -1, range: StepRange | null = null): number {
  const next = clampIndex(steps, index + delta);
  return range ? Math.min(range.end, Math.max(range.start, next)) : next;
}

export function chapterStart(steps: FlatStep[], chapterId: string): number | null {
  const first = steps.find((s) => s.chapterId === chapterId);
  return first ? first.index : null;
}

export function indexOfStep(steps: FlatStep[], stepId: string | null | undefined): number | null {
  if (!stepId) return null;
  const found = steps.find((s) => s.id === stepId);
  return found ? found.index : null;
}

export function isLast(steps: FlatStep[], index: number): boolean {
  return index >= steps.length - 1;
}

export function isLastOfChapter(steps: FlatStep[], index: number): boolean {
  const step = steps[index];
  return !step || step.indexInChapter === step.chapterLength - 1;
}

/** "Step 7 of 42 · Chapter 3: Run a study". */
export function progressLabel(steps: FlatStep[], index: number): string {
  const step = steps[clampIndex(steps, index)];
  if (!step) return "";
  return `Step ${step.index + 1} of ${steps.length} · Chapter ${step.chapterIndex + 1}: ${step.chapterTitle}`;
}

/** "Explaining this page · step 2 of 3 · Budget and spend": the count is of the explained range. */
export function explainLabel(steps: FlatStep[], index: number, range: StepRange): string {
  const step = steps[clampIndex(steps, index)];
  if (!step) return "";
  return `Explaining this page · step ${step.index - range.start + 1} of ${range.end - range.start + 1} · ${step.chapterTitle}`;
}

/** Words in a chapter (everything the card shows for its steps). */
export function chapterWords(chapter: TourChapter): number {
  const count = (text: string | undefined) => (text ? text.trim().split(/\s+/).filter(Boolean).length : 0);
  return chapter.steps.reduce((n, step) => n + count(step.title) + paragraphs(step.body).reduce((m, p) => m + count(p), 0) + count(step.why) + count(step.tryIt), 0);
}

/** Minutes to read a chapter at an unhurried 200 words a minute, at least one. */
export function readingMinutes(chapter: TourChapter): number {
  return Math.max(1, Math.round(chapterWords(chapter) / 200));
}

// ----------------------------------------------------------------------------------- placement

export const PHONE_WIDTH = 640;
const GAP = 12;
const EDGE = 8;

function clamp(value: number, min: number, max: number): number {
  return Math.max(min, Math.min(max, value));
}

/** Where the card goes.
      no target            centered
      phone width          a sheet across the bottom, or across the top when the target starts low
      otherwise            below, above, right or left of the target, whichever has room (in that
                           order of preference); when nothing has room (the target fills the
                           window) the card sits inside the bottom-right corner
    The result is always inside the viewport. */
export function placePopover(target: Rect | null, card: Size, viewport: Size): Placement {
  const maxLeft = Math.max(EDGE, viewport.width - card.width - EDGE);
  const maxTop = Math.max(EDGE, viewport.height - card.height - EDGE);
  if (viewport.width < PHONE_WIDTH) {
    // by where the target starts, not its middle: a tall target brought to the top of the page keeps
    // its beginning in view above a bottom sheet
    const low = target !== null && target.top > viewport.height * 0.45;
    return low ? { left: 0, top: 0, side: "sheet-top" } : { left: 0, top: Math.max(0, viewport.height - card.height), side: "sheet-bottom" };
  }
  if (!target) {
    return { left: clamp((viewport.width - card.width) / 2, EDGE, maxLeft), top: clamp((viewport.height - card.height) / 2, EDGE, maxTop), side: "center" };
  }
  // the part of the target that is on screen
  const t = {
    left: clamp(target.left, 0, viewport.width),
    top: clamp(target.top, 0, viewport.height),
    right: clamp(target.left + target.width, 0, viewport.width),
    bottom: clamp(target.top + target.height, 0, viewport.height),
  };
  const centerX = clamp((t.left + t.right) / 2 - card.width / 2, EDGE, maxLeft);
  const centerY = clamp((t.top + t.bottom) / 2 - card.height / 2, EDGE, maxTop);
  if (viewport.height - t.bottom >= card.height + GAP + EDGE) return { left: centerX, top: t.bottom + GAP, side: "bottom" };
  if (t.top >= card.height + GAP + EDGE) return { left: centerX, top: t.top - GAP - card.height, side: "top" };
  if (viewport.width - t.right >= card.width + GAP + EDGE) return { left: t.right + GAP, top: centerY, side: "right" };
  if (t.left >= card.width + GAP + EDGE) return { left: t.left - GAP - card.width, top: centerY, side: "left" };
  return { left: maxLeft - EDGE, top: maxTop - EDGE, side: "inside" };
}

/** The spotlight box: the target grown by a small margin and cut to the viewport. Null when the
    target is entirely off screen. */
export function spotlightRect(target: Rect, viewport: Size, pad = 4): Rect | null {
  const left = Math.max(0, target.left - pad);
  const top = Math.max(0, target.top - pad);
  const right = Math.min(viewport.width, target.left + target.width + pad);
  const bottom = Math.min(viewport.height, target.top + target.height + pad);
  if (right - left < 1 || bottom - top < 1) return null;
  return { left, top, width: right - left, height: bottom - top };
}

// --------------------------------------------------------------------------------- persistence

function safeGet(storage: StorageLike | null | undefined, key: string): string | null {
  try {
    return storage?.getItem(key) ?? null;
  } catch {
    return null;
  }
}

function safeSet(storage: StorageLike | null | undefined, key: string, value: string | null): void {
  try {
    if (value === null) storage?.removeItem(key);
    else storage?.setItem(key, value);
  } catch {
    /* storage blocked: the tour still works, it just cannot remember */
  }
}

/** Seen once any value is stored, except "false": the Settings page writes that to ask for the tour
    to open again on the next visit. */
export function hasSeen(storage: StorageLike | null | undefined): boolean {
  const value = safeGet(storage, SEEN_KEY);
  return value !== null && value !== "false";
}

export function markSeen(storage: StorageLike | null | undefined): void {
  safeSet(storage, SEEN_KEY, "1");
}

export function forgetSeen(storage: StorageLike | null | undefined): void {
  safeSet(storage, SEEN_KEY, null);
}

/** What the `?tour=` URL parameter asks for: nothing, "do not start", or a start (from the top, or
    from a chapter id). */
export type TourParam = { kind: "absent" } | { kind: "off" } | { kind: "start"; chapterId: string | null };

export function readTourParam(value: string | null): TourParam {
  if (value === null) return { kind: "absent" };
  const v = value.trim().toLowerCase();
  if (v === "0" || v === "off" || v === "no") return { kind: "off" };
  if (v === "" || v === "1" || v === "start" || v === "yes") return { kind: "start", chapterId: null };
  return { kind: "start", chapterId: value.trim() };
}

/** Whether the tour opens by itself on this page load. It does on a first visit; never for an
    automated browser (test scripts would otherwise meet it on every fresh profile), unless the URL
    asks; and never when the URL says `tour=0`. */
export function shouldAutostart(opts: { storage: StorageLike | null | undefined; param: TourParam; automated: boolean }): boolean {
  if (opts.param.kind === "off") return false;
  if (opts.param.kind === "start") return true;
  if (opts.automated) return false;
  return !hasSeen(opts.storage);
}

/** A reload in the middle of the tour picks up at the same step (kept per tab). */
export function saveResume(storage: StorageLike | null | undefined, stepId: string | null): void {
  safeSet(storage, RESUME_KEY, stepId);
}

export function readResume(storage: StorageLike | null | undefined, steps: FlatStep[]): number | null {
  return indexOfStep(steps, safeGet(storage, RESUME_KEY));
}

/** What a resumed tour needs besides the step: whether it was an explained page (so "Done" stays
    "Done" after a reload) and the page it was asked to stay on. */
export interface ResumeScope {
  scope: "all" | "chapter";
  stay: string | null;
}

export function saveScope(storage: StorageLike | null | undefined, scope: ResumeScope | null): void {
  safeSet(storage, SCOPE_KEY, scope && scope.scope === "chapter" ? JSON.stringify({ scope: "chapter", stay: scope.stay }) : null);
}

export function readScope(storage: StorageLike | null | undefined): ResumeScope {
  const raw = safeGet(storage, SCOPE_KEY);
  if (!raw) return { scope: "all", stay: null };
  try {
    const value = JSON.parse(raw) as { scope?: unknown; stay?: unknown };
    if (value.scope === "chapter") return { scope: "chapter", stay: typeof value.stay === "string" ? value.stay : null };
  } catch {
    /* an old or damaged value: the whole tour */
  }
  return { scope: "all", stay: null };
}

/** The query string with `tour=` taken out, or null when it is not there. Once the parameter has
    been read it is removed from the address, so a reload resumes where you are and does not start again. */
export function withoutTourParam(search: string): string | null {
  const query = search.startsWith("?") ? search.slice(1) : search;
  const kept = query.split("&").filter((part) => part !== "" && part !== "tour" && !part.startsWith("tour="));
  if (kept.length === query.split("&").filter((part) => part !== "").length) return null;
  return kept.length ? `?${kept.join("&")}` : "";
}
