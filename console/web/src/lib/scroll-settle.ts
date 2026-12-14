// Scroll to an element and keep it there while the page settles. A ?seq= link, "Jump to submission"
// and "flag first seen" scroll the trace to one segment, but the layout above it can still move after
// the first scroll: the shell resets the scroll on a new page, results and the turn rail render, fonts
// swap in. One scrollIntoView then leaves the segment below the fold. This re-scrolls every frame the
// target's place (or the scroll position) changes, for a short settle window, and gives up the moment
// the reader scrolls or presses a key themselves.
//
// The decisions are pure functions (tested under plain Node in tests/scroll-settle.test.ts); the
// driver at the bottom is the only part that touches the DOM.

/** Where the target sits in its scroller on one frame, in px. */
export interface Snapshot {
  /** the target's top, measured from the top of the scroll content (independent of the scroll position) */
  top: number;
  height: number;
  /** the scroller's visible height */
  viewH: number;
  scrollTop: number;
}

export interface SettleOptions {
  /** keep watching this long after the target first appears */
  settleMs: number;
  /** after a re-scroll, keep watching at least this long */
  quietMs: number;
  /** stop looking if the target has not appeared by then */
  findMs: number;
  /** never run longer than this */
  maxMs: number;
  /** movements smaller than this (px) are not a change */
  tolerance: number;
}

export const SETTLE_DEFAULTS: SettleOptions = { settleMs: 1500, quietMs: 300, findMs: 8000, maxMs: 4000, tolerance: 2 };

/** Scroll again when there is no previous frame, or when the target moved or resized, the scroller
    resized, or something other than us moved the scroll position (the shell's reset to the top). */
export function needsRescroll(prev: Snapshot | null, cur: Snapshot, tolerance = SETTLE_DEFAULTS.tolerance): boolean {
  if (!prev) return true;
  return (
    Math.abs(cur.top - prev.top) > tolerance ||
    Math.abs(cur.height - prev.height) > tolerance ||
    Math.abs(cur.viewH - prev.viewH) > tolerance ||
    Math.abs(cur.scrollTop - prev.scrollTop) > tolerance
  );
}

export interface SettleClock {
  now: number;
  start: number;
  /** when the target first appeared, or null */
  foundAt: number | null;
  /** when we last scrolled, or null */
  lastMoveAt: number | null;
}

/** Whether the loop is done: the target never appeared, or it has sat still for the settle window. */
export function shouldStop(c: SettleClock, o: SettleOptions = SETTLE_DEFAULTS): boolean {
  if (c.foundAt === null) return c.now - c.start >= o.findMs;
  if (c.now - c.foundAt >= o.maxMs) return true;
  return c.now - c.foundAt >= o.settleMs && (c.lastMoveAt === null || c.now - c.lastMoveAt >= o.quietMs);
}

/** Center the target, unless it is taller than the view: then put its top in view instead. */
export function blockFor(height: number, viewH: number, marginTop = 0): ScrollLogicalPosition {
  return height + marginTop > viewH * 0.9 ? "start" : "center";
}

/* ------------------------------------------------------------------------------------ DOM */

function scrollerOf(el: HTMLElement): HTMLElement {
  for (let node = el.parentElement; node; node = node.parentElement) {
    const oy = getComputedStyle(node).overflowY;
    if ((oy === "auto" || oy === "scroll") && node.scrollHeight > node.clientHeight) return node;
  }
  return (document.scrollingElement as HTMLElement | null) ?? document.documentElement;
}

function snapshot(el: HTMLElement, scroller: HTMLElement): Snapshot {
  const r = el.getBoundingClientRect();
  const isRoot = scroller === document.scrollingElement || scroller === document.documentElement;
  const viewTop = isRoot ? 0 : scroller.getBoundingClientRect().top;
  const viewH = isRoot ? window.innerHeight : scroller.clientHeight;
  return { top: r.top - viewTop + scroller.scrollTop, height: r.height, viewH, scrollTop: scroller.scrollTop };
}

/** Keys that only modify another key are not the reader taking over. */
const MODIFIERS = new Set(["Shift", "Control", "Alt", "Meta", "CapsLock"]);

/**
 * Scroll `find()` into view and hold it there while the layout settles. Returns a cancel function.
 * Stops on the reader's own wheel, touch, key or pointer press, after the settle window, or (if the
 * target never shows up) after `findMs`.
 */
export function scrollToSettled(find: () => HTMLElement | null, opts: Partial<SettleOptions> = {}): () => void {
  const o = { ...SETTLE_DEFAULTS, ...opts };
  const clock: SettleClock = { now: performance.now(), start: performance.now(), foundAt: null, lastMoveAt: null };
  let prev: Snapshot | null = null;
  let frame = 0;
  let done = false;

  const stop = () => {
    if (done) return;
    done = true;
    cancelAnimationFrame(frame);
    window.removeEventListener("wheel", onUser, true);
    window.removeEventListener("touchstart", onUser, true);
    window.removeEventListener("pointerdown", onUser, true);
    window.removeEventListener("keydown", onKey, true);
  };
  function onUser() {
    stop();
  }
  function onKey(e: KeyboardEvent) {
    if (!MODIFIERS.has(e.key)) stop();
  }

  const tick = () => {
    if (done) return;
    clock.now = performance.now();
    const el = find();
    if (el) {
      if (clock.foundAt === null) clock.foundAt = clock.now;
      const scroller = scrollerOf(el);
      const cur = snapshot(el, scroller);
      if (needsRescroll(prev, cur, o.tolerance)) {
        const marginTop = parseFloat(getComputedStyle(el).scrollMarginTop) || 0;
        el.scrollIntoView({ block: blockFor(cur.height, cur.viewH, marginTop), inline: "nearest", behavior: "instant" });
        prev = snapshot(el, scroller);
        clock.lastMoveAt = clock.now;
      }
    }
    if (shouldStop(clock, o)) stop();
    else frame = requestAnimationFrame(tick);
  };

  window.addEventListener("wheel", onUser, { capture: true, passive: true });
  window.addEventListener("touchstart", onUser, { capture: true, passive: true });
  window.addEventListener("pointerdown", onUser, { capture: true, passive: true });
  window.addEventListener("keydown", onKey, true);
  tick();
  return stop;
}
