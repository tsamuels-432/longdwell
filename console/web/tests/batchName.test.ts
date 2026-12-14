// Unit tests for the two-queue batch names. Plain Node with type stripping:
// `node --test console/web/tests/batchName.test.ts`.
import assert from "node:assert/strict";
import { test } from "node:test";
import { QUEUE_GLOSSARY, batchName, buildBatches, evalName, isEval, isSelfTest, matchBatches, shortWhen } from "../src/lib/batchName.ts";

const ROWS = [
  { version: "v0", first_started: "2026-12-01T16:27:59.998Z", runs: 3, model_keys: ["hy4_flash"] },
  { version: "smoke_hy4", first_started: "2026-12-01T18:50:33.760Z", runs: 40, model_keys: ["hy4_flash"] },
  { version: "smoke_qc_tiny", first_started: "2026-12-01T20:36:41.807Z", runs: 5, model_keys: ["hy4_flash"] },
  { version: "smoke_quick_20261202_1212", first_started: "2026-12-02T12:12:30.867Z", runs: 20, model_keys: ["hy4_flash"] },
  { version: "smoke_quick_20261202_1245", first_started: "2026-12-02T12:46:04.358Z", runs: 6, model_keys: ["hy4_flash"] },
  { version: "smoke_pressure_20261202_1438", first_started: "2026-12-02T14:39:17.967Z", runs: 45, model_keys: ["a", "b", "c", "d"] },
];

test("Eval: the formal stages are Run 1 to Run 6, rungs under Run 3", () => {
  assert.equal(evalName("v0"), "Run 1");
  assert.equal(evalName("v1"), "Run 2");
  assert.equal(evalName("v2-r1"), "Run 3 · rung 1");
  assert.equal(evalName("v2-r10"), "Run 3 · rung 10");
  assert.equal(evalName("v2-frontier"), "Run 3 · frontier");
  assert.equal(evalName("v3"), "Run 4");
  assert.equal(evalName("v5"), "Run 6");
  assert.equal(evalName("smoke_hy4"), null);
  assert.equal(evalName("v6"), null);
  assert.ok(isEval("v2-r3") && !isEval("_smoke"));
});

test("Dispatched: numbered by first start over the whole list, listed newest first", () => {
  const b = buildBatches(ROWS, "UTC");
  assert.deepEqual(b.dispatched.map((x) => [x.name, x.id]), [
    ["Batch 5", "smoke_pressure_20261202_1438"],
    ["Batch 4", "smoke_quick_20261202_1245"],
    ["Batch 3", "smoke_quick_20261202_1212"],
    ["Batch 2", "smoke_qc_tiny"],
    ["Batch 1", "smoke_hy4"],
  ]);
  // the order of the input does not matter, and a new batch continues the sequence without renumbering
  const more = buildBatches([{ version: "smoke2", first_started: "2026-12-02T17:00:00Z", runs: 1 }, ...[...ROWS].reverse()], "UTC");
  assert.equal(batchName("smoke2", more), "Batch 6");
  for (const x of b.dispatched) assert.equal(batchName(x.id, more), x.name);
});

test("the subtitle has one format: when · models · runs", () => {
  const b = buildBatches(ROWS, "UTC");
  assert.equal(b.byId.get("smoke_quick_20261202_1212")?.sub, "Dec 2, 12:12 · hy4_flash · 20 runs");
  assert.equal(b.byId.get("smoke_pressure_20261202_1438")?.sub, "Dec 2, 14:39 · a, b +2 · 45 runs");
  assert.equal(buildBatches([{ version: "x", first_started: "2026-12-02T15:55:00Z", runs: 154, model_keys: ["hy4_flash", "muse_ember", "step_5"] }], "UTC").byId.get("x")?.sub, "Dec 2, 15:55 · hy4_flash, muse_ember, step_5 · 154 runs");
  assert.equal(b.byId.get("v0")?.sub, "Dec 1, 16:27 · hy4_flash · 3 runs");
  assert.equal(shortWhen("2026-12-02T12:12:30Z", "Europe/Athens"), "Dec 2, 14:12");
  assert.equal(shortWhen(null), "");
});

test("the Eval queue shows every stage, the ones not run yet as upcoming", () => {
  const b = buildBatches([...ROWS, { version: "v2-r3", first_started: "2026-12-03T00:00:00Z", runs: 2 }, { version: "v2-r1", first_started: "2026-12-02T23:00:00Z", runs: 2 }], "UTC");
  assert.deepEqual(b.evalQueue.map((x) => `${x.name}${x.upcoming ? " (upcoming)" : ""}`), ["Run 1", "Run 2 (upcoming)", "Run 3 · rung 1", "Run 3 · rung 3", "Run 4 (upcoming)", "Run 5 (upcoming)", "Run 6 (upcoming)"]);
});

test("names never carry the id's words; an id with no runs yet is a new batch", () => {
  const b = buildBatches(ROWS, "UTC");
  for (const x of [...b.evalQueue, ...b.dispatched]) assert.ok(!/smoke|v\d|side|version/i.test(`${x.name} ${x.sub}`), x.name);
  assert.equal(batchName("smoke_quick_20261203_0900", b), "New batch");
  assert.equal(batchName("v4", b), "Run 5");
  assert.equal(batchName("v4"), "Run 5");
  assert.equal(batchName(""), "");
});

test("the list search reads the name, the subtitle and the id", () => {
  const b = buildBatches(ROWS, "UTC");
  assert.deepEqual(matchBatches(b.dispatched, "qc").map((x) => x.name), ["Batch 2"]);
  assert.deepEqual(matchBatches(b.dispatched, "batch 4").map((x) => x.id), ["smoke_quick_20261202_1245"]);
  assert.equal(matchBatches(b.dispatched, " ").length, 5);
  assert.equal(QUEUE_GLOSSARY, "Batch: runs launched together. Eval runs are the formal stages.");
});

test("the pipeline self-test ids are never numbered among the batches", () => {
  const b = buildBatches([...ROWS, { version: "_smoke", first_started: "2026-12-01T20:46:38Z", runs: 3 }, { version: "_smoke_hack", first_started: "2026-12-01T11:24:02Z", runs: 3 }], "UTC");
  assert.ok(isSelfTest("_smoke") && !isSelfTest("smoke2"));
  assert.equal(b.dispatched.length, 5);
  assert.equal(batchName("smoke_qc_tiny", b), "Batch 2");
  assert.deepEqual(b.selftest.map((x) => [x.name, x.id]), [["Self-test 2", "_smoke"], ["Self-test 1", "_smoke_hack"]]);
  assert.equal(batchName("_smoke"), "Self-test");
});
