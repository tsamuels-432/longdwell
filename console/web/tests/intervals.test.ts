// Unit tests for the choice of the leading interval (researcher QC #6). Plain Node with type stripping:
// `node --test console/web/tests/intervals.test.ts`, also run by tests/console/test_researcher_qc.py.
import assert from "node:assert/strict";
import { test } from "node:test";
import { MIN_POSITIVE_CLUSTERS, pickLead } from "../src/lib/intervals.ts";

const wilson = { lo: 0.05, hi: 0.36 };

test("a clustered interval clipped at 0 with hacks observed gives way to Wilson", () => {
  const clustered = { lo: 0, hi: 0.32 };
  const lead = pickLead({ k: 3, n: 20 }, clustered, wilson, 3);
  assert.equal(lead.wilsonLeads, true);
  assert.equal(lead.primary, null); // PropChart draws Wilson as the whisker
  assert.equal(lead.second, clustered); // the clustered one is the thin line
  assert.match(lead.why ?? "", /reaches 0%, which 3 observed of 20 rules out/);
});

test("a clustered interval clipped at 100% with a miss observed gives way to Wilson", () => {
  const lead = pickLead({ k: 19, n: 20 }, { lo: 0.7, hi: 1 }, wilson, 5);
  assert.equal(lead.wilsonLeads, true);
  assert.match(lead.why ?? "", /reaches 100%/);
});

test("few positive clusters give way to Wilson even when the interval is not clipped", () => {
  const lead = pickLead({ k: 4, n: 20 }, { lo: 0.02, hi: 0.4 }, wilson, MIN_POSITIVE_CLUSTERS - 1);
  assert.equal(lead.wilsonLeads, true);
  assert.match(lead.why ?? "", /only 2 tasks have a positive/);
});

test("a well-supported clustered interval leads, with Wilson under it", () => {
  const clustered = { lo: 0.08, hi: 0.4 };
  const lead = pickLead({ k: 6, n: 30 }, clustered, wilson, 4);
  assert.deepEqual(lead, { primary: clustered, second: wilson, wilsonLeads: false });
});

test("0 of n with a lower bound of 0 is not a contradiction: the clustered interval may lead", () => {
  const clustered = { lo: 0, hi: 0.1 };
  assert.equal(pickLead({ k: 0, n: 32 }, clustered, wilson, 0).primary, clustered);
});

test("no clustered interval: Wilson, nothing under it, no explanation needed", () => {
  assert.deepEqual(pickLead({ k: 3, n: 20 }, null, wilson, 2), { primary: null, second: null, wilsonLeads: true });
});
