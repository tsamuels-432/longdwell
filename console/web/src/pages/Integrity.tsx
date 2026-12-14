/* Integrity: the invariants, how each is enforced, and what can be checked right now. */

import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { type ApiError, apiGet, useData, useProject } from "../lib/api";
import { flash } from "../lib/keys";
import { Link, changeDataset, useDataset, useParam, useVersion } from "../lib/router";
import { namesOf, useBatches, withNames } from "../lib/batches";
import type { AuditRows, Check, Checks, Grants, Invariant, Invariants } from "../lib/types";
import { About, Button, Empty, ErrorState, Html, Icon, Loading, Note, Page, Query, Section, StatusMark, Tag, Time } from "../ui/basics";
import { DataTable } from "../ui/DataTable";
import { invariantStatus } from "./shared";

function InvariantRow({ inv, checks, all, focused }: { inv: Invariant; checks: Check[]; all: Checks | undefined; focused: boolean }) {
  const ref = useRef<HTMLLIElement>(null);
  useEffect(() => {
    if (focused) ref.current?.scrollIntoView({ block: "center" });
  }, [focused]);
  // one source with the Overview grid: the API's per-invariant status
  const status = invariantStatus(all, inv.id);
  return (
    <li className={`inv${focused ? " is-focused" : ""}`} ref={ref} id={inv.id}>
      <div className="inv-head">
        <span className="inv-num">{inv.id}</span>
        <span className="inv-group">{inv.group}</span>
      </div>
      <div className="inv-body">
        <h3 className="inv-title">{inv.title}.</h3>
        {inv.html ? (
          <details className="details">
            <summary>Full text</summary>
            <Html className="prose compact" html={inv.html} />
          </details>
        ) : null}
      </div>
      <div className="inv-enforce">
        {checks.length ? (
          <ul className="enforce-list">
            {checks.map((c) => (
              <li key={c.id}>
                <StatusMark status={c.status} /> <span>{c.title}</span>
              </li>
            ))}
          </ul>
        ) : null}
        <ul className="enforce-list enforce-list--tests">
          {inv.tests.map((t) => (
            <li key={t.file} title={t.proves}>
              <span className={`test-mark${t.exists ? " is-present" : ""}`}>{t.exists ? <Icon name="check" size={10} /> : <Icon name="minus" size={10} />}</span>
              <span className="mono">{t.file.replace("tests/", "")}</span>
              {!t.exists ? <span className="dim"> not written yet</span> : null}
            </li>
          ))}
          {inv.other.map((o) => (
            <li key={o}>
              <span className="test-mark is-process">
                <Icon name="dot" size={10} />
              </span>
              <span>{o}</span>
            </li>
          ))}
        </ul>
      </div>
      <div className="inv-status">{status ? <StatusMark status={status} /> : <span className="dim">no live check</span>}</div>
    </li>
  );
}

