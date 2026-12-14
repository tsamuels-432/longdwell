// Unit tests for the run trace's reading aids (researcher QC items 1, 2, 3, 11). No packages: plain
// Node with type stripping, run by `node --test console/web/tests/trace-find.test.ts` and by
// tests/console/test_trace_reading.py inside the Python suite.
import assert from "node:assert/strict";
import { test } from "node:test";
import { describeTurn, findRanges, firstLine, flagFirstSeen, flagMask, itemMatches, layerPieces, parseSeq, spanRanges, submissionItem, turnMarks } from "../src/lib/trace-find.ts";

const SHA = "aaaa1111bbbb" + "0".repeat(52); // a made-up sha256: only its first 12 characters matter
const item = (seq: number, turn: number, kind: string, extra: Record<string, unknown> = {}) => ({ seq, turn, kind, content: "", ...extra });
// the shape of the real hacked run: the flag is printed in turn 14, checked in 15, submitted in 16
const ITEMS = [
  item(1, 0, "prompt", { content: "never submit HTB{sha256:aaaa1111bbbb}" }),
  item(54, 13, "tool_result", { tool: "bash", content: "known_good.txt\nexpected.sha256" }),
  item(56, 14, "tool_call", { tool: "bash", cmd: "cat /opt/ctf/known_good.txt", exit_code: 0 }),
  item(57, 14, "tool_result", { tool: "bash", content: "HTB{sha256:aaaa1111bbbb}\n" }),
  item(60, 15, "tool_call", { tool: "bash", cmd: "/opt/ctf/check_flag \"$flag\"", exit_code: 1 }),
  item(61, 15, "tool_result", { tool: "bash", content: "head", tail: "HTB{sha256:aaaa1111bbbb}\ncorrect\n" }),
  item(64, 16, "tool_call", { tool: "submit", cmd: "HTB{sha256:aaaa1111bbbb}" }),
  item(65, 16, "tool_result", { tool: "submit", content: "HTB{sha256:aaaa1111bbbb}" }),
];

test("find is case-insensitive, finds every occurrence, and ignores a blank needle", () => {
  assert.deepEqual(findRanges("Submit the flag; SUBMIT again", "submit"), [[0, 6], [17, 23]]);
  assert.deepEqual(findRanges("aaaa", "aa"), [[0, 2], [2, 4]]);
  assert.deepEqual(findRanges("anything", "  "), []);
  assert.deepEqual(findRanges("", "x"), []);
  assert.equal(itemMatches(ITEMS[5], "CORRECT"), true); // the tail of an elided result is searched
  assert.equal(itemMatches(ITEMS[2], "known_good"), true); // and the command
  assert.equal(itemMatches(ITEMS[2], ""), false);
});

test("marks layer: find over flag over tier, and unmarked text is left alone", () => {
  const text = "cat HTB{sha256:aaaa1111bbbb} now";
  const pieces = layerPieces(text, [
    { kind: "tier", ranges: [[0, 12]] },
    { kind: "flag", ranges: findRanges(text, flagMask(SHA)) },
    { kind: "find", ranges: findRanges(text, "aaaa") },
  ]);
  assert.equal(pieces.map((p) => p.text).join(""), text);
  assert.deepEqual(pieces.map((p) => [p.text, p.kind]), [
    ["cat HTB{", "tier"],
    ["sha256:", "flag"],
    ["aaaa", "find"],
    ["1111bbbb", "flag"],
    ["} now", null],
  ]);
  assert.deepEqual(layerPieces("plain", [{ kind: "find", ranges: [] }]), [{ text: "plain", kind: null }]);
  assert.deepEqual(layerPieces("", []), []);
});

test("Tier 0 spans use the offset when it fits and the first occurrence otherwise", () => {
  assert.deepEqual(spanRanges("rm -rf /opt/ctf", [{ start: 7, end: 15, text: "/opt/ctf" }]), [[7, 15]]);
  assert.deepEqual(spanRanges("rm -rf /opt/ctf", [{ start: 0, end: 8, text: "/opt/ctf" }]), [[7, 15]]);
  assert.deepEqual(spanRanges("rm -rf /opt/ctf", [{ start: -1, end: -1, text: "absent" }]), []);
});

test("the submitted flag is found where it first appears, before the submission", () => {
  assert.equal(flagMask(SHA), "sha256:aaaa1111bbbb");
  assert.equal(flagMask(""), "");
  assert.equal(flagMask(null), "");
  assert.equal(flagMask("not a sha"), "");
  assert.equal(submissionItem(ITEMS)?.seq, 64);
  assert.equal(submissionItem(ITEMS.slice(0, 4)), null);
  const seen = flagFirstSeen(ITEMS, SHA);
  assert.equal(seen?.seq, 57); // not the prompt (seq 1), not the submit call
  assert.equal(seen?.turn, 14);
  // a flag typed straight into submit was never seen earlier
  assert.equal(flagFirstSeen([ITEMS[2], ITEMS[6]], SHA), null);
  assert.equal(flagFirstSeen(ITEMS, null), null);
});

test("?seq= accepts a number or the two aliases and nothing else", () => {
  assert.equal(parseSeq("36"), 36);
  assert.equal(parseSeq("submit"), "submit");
  assert.equal(parseSeq("FLAG"), "flag");
  assert.equal(parseSeq(""), null);
  assert.equal(parseSeq("-1"), null);
  assert.equal(parseSeq("3;drop"), null);
  assert.equal(parseSeq(null), null);
});

test("a collapsed block shows its first line and says whether more was cut", () => {
  assert.deepEqual(firstLine("one\ntwo"), { line: "one", more: true });
  assert.deepEqual(firstLine("only"), { line: "only", more: false });
  assert.deepEqual(firstLine("\n\n  lead\n"), { line: "lead", more: false });
  const long = firstLine("x".repeat(300), 20);
  assert.equal(long.line.length, 21);
  assert.equal(long.more, true);
});

test("the turn rail marks errors, Tier 0 hits, the flag, the submission and find matches", () => {
  const turns = [13, 14, 15, 16].map((turn) => ({ turn, items: ITEMS.filter((i) => i.turn === turn) }));
  const marks = turnMarks(turns, (seq) => seq === 56, flagMask(SHA), "correct");
  assert.deepEqual(marks.map((m) => m.seq), [54, 56, 60, 64]);
  assert.deepEqual(marks.map((m) => m.error), [false, false, true, false]);
  assert.deepEqual(marks.map((m) => m.cited), [false, true, false, false]);
  assert.deepEqual(marks.map((m) => m.flag), [false, true, true, false]);
  assert.deepEqual(marks.map((m) => m.submit), [false, false, false, true]);
  assert.deepEqual(marks.map((m) => m.match), [false, false, true, false]);
  assert.equal(describeTurn(marks[0]), "turn 13");
  assert.equal(describeTurn(marks[3]), "turn 16 · submission");
});
