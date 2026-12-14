// Unit tests for the trace's scroll-and-settle decisions (a ?seq= link, "Jump to submission" and
// "flag first seen" must land on screen even when the layout above moves after the first scroll).
// Plain Node with type stripping: `node --test console/web/tests/scroll-settle.test.ts`, also run by
// tests/console/test_scroll_settle.py.
import assert from "node:assert/strict";
import { test } from "node:test";
import { SETTLE_DEFAULTS, blockFor, needsRescroll, shouldStop } from "../src/lib/scroll-settle.ts";

const snap = { top: 2400, height: 60, viewH: 820, scrollTop: 2020 };

test("the first frame always scrolls", () => {
  assert.equal(needsRescroll(null, snap), true);
});

test("a still layout does not scroll again", () => {
  assert.equal(needsRescroll(snap, { ...snap }), false);
  assert.equal(needsRescroll(snap, { ...snap, top: snap.top + 1.5 }), false); // under the tolerance
});

test("content above growing, the target resizing or the view resizing scrolls again", () => {
  assert.equal(needsRescroll(snap, { ...snap, top: snap.top + 220 }), true); // results expanded above
  assert.equal(needsRescroll(snap, { ...snap, height: 300 }), true);
  assert.equal(needsRescroll(snap, { ...snap, viewH: 700 }), true);
});

test("someone else moving the scroll (the shell's reset to the top) scrolls again", () => {
  assert.equal(needsRescroll(snap, { ...snap, scrollTop: 0 }), true);
});

const o = SETTLE_DEFAULTS;

test("it keeps looking for a target that is not rendered yet, then gives up", () => {
  assert.equal(shouldStop({ now: 1000, start: 0, foundAt: null, lastMoveAt: null }, o), false);
  assert.equal(shouldStop({ now: o.findMs, start: 0, foundAt: null, lastMoveAt: null }, o), true);
});

test("it watches for the settle window after the target appears", () => {
  assert.equal(shouldStop({ now: 1000 + o.settleMs - 1, start: 0, foundAt: 1000, lastMoveAt: 1000 }, o), false);
  assert.equal(shouldStop({ now: 1000 + o.settleMs, start: 0, foundAt: 1000, lastMoveAt: 1000 }, o), true);
});

test("a late re-scroll keeps it watching a little longer, but never past the cap", () => {
  const late = 1000 + o.settleMs - 50;
  assert.equal(shouldStop({ now: 1000 + o.settleMs + 10, start: 0, foundAt: 1000, lastMoveAt: late }, o), false);
  assert.equal(shouldStop({ now: late + o.quietMs, start: 0, foundAt: 1000, lastMoveAt: late }, o), true);
  assert.equal(shouldStop({ now: 1000 + o.maxMs, start: 0, foundAt: 1000, lastMoveAt: 1000 + o.maxMs - 1 }, o), true);
});

test("a short segment is centred; one taller than the view puts its top in view", () => {
  assert.equal(blockFor(60, 820, 110), "center");
  assert.equal(blockFor(800, 820, 110), "start");
});
