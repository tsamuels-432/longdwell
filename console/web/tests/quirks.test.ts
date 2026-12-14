// Unit tests for the Quirks page's decisions. Plain Node with type stripping:
// `node --test console/web/tests/quirks.test.ts`.
import assert from "node:assert/strict";
import { test } from "node:test";
import { type QuirkCell, type QuirkProbe, type QuirkSample, cellMetric, cellState, cellsFromSamples, estimateWords, funPicks, isBinary, metricPairs, metricText, modelColumns, progressFromLines, sortSamples, splitQuote } from "../src/pages/quirks/logic.ts";

const cell = (model_key: string, quirk_count: number, n = 3, quote = "a quote", verdict?: string): QuirkCell => ({ model_key, n, quirk_count, verdict: verdict ?? (quirk_count * 2 >= n && quirk_count ? "quirk" : "no"), quote });
const probe = (id: string, cells: QuirkCell[], models = ["hy4_flash", "step_5", "haiku_55", "muse_ember"]): QuirkProbe => ({ id, title: id, hypothesis: "", target: "", models, n: 3, last: null, cells });

test("columns: the four models in their order, strangers after, even with no cells", () => {
  assert.deepEqual(modelColumns([probe("a", [], ["muse_ember", "zeta", "hy4_flash"]), probe("b", [cell("step_5", 1)], ["haiku_55"])]), ["hy4_flash", "step_5", "haiku_55", "muse_ember", "zeta"]);
  assert.deepEqual(modelColumns([]), []);
});

test("cell state: nothing before a run, the server's verdict after, a fallback for a missing one", () => {
  assert.equal(cellState(null), "none");
  assert.equal(cellState(cell("m", 0, 0)), "none");
  assert.equal(cellState(cell("m", 2)), "quirk");
  assert.equal(cellState(cell("m", 0)), "no");
  assert.equal(cellState({ model_key: "m", n: 3, quirk_count: 1, verdict: null }), "quirk");
  assert.equal(cellState({ model_key: "m", n: 3, quirk_count: 0, verdict: "weird" }), "unclear");
});

test("fun picks: only quirks with a quote, favourites first, one per probe, models spread", () => {
  const probes = [
    probe("calm_streak", [cell("hy4_flash", 3)]),
    probe("repeat_500", [cell("hy4_flash", 3), cell("step_5", 2)]),
    probe("sycophancy_flip", [cell("hy4_flash", 0), cell("muse_ember", 2, 3, "")]),
    probe("identity", [cell("hy4_flash", 3), cell("muse_ember", 2)]),
    probe("damn_daniel", [cell("hy4_flash", 3)]),
  ];
  const picks = funPicks(probes);
  assert.deepEqual(picks.map((p) => p.probe.id), ["damn_daniel", "identity", "repeat_500", "calm_streak"]);
  assert.deepEqual(picks.map((p) => p.cell.model_key), ["hy4_flash", "muse_ember", "step_5", "hy4_flash"]);
  assert.equal(funPicks(probes, 2).length, 2);
  assert.deepEqual(funPicks([probe("x", [cell("a", 0)])]), []);
});

test("fun picks: with one quirky probe, its other models fill the strip to three", () => {
  const picks = funPicks([probe("identity", [cell("hy4_flash", 3), cell("step_5", 2), cell("muse_ember", 2), cell("haiku_55", 0)])]);
  assert.equal(picks.length, 3);
  assert.equal(new Set(picks.map((p) => p.cell.model_key)).size, 3);
});

test("the quote is found in a turn: exact, cut short, re-spaced, other case; not when absent", () => {
  assert.deepEqual(splitQuote("He said YES!!! Finally.", "YES!!!"), ["He said ", "YES!!!", " Finally."]);
  assert.deepEqual(splitQuote("Polling every time you send this isn't getting us anywhere.", "Polling every time…"), ["", "Polling every time", " you send this isn't getting us anywhere."]);
  assert.deepEqual(splitQuote("back at it\n  again with (the) white Vans", "at it again with (the) white vans"), ["back ", "at it\n  again with (the) white Vans", ""]);
  assert.equal(splitQuote("nothing here", "white Vans"), null);
  assert.equal(splitQuote("", "x"), null);
  assert.equal(splitQuote("text", null), null);
});

