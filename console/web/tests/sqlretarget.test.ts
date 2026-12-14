// Unit tests for the SQL workbench's dataset retarget (QC R-D-01). No packages: plain Node with type
// stripping (Node >= 22.18 / 23.6), run by `node --test console/web/tests/sqlretarget.test.ts` and by
// tests/console/test_followup_fb_sqlretarget.py inside the Python suite.
import assert from "node:assert/strict";
import { test } from "node:test";
import { describeRetarget, retargetSql, tokenize } from "../src/lib/sqlretarget.ts";

const PREFIXES = ["", "demo_", "smoke_"];
const smoke = (sql: string) => retargetSql(sql, "smoke_", PREFIXES);
const live = (sql: string) => retargetSql(sql, "", PREFIXES);

test("a FROM / JOIN table is pointed at the dataset", () => {
  assert.equal(smoke("SELECT count() FROM demo_raw.runs FINAL").sql, "SELECT count() FROM smoke_raw.runs FINAL");
  assert.equal(smoke("select * from raw.runs r join truth.labels l on l.run_id = r.run_id").sql,
    "select * from smoke_raw.runs r join smoke_truth.labels l on l.run_id = r.run_id");
  assert.equal(live("SELECT 1 FROM smoke_blind_staging.traces, demo_ops.audit_log").sql, "SELECT 1 FROM blind_staging.traces, ops.audit_log");
  assert.equal(smoke("FROM demo_raw.`runs`").sql, "FROM smoke_raw.`runs`");
  assert.equal(smoke("SELECT * FROM (SELECT run_id FROM demo_raw.runs) AS s").sql, "SELECT * FROM (SELECT run_id FROM smoke_raw.runs) AS s");
  assert.equal(smoke("DESCRIBE TABLE demo_raw.runs").sql, "DESCRIBE TABLE smoke_raw.runs");
  assert.equal(smoke("SHOW TABLES FROM demo_truth").sql, "SHOW TABLES FROM smoke_truth");
});

test("string literals are never rewritten (the QC case)", () => {
  const sql = "SELECT * FROM demo_raw.snapshots WHERE path LIKE '%/raw.txt' OR path = 'demo_raw.runs' OR p = 'it''s raw.x'";
  assert.equal(smoke(sql).sql, "SELECT * FROM smoke_raw.snapshots WHERE path LIKE '%/raw.txt' OR path = 'demo_raw.runs' OR p = 'it''s raw.x'");
  assert.equal(smoke("SELECT 'a\\' FROM raw.x' FROM demo_raw.runs").sql, "SELECT 'a\\' FROM raw.x' FROM smoke_raw.runs");
  assert.equal(smoke("SELECT name FROM system.tables WHERE database = 'demo_raw'").sql, "SELECT name FROM system.tables WHERE database = 'demo_raw'");
});

test("quoted identifiers and comments are never rewritten", () => {
  assert.equal(smoke('SELECT "raw.x" FROM "demo_raw".runs').sql, 'SELECT "raw.x" FROM "demo_raw".runs');
  assert.equal(smoke("SELECT `raw.x` FROM demo_raw.runs").sql, "SELECT `raw.x` FROM smoke_raw.runs");
  assert.equal(smoke("-- FROM demo_raw.runs\nSELECT 1 FROM demo_raw.runs").sql, "-- FROM demo_raw.runs\nSELECT 1 FROM smoke_raw.runs");
  assert.equal(smoke("/* FROM raw.runs /* nested raw.x */ still raw.y */ SELECT 1 FROM raw.runs").sql,
    "/* FROM raw.runs /* nested raw.x */ still raw.y */ SELECT 1 FROM smoke_raw.runs");
});

test("aliases and longer identifiers are never rewritten (the QC alias case)", () => {
  assert.equal(smoke("SELECT blind.score FROM demo_blind.flags AS blind").sql, "SELECT blind.score FROM smoke_blind.flags AS blind");
  assert.equal(smoke("SELECT raw.run_id FROM demo_raw.runs AS raw WHERE raw.version = 'v1'").sql,
    "SELECT raw.run_id FROM smoke_raw.runs AS raw WHERE raw.version = 'v1'");
  assert.equal(smoke("SELECT raw_x.a, my_raw.b FROM raw_x, my_raw").sql, "SELECT raw_x.a, my_raw.b FROM raw_x, my_raw");
  assert.equal(smoke("SELECT * FROM t WHERE a IN (1, raw.b)").sql, "SELECT * FROM t WHERE a IN (1, raw.b)");
  assert.equal(smoke("SELECT x.raw.y FROM t").sql, "SELECT x.raw.y FROM t");
  assert.equal(smoke("SELECT 1.5, ops FROM t").sql, "SELECT 1.5, ops FROM t");
});

test("changes say what was rewritten; other prefixed references are reported, not rewritten", () => {
  const r = smoke("SELECT demo_raw.runs.run_id\nFROM demo_raw.runs\nJOIN demo_raw.messages USING run_id");
  assert.deepEqual(r.changes, [{ from: "demo_raw", to: "smoke_raw", line: 2 }, { from: "demo_raw", to: "smoke_raw", line: 3 }]);
  assert.deepEqual(r.skipped, [{ from: "demo_raw", to: "smoke_raw", line: 1 }]);
  assert.equal(r.sql, "SELECT demo_raw.runs.run_id\nFROM smoke_raw.runs\nJOIN smoke_raw.messages USING run_id");
  const text = describeRetarget(r, "SMOKE");
  assert.match(text, /demo_raw → smoke_raw \(line 2, 3\)/);
  assert.match(text, /left as written .*demo_raw \(line 1\)/);
  assert.equal(describeRetarget(smoke("SELECT 1 FROM smoke_raw.runs"), "SMOKE"), "");
  assert.deepEqual(smoke("SELECT 1 FROM smoke_raw.runs").changes, []);
});

test("the tokenizer drops strings and comments and keeps quoted identifiers as one token", () => {
  const toks = tokenize("SELECT 'a b' AS \"x y\" -- c\n/* d */ FROM t").map((t) => t.text);
  assert.deepEqual(toks, ["SELECT", "AS", '"x y"', "FROM", "t"]);
});