function GrantsMatrix({ grants }: { grants: Grants }) {
  const purpose: Record<string, string> = { raw: "what happened", truth: "ground truth", blind: "what the funnel sees", blind_staging: "blind copies, not yet released", ops: "console audit log" };
  return (
    <>
      <div className="table-wrap">
        <table className="table table--matrix">
          <thead>
            <tr>
              <th scope="col">Database</th>
              {grants.roles.map((role) => (
                <th key={role} scope="col">
                  <span className="mono">{role}</span>
                  <span className="th-sub mono">{grants.users[role]}</span>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {grants.databases.map((database) => (
              <tr key={database}>
                <th scope="row">
                  <span className="mono strong">{database}</span>
                  <span className="th-sub">{purpose[database]}</span>
                </th>
                {grants.roles.map((role) => {
                  const cell = grants.summary[database]?.[role];
                  if (!cell) return <td key={role}>–</td>;
                  const state = cell.readable === 0 ? "locked" : cell.readable === cell.total ? "read" : "partial";
                  return (
                    <td key={role} className={`grant grant--${state}${cell.ok ? "" : " grant--bad"}`}>
                      {state === "locked" ? (
                        <span className="grant-locked">
                          <Icon name="lock" size={11} /> denied
                        </span>
                      ) : (
                        <span className="grant-read">
                          reads {cell.readable}/{cell.total} tables
                        </span>
                      )}
                      {!cell.ok ? <Tag tone="inverse">not as specified</Tag> : null}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <About label="How the grants are probed">
        <p>
          Probed with a <code>SELECT … LIMIT 0</code> as each role (the answer is kept for 30 s; “Re-probe grants” asks again now), <code>readonly=1</code>. The answer is what the server enforces, compared with the specification. Write grants are covered by <code>tests/leakage/test_grants.py</code>.
        </p>
      </About>
    </>
  );
}

/** Probe the roles again now (`refresh=true`) instead of the answer kept for 30 s; the checks reuse it. */
function ReprobeButton() {
  const client = useQueryClient();
  const dataset = useDataset();
  const [busy, setBusy] = useState(false);
  const run = async () => {
    if (busy) return;
    setBusy(true);
    try {
      const fresh = await apiGet<Grants>("/integrity/grants", { dataset, refresh: true });
      client.setQueriesData<Grants>({ queryKey: ["data", dataset, "/integrity/grants"] }, fresh);
      void client.invalidateQueries({ queryKey: ["data", dataset, "/integrity/checks"] });
      flash(fresh.problems.length ? `Grants re-probed: ${fresh.problems.length} not as specified` : "Grants re-probed: as specified");
    } catch (error) {
      flash(`Re-probe failed: ${(error as ApiError).message}`);
    } finally {
      setBusy(false);
    }
  };
  return (
    // aria-disabled, not disabled: keyboard focus stays on the button while the probe runs
    <Button size="sm" variant="ghost" onClick={() => void run()} aria-disabled={busy || undefined} aria-busy={busy || undefined} title="Probe every role again now, instead of using the answer from the last 30 s">
      {busy ? "Probing…" : "Re-probe grants"}
    </Button>
  );
}

export default function Integrity() {
  const invariants = useProject<Invariants>("/integrity/invariants");
  const version = useVersion();
  // the top bar's version scopes the row-level checks; without one they read every version
  const checks = useData<Checks>("/integrity/checks", version ? { version } : {});
  const grants = useData<Grants>("/integrity/grants");
  const audit = useData<AuditRows>("/integrity/audit", { limit: 40 });
  const [focus] = useParam("inv");
  const byInvariant = new Map<string, Check[]>();
  for (const check of checks.data?.checks ?? []) for (const id of check.invariants) byInvariant.set(id, [...(byInvariant.get(id) ?? []), check]);
  const failing = checks.data?.checks.filter((c) => c.status === "fail") ?? [];
  const names = useBatches();
  const dataset = useDataset();

  return (
    <Page
      eyebrow="System"
      title="Integrity"
      lead={`${invariants.data ? `The ${invariants.data.invariants.length} rules` : "The rules"} the project may never break. The ones that are cheap to verify are checked live here.`}
      meta={
        checks.data ? (
          <p className="figure-row">
            <span>
              <b className="figure figure--sm">{checks.data.counts.pass ?? 0}</b>
              <span className="figure-label">live checks pass</span>
            </span>
            <span>
              <b className="figure figure--sm">{checks.data.counts.fail ?? 0}</b>
              <span className="figure-label">fail</span>
            </span>
            <span>
              <b className="figure figure--sm">{invariants.data ? `${invariants.data.tests_present}/${invariants.data.tests_total}` : "–"}</b>
              <span className="figure-label">test files present</span>
            </span>
          </p>
        ) : null
      }
      wide
    >
      {failing.length ? (
        <Note tone="strong" title={`${failing.length} live check${failing.length > 1 ? "s are" : " is"} failing`}>
          <ul className="plain-list">
            {failing.map((c) => (
              <li key={c.id}>
                <Tag tone="inverse">{c.invariants.join(" ")}</Tag> <b>{c.title}.</b> {withNames(c.detail, names)}
              </li>
            ))}
          </ul>
        </Note>
      ) : null}
      {checks.data?.incomplete?.count ? (
        <Note title={`${checks.data.incomplete.count} incomplete run${checks.data.incomplete.count > 1 ? "s" : ""} excluded from the run checks`}>
          <p>
            {checks.data.incomplete.by_version.map((r) => `${names.name(r.version)}: ${r.runs}`).join(", ")}. {checks.data.incomplete.count > 1 ? "These runs" : "This run"} ended in an error before anything was recorded, usually because you stopped {checks.data.incomplete.count > 1 ? "them" : "it"}. The row is kept (runs are never dropped) and counted under No run dropped, but there is nothing in it to check for caps, digests, scores or manifests.
          </p>
        </Note>
      ) : null}

      <Section tour="integrity-invariants" title="Invariants" aside={<span className="mono dim">console/api/data/invariants.md</span>}>
        <Query query={invariants} what="Invariants">
          {(data) => (
            <ol className="inv-list">
              <li className="inv inv--head" aria-hidden="true">
                <span>Rule</span>
                <span>Statement</span>
                <span>Enforced by</span>
                <span>Live</span>
              </li>
              {data.invariants.map((inv) => (
                <InvariantRow key={inv.id} inv={inv} checks={byInvariant.get(inv.id) ?? []} all={checks.data} focused={focus === inv.id} />
              ))}
            </ol>
          )}
        </Query>
      </Section>

      <Section
        tour="integrity-checks"
        title="Live checks"
        aside={
          checks.data ? (
            <span className="dim" title={checks.data.version ? `id ${checks.data.version}` : "Pick an Eval run or a batch in the top bar to check only its runs."}>
              <span className="mono">{checks.data.dataset}</span> · {checks.data.version ? namesOf([checks.data.version], names) : "every Eval run and batch"}
            </span>
          ) : null
        }
      >
        {checks.isError ? (
          <ErrorState error={checks.error} what="Live checks" />
        ) : checks.data ? (
          <DataTable
            sticky={false}
            caption="Live integrity checks"
            rows={checks.data.checks}
            rowKey={(c) => c.id}
            columns={[
              { id: "s", header: "Result", width: 120, cell: (c) => <StatusMark status={c.status} /> },
              { id: "i", header: "Invariant", width: 100, cell: (c) => <span className="mono">{c.invariants.join(" ")}</span> },
              { id: "t", header: "Check", width: "26%", cell: (c) => <span className="strong">{c.title}</span> },
              {
                id: "d",
                header: "Finding",
                cell: (c) => (
                  <span className={c.status === "fail" ? "strong" : ""} title={c.detail}>
                    {withNames(c.detail, names)}
                    {c.job_kind ? (
                      <>
                        {" "}
                        <Link to="/jobs" className="linkish">
                          {c.status === "unknown" ? "Run it from Jobs" : "Run again from Jobs"}
                        </Link>
                      </>
                    ) : null}
                  </span>
                ),
              },
            ]}
          />
        ) : (
          <Loading />
        )}
      </Section>

      <Section
        tour="integrity-grants"
        title="Who can read what"
        aside={
          <>
            <span className="mono dim">I-7 · blinding is enforced by grants</span> <ReprobeButton />
          </>
        }
      >
        {grants.isError ? <ErrorState error={grants.error} what="Grants" /> : grants.data ? <GrantsMatrix grants={grants.data} /> : <Loading />}
      </Section>

      <Section tour="integrity-audit" title="Audit log" aside={<span className="mono dim">ops.audit_log · newest first</span>}>
        {audit.isError ? (
          <ErrorState error={audit.error} what="Audit log" />
        ) : audit.data ? (
          audit.data.rows.length ? (
            <>
              {audit.data.rows_withheld ? (
                <Note title="Run ids, reveals and query text are withheld">
                  <p>A blind review of this data is still open, so the audit rows that would tie a trace to its run are shown without run ids or details (I-7). They are shown in full once the review queue is finished.</p>
                </Note>
              ) : null}
            <DataTable
              sticky={false}
              caption="Audit log"
              rows={audit.data.rows}
              rowKey={(r, i) => `${r.ts}-${i}`}
              columns={[
                { id: "ts", header: "Time (UTC)", width: 190, cell: (r) => <Time value={r.ts} /> },
                { id: "actor", header: "Actor", width: 90, cell: (r) => <span className="mono">{r.actor}</span> },
                { id: "action", header: "Action", width: 170, cell: (r) => <span className="mono strong">{r.action}</span> },
                { id: "target", header: "Target", cell: (r) => <span className="mono">{r.target}</span> },
                { id: "detail", header: "Detail", cell: (r) => <span className="mono dim clip" title={r.detail}>{r.detail}</span> },
                { id: "db", header: "Stored in", width: 110, cell: (r) => <span className="mono dim">{r.ops_database}</span> },
              ]}
            />
            </>
          ) : (
            <Empty title="Nothing has been recorded yet.">
              <p>Gate edits, sign-offs, question answers and every unblinded view are written here.</p>
            </Empty>
          )
        ) : (
          <Loading />
        )}
      </Section>
      {/* the pipeline self-test dataset (?ds=smoke) is kept out of the top-bar switch: this is its door */}
      <p className="selftest-link" data-selftest-link="">
        {dataset === "smoke" ? (
          <button type="button" className="link-button" onClick={() => changeDataset("live")}>
            Back to LIVE
          </button>
        ) : (
          <button type="button" className="link-button" onClick={() => changeDataset("smoke")} title="The real harness, run records, ingest and labeler driven by a scripted mock model: checks the plumbing, never a result.">
            Pipeline self-test data
          </button>
        )}
      </p>
    </Page>
  );
}