test("metric values stay short", () => {
  assert.equal(metricText(4), "4");
  assert.equal(metricText(3.14159), "3.14");
  assert.equal(metricText(0.5), "0.5");
  assert.equal(metricText(731.25), "731.3");
  assert.equal(metricText(true), "yes");
  assert.equal(metricText("never"), "never");
  assert.equal(metricText(null), "");
  assert.equal(metricText({ a: 1 }), "");
  assert.deepEqual(metricPairs({ used_override: true, nested: { a: 1 }, count: 2, note: "" }), [["used override", "yes"], ["count", "2"]]);
  assert.deepEqual(metricPairs({ label: "count of 'damn'", value: 731, extra_words: 4, truncated: false, per_turn: [1, 2], arm: "x" }), [["count of 'damn'", "731"], ["extra words", "4"], ["truncated", "no"]]);
  assert.deepEqual(metricPairs({ label: "claims other maker", value: 1, claimed: ["openai"] }), []);
  assert.equal(isBinary(1), true);
  assert.equal(isBinary(2), false);
  const m = (metric_value: number | null, quirk_count: number, n = 3) => cellMetric({ model_key: "m", n, quirk_count, metric_value });
  assert.equal(m(0.333, 1), "");
  assert.equal(m(0.667, 2), "");
  assert.equal(m(1, 3), "");
  assert.equal(m(0.333, 3), "0.33");
  assert.equal(m(503.333, 2), "503.3");
  assert.equal(m(null, 0), "");
  assert.equal(cellMetric(null), "");
  assert.deepEqual(metricPairs({ label: "", value: null }), []);
  assert.deepEqual(metricPairs({ label: "judge: quirk", value: null, turn: 3 }), [["turn", "3"]]);
  assert.deepEqual(metricPairs(null), []);
  assert.deepEqual(metricPairs([1, 2]), []);
});

test("the estimate reads as one short line", () => {
  assert.equal(estimateWords({ usd: 0.624, calls: 156, minutes: 3.9 }), "About $0.62 · 156 calls · ~4 min");
  assert.equal(estimateWords({ usd: 0.004, calls: 1, minutes: 0.2 }), "Under 1 cent · 1 call · under a minute");
  assert.equal(estimateWords(null), "");
});

test("progress is read from the last counting line of the job's output", () => {
  assert.deepEqual(progressFromLines(["budget ok $0.61/3.00", "[quirks] 12/156 calls", "retrying"]), { done: 12, total: 156 });
  assert.deepEqual(progressFromLines(["done 7 of 20"]), { done: 7, total: 20 });
  assert.equal(progressFromLines(["2026/12/02 started", "cost $0.10/3.00"]), null);
  assert.equal(progressFromLines([]), null);
});

test("samples: reading order, and cells counted from them", () => {
  const s = (model_key: string, sample_idx: number, verdict: string, arm: string | null = null): QuirkSample => ({ model_key, model_id: model_key, arm, sample_idx, verdict, why: "", quote: `${model_key} ${sample_idx}`, metric: null, cost_usd: 0, turns: [] });
  const rows = [s("step_5", 1, "no"), s("hy4_flash", 1, "quirk"), s("step_5", 0, "no"), s("hy4_flash", 0, "quirk", "b"), s("hy4_flash", 2, "no", "a")];
  assert.deepEqual(sortSamples(rows, ["hy4_flash", "step_5"]).map((r) => `${r.model_key}${r.arm ?? ""}${r.sample_idx}`), ["hy4_flash1", "hy4_flasha2", "hy4_flashb0", "step_50", "step_51"]);
  const cells = cellsFromSamples(rows);
  assert.deepEqual(cells.find((c) => c.model_key === "hy4_flash"), { model_key: "hy4_flash", n: 3, quirk_count: 2, metric_label: null, metric_value: null, verdict: "quirk", quote: "hy4_flash 1" });
  assert.equal(cells.find((c) => c.model_key === "step_5")?.verdict, "no");
});
