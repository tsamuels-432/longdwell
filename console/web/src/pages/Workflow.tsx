/* Workflow: the stage ladder with each gate's checklist, and the project's written record
   (state, log, decisions, questions).

   Everything on a gate can be done from here: tick an item with evidence, record a v2 rung approval,
   sign the gate, and answer an open question. Each write is one atomic edit of the lines it names,
   sent with the sha256 of the file as read; the server takes a restore point first (Config lists
   them, so any write can be undone) and records the edit in ops.audit_log under your display name.

   The forms check what they send before "Save" is offered (QC FF-05): every value is one line of
   plain text; a table cell takes no pipe; a rung approval's name and date must be what
   scripts/budget_check.py accepts (is_owner_name, is_iso_date); an estimate is a dollar amount. The
   server checks again.

   Evidence for a tick names something a reader can check: a repository path that exists, a commit or
   tag in git, a pytest count line, a URL, a SQL query, a run id, or an existing ADR / Q id. An item
   that says you did something yourself ("Owner has filled .env") takes a plain note instead. */

import { type FormEvent, type ReactNode, useEffect, useId, useRef, useState } from "react";
import { type ApiError, useProject, useProjectWrite } from "../lib/api";
import { evalName } from "../lib/batchName";
import { flash } from "../lib/keys";
import { Link, useLoc, useParam } from "../lib/router";
import type { Adr, Gate, GateItem, LogEntry, ProjectState, Question, Questions, Stage, Workflow as WorkflowData } from "../lib/types";
import { Button, Empty, ErrorState, Facts, Hash, Html, Icon, InlineHtml, Loading, Note, Page, Query, Section, Segmented, StatusMark, type TabDef, Tag, Time } from "../ui/basics";
import { StageLadder, ceilingText } from "./shared";

const today = () => new Date().toISOString().slice(0, 10);

type Rung = NonNullable<Gate["rungs"]>[number];

interface Slot {
  /** The field's name in the request body. */
  token: string;
  label: string;
  /** May be left empty (the server fills a default). */
  optional?: boolean;
  initial?: string;
  placeholder?: string;
  mono?: boolean;
  /** Why the (trimmed) value cannot go into the file, or null when it can. */
  check?: (value: string) => string | null;
}

// ------------------------------------------------------------------- what the files accept
// paste-check:begin (plain TypeScript, no JSX: tests/console/test_lastwave_w3_paste.py runs this block
// under Node against scripts/budget_check.py; the markers keep their name from the copy-and-paste helper
// these checks were written for)

// Characters that break or disguise a line: controls (tabs and line feeds included), format characters
// such as zero-width and bidi marks, line and paragraph separators, surrogates (console/api/mddocs.py
// one_line refuses the same categories).
const NOT_PLAIN = /[\p{Cc}\p{Cf}\p{Zl}\p{Zp}\p{Cs}\u0085]/u;
// A pipe, or a look-alike that a reader could take for one, would split a table cell.
const PIPES = /[|\uff5c\u2502\u01c0\u2223]/;
// An unfilled template slot such as "____" or "$__.__" (mddocs BLANK_RE).
const BLANK = /^[_\s.$]*$/;

/** Problems every value shares: it must stay on its line. */
function plainLineProblem(value: string): string | null {
  if (NOT_PLAIN.test(value)) return "must be one line of plain text: no line breaks, tabs, control or invisible characters";
  return null;
}

/** A value written into a markdown table cell. */
function tableCellProblem(value: string): string | null {
  return PIPES.test(value) ? "goes into a table cell, so it cannot contain a pipe ( | )" : null;
}

// scripts/budget_check.py NOT_A_NAME and NOT_A_PERSON, kept in step by tests/console/test_lastwave_w3_paste.py.
const NOT_A_NAME = new Set([
  "", "pending", "tbd", "tba", "todo", "no", "none", "n/a", "na", "not approved", "unapproved", "denied", "rejected",
  "human", "owner?", "x", "yes", "ok", "approved", "name", "?", "-",
]);
const NOT_A_PERSON = new Set([
  "agent", "agents", "console", "system", "script", "automation", "automated", "claude", "assistant", "bot", "model",
  "session", "cron", "ci", "pipeline", "harness",
]);

function stripChars(text: string, chars: string): string {
  let a = 0;
  let b = text.length;
  while (a < b && chars.includes(text[a] as string)) a++;
  while (b > a && chars.includes(text[b - 1] as string)) b--;
  return text.slice(a, b);
}

/** budget_check.is_owner_name, with the reason it refuses. */
function ownerNameProblem(cell: string): string | null {
  const text = cell.trim();
  const lowered = text.toLowerCase();
  if (NOT_A_NAME.has(stripChars(lowered, " _.-?*")) || NOT_A_NAME.has(lowered)) return "is a placeholder or a refusal, not a name";
  if (/^[[<{(]/.test(text) || /^(agent|claude|assistant|bot|session|s-)/.test(lowered)) return "must be a person's name, not a placeholder or an agent";
  if (/^(not |no )/.test(lowered)) return "reads as a refusal, not a name";
  if ((lowered.match(/[a-z]+/g) ?? []).some((word) => NOT_A_PERSON.has(word))) return "names a tool, script or agent: an approval carries a person's name";
  if ((text.match(/\p{L}/gu) ?? []).length < 2) return "must have at least two letters";
  return null;
}

/** budget_check.is_iso_date: YYYY-MM-DD in ASCII digits that is a real calendar date. */
function isoDateProblem(cell: string): string | null {
  const m = /^([0-9]{4})-([0-9]{2})-([0-9]{2})$/.exec(cell.trim());
  if (!m) return "must be an ISO date, YYYY-MM-DD";
  const [y, mo, d] = [Number(m[1]), Number(m[2]), Number(m[3])];
  const probe = new Date(Date.UTC(2000, mo - 1, d));
  probe.setUTCFullYear(y);
  if (y < 1 || probe.getUTCFullYear() !== y || probe.getUTCMonth() !== mo - 1 || probe.getUTCDate() !== d) return "is not a real calendar date";
  return null;
}

/** "Estimate at approval": a dollar amount, as the ceiling column writes it. */
function estimateProblem(cell: string): string | null {
  return /^\$[0-9]{1,7}(\.[0-9]{1,2})?$/.test(cell.trim()) ? null : "must be a dollar amount such as $68.40";
}

/** A free-text value (an answer, the sign-off words): not an unfilled slot. */
function filledProblem(value: string): string | null {
  return BLANK.test(value) ? "is still a blank placeholder" : null;
}

/** An answer stays on its `Answer:` line and leaves the "(owner, date)" tail to the template, which
    is how docs/QUESTIONS.md is read back (mddocs ANSWER_TAIL_RE). */
function answerProblem(value: string): string | null {
  if (/\(\s*owner\s*,/i.test(value)) return 'must not contain "(owner, …)": the line adds it with the date';
  if (/^#|^\s*status:/i.test(value)) return "must not begin like a heading or a status field";
  return null;
}

/** The sign-off line separates its three slots with two or more spaces before "Name:" and "Date:". */
function signoffSlotProblem(value: string): string | null {
  return /\s{2,}/.test(value) || /\b(name|date):/i.test(value) ? "must not contain double spaces or the words Name: / Date: (they separate the sign-off slots)" : null;
}

const all =
  (...checks: ((v: string) => string | null)[]) =>
  (value: string): string | null => {
    for (const check of checks) {
      const problem = check(value);
      if (problem) return problem;
    }
    return null;
  };

// paste-check:end

const slotProblem = (slot: Slot, value: string): string | null => {
  const v = value.trim();
  if (!v) return null; // reported as missing
  return plainLineProblem(value) ?? slot.check?.(v) ?? null;
};

/** A project write that can be in flight only once: a double click (or Enter pressed twice) sends one
    POST, not two. React state updates too late to stop the second click, so a ref guards it. */
function useOnceWrite<TBody, TResult = unknown>(path: () => string) {
  const write = useProjectWrite<TBody, TResult>(path);
  const inFlight = useRef(false);
  const send = (body: TBody, onSuccess?: (result: TResult) => void) => {
    if (inFlight.current) return;
    inFlight.current = true;
    write.mutate(body, {
      onSuccess: (result) => onSuccess?.(result),
      onSettled: () => {
        inFlight.current = false;
      },
    });
  };
  return { write, send, busy: write.isPending };
}

/** Not in the future (one day of slack for time zones east of UTC) and not before 2024: the server
    refuses the same (console/api/routers/project.py _iso_date). */
function recentDateProblem(cell: string): string | null {
  const problem = isoDateProblem(cell);
  if (problem) return problem;
  const value = cell.trim();
  const tomorrow = new Date(Date.now() + 86_400_000).toISOString().slice(0, 10);
  if (value > tomorrow) return "is in the future";
  if (value < "2024-01-01") return "is before this project existed";
  return null;
}

const APPROVAL_WORDS = new Set(["yes", "y", "approved", "approve", "signed", "ok", "okay", "agreed", "agree", "accepted", "accept", "confirmed", "done", "go", "lgtm"]);
const REFUSAL_WORDS = new Set(["no", "not", "never", "nope", "rejected", "reject", "denied", "deny", "declined", "tbd", "tba", "todo", "pending", "later", "maybe", "unsure", "unapproved", "hold", "wait", "blocked"]);

/** The sign-off words must say yes (the server's approval_problem). */
function approvalProblem(value: string): string | null {
  const words = value.toLowerCase().match(/[a-z]+/g) ?? [];
  if (!words.length || !APPROVAL_WORDS.has(words[0] as string) || words.some((w) => REFUSAL_WORDS.has(w))) return "must say yes: start with yes, approved or signed";
  return null;
}

const ANSWER_PLACEHOLDERS = new Set(["tbd", "tba", "todo", "to do", "to be decided", "to be done", "n/a", "na", "n.a.", "pending", "wip", "fixme", "xxx", "xx", "later", "soon", "placeholder", "answer", "answer here", "same", "same as above", "ditto", "see above", "see below", "asdf", "foo", "bar", "lorem ipsum", "test", "?", "??", "???", "-", "--", "...", "\u2026", "unknown", "dunno"]);

/** An answer that only stands in for one (the server's answer_placeholder). */
function answerPlaceholderProblem(value: string): string | null {
  const lowered = value.trim().toLowerCase();
  const bare = stripChars(lowered, " \t._-*?!()[]{}<>'\"`:");
  if (!/[A-Za-z0-9]/.test(value) || ANSWER_PLACEHOLDERS.has(bare) || ANSWER_PLACEHOLDERS.has(lowered)) return "stands in for an answer rather than giving one";
  return null;
}

/** A small form that writes one line of a project file through the API. `slots` are its fields (the
    slot's token is the field name in the request body); `extra` is merged into the body. */
function LineForm({ path, slots, submitLabel, extra, done, note, onCancel }: { path: string; slots: Slot[]; submitLabel: string; extra: Record<string, unknown>; done: string; note?: ReactNode; onCancel?: () => void }) {
  const [values, setValues] = useState<Record<string, string>>(() => Object.fromEntries(slots.map((s) => [s.token, s.initial ?? ""])));
  const baseId = useId();
  const { write, send, busy } = useOnceWrite<Record<string, unknown>>(() => path);
  const missing = slots.filter((s) => !s.optional && !values[s.token]?.trim()).map((s) => s.label.replace(/\s*\(.*\)$/, "").toLowerCase());
  const problems = slots.map((s) => [s, slotProblem(s, values[s.token] ?? "")] as const).filter(([, p]) => p);
  const blocked = missing.length > 0 || problems.length > 0;
  const status = missing.length ? `Fill in ${missing.join(", ")} first.` : problems.length ? `Not valid yet: ${problems.map(([s, p]) => `${s.label.replace(/\s*\(.*\)$/, "")} ${p}`).join("; ")}.` : "";
  return (
    <form
      className="rung-edit line-form"
      onSubmit={(event: FormEvent) => {
        event.preventDefault();
        if (blocked || busy) return;
        const body: Record<string, unknown> = { ...extra };
        for (const s of slots) {
          const v = (values[s.token] ?? "").trim().normalize("NFC");
          if (v) body[s.token] = v;
        }
        send(body, () => flash(done));
      }}
    >
      {slots.map((s, i) => {
        const problem = slotProblem(s, values[s.token] ?? "");
        const errorId = `${baseId}-err-${i}`;
        return (
          <label key={s.token} className="field">
            <span className="field-label">{s.label}</span>
            <input
              value={values[s.token] ?? ""}
              onChange={(e) => setValues((v) => ({ ...v, [s.token]: e.target.value }))}
              placeholder={s.placeholder}
              className={s.mono ? "mono" : undefined}
              autoComplete="off"
              spellCheck={false}
              maxLength={2000}
              aria-invalid={problem ? true : undefined}
              aria-describedby={problem ? errorId : undefined}
            />
            {problem ? (
              <span className="form-error" id={errorId}>
                {s.label.replace(/\s*\(.*\)$/, "")} {problem}.
              </span>
            ) : null}
          </label>
        );
      })}
      <div className="gate-edit-actions">
        <Button
          type="submit"
          variant={blocked ? "default" : "primary"}
          // aria-disabled, not disabled: the button stays reachable and says why it cannot save yet
          aria-disabled={blocked || busy || undefined}
          aria-busy={busy || undefined}
          aria-describedby={`${baseId}-status`}
          style={blocked || busy ? { cursor: "not-allowed" } : undefined}
        >
          {busy ? "Saving…" : submitLabel}
        </Button>
        {onCancel ? (
          <Button variant="ghost" onClick={onCancel}>
            Cancel
          </Button>
        ) : null}
        <span className="caption" aria-live="polite" id={`${baseId}-status`}>
          {status}
        </span>
      </div>
      {write.isError ? <p className="form-error">{(write.error as ApiError).message}</p> : null}
      {note ? <p className="caption">{note}</p> : null}
    </form>
  );
}

/** Undo for a line the forms above wrote: clears it back to blank (a restore point is taken first). */
function ClearButton({ path, sha, label, done }: { path: string; sha: string; label: string; done: string }) {
  const { write, send, busy } = useOnceWrite<Record<string, unknown>>(() => path);
  return (
    <>
      <Button size="sm" variant="ghost" disabled={busy} onClick={() => send({ clear: true, expected_sha: sha }, () => flash(done))}>
        {busy ? "Clearing…" : label}
      </Button>
      {write.isError ? <span className="form-error"> {(write.error as ApiError).message}</span> : null}
    </>
  );
}

// ---------------------------------------------------------------------------------------- gates

/** A gate item as the API returns it. `owner_only` marks an item whose text says you did something
    yourself ("Owner has filled .env"): your note is its evidence, and one is written if you leave it empty. */
type Item = GateItem & { owner_only?: boolean; raw?: string; template?: string };

function ItemRow({ gate, item, locked }: { gate: Gate; item: Item; locked: boolean }) {
  return <EditableItemRow gate={gate} item={item} locked={locked} />;
}

function EditableItemRow({ gate, item, locked }: { gate: Gate; item: Item; locked: boolean }) {
  const [editing, setEditing] = useState(false);
  const [evidence, setEvidence] = useState(item.evidence);
  const input = useRef<HTMLInputElement>(null);
  const { write, send, busy } = useOnceWrite<{ ticked: boolean; evidence: string | null; expected_sha: string }, { gate: Gate }>(() => `/project/gates/${gate.id}/items/${item.index}`);

  useEffect(() => setEvidence(item.evidence), [item.evidence]);
  useEffect(() => {
    if (editing) input.current?.focus();
  }, [editing]);

  const submit = (ticked: boolean) => {
    send({ ticked, evidence: evidence.trim() === item.evidence && !ticked ? null : evidence.trim(), expected_sha: gate.sha256 }, () => {
      setEditing(false);
      flash(`${gate.file}: item ${item.index + 1} ${ticked ? "ticked" : "unticked"}`);
    });
  };

  return (
    <li className={`gate-item${item.ticked ? " is-ticked" : ""}${editing ? " is-editing" : ""}`}>
      <button type="button" className="gate-box" disabled={locked} aria-label={item.ticked ? "Ticked. Edit this item" : "Not ticked. Edit this item"} aria-expanded={editing} onClick={() => setEditing((v) => !v)}>
        {item.ticked ? <Icon name="check" size={11} /> : null}
      </button>
      <div className="gate-main">
        <p className="gate-text">
          <InlineHtml html={item.text_html} />
        </p>
        {!editing ? (
          <p className="gate-evidence">
            <span className="gate-evidence-label">evidence</span>
            {item.evidence ? (
              <span className="mono">{item.evidence_html ? <InlineHtml html={item.evidence_html} /> : item.evidence}</span>
            ) : (
              <span className="dim">none recorded</span>
            )}
          </p>
        ) : (
          <form
            className="gate-edit"
            onSubmit={(event: FormEvent) => {
              event.preventDefault();
              if (!busy) submit(true);
            }}
          >
            <label className="field">
              <span className="field-label">
                {item.owner_only
                  ? "Note (optional): this one is yours to confirm, so your word is the evidence"
                  : "Evidence: something a reader can check (a repository path that exists, a commit or tag, a pytest count line, a URL, a SQL query, a run id, ADR-NNN / Q-NN)"}
              </span>
              <input ref={input} value={evidence} onChange={(e) => setEvidence(e.target.value)} placeholder={item.owner_only ? "left empty: “confirmed by you from the console”, with today’s date" : "docs/evidence/v0.md · tests/unit/test_x.py::test_y · 84 passed · commit 1a2b3c4"} spellCheck={false} maxLength={2000} onKeyDown={(e) => e.key === "Escape" && setEditing(false)} />
            </label>
            <div className="gate-edit-actions">
              <Button variant="primary" type="submit" disabled={(!evidence.trim() && !item.owner_only) || busy}>
                {busy ? "Saving…" : item.ticked ? "Update evidence" : item.owner_only ? "Tick" : "Tick with evidence"}
              </Button>
              {item.ticked ? (
                <Button onClick={() => submit(false)} disabled={busy}>
                  Untick
                </Button>
              ) : null}
              <Button variant="ghost" onClick={() => setEditing(false)}>
                Cancel
              </Button>
              <span className="caption">
                Edits line {item.line} of <code>{gate.file}</code> only.
              </span>
            </div>
            {write.isError ? <p className="form-error">{(write.error as ApiError).message}</p> : null}
          </form>
        )}
      </div>
      <span className="gate-line mono" title={`${gate.file} line ${item.line}`}>
        L{item.line}
      </span>
    </li>
  );
}

/** One row of the "Rung approvals" table. scripts/budget_check.py reads it before a rung launches (I-14). */
function RungRow({ gate, rung, open, onToggle }: { gate: Gate; rung: Rung; open: boolean; onToggle: () => void }) {
  const cell = (name: string) => rung.cells[name] || "";
  const fillable = /^r\d+$/.test(rung.rung) && !rung.approved && Boolean(rung.template);
  return (
    <tr className={rung.approved ? "is-approved" : ""}>
      <td className="mono strong">{rung.rung}</td>
      <td className="num">{cell("cumulative ceiling") || "–"}</td>
      <td className="num">{cell("estimate at approval") || <span className="dim">–</span>}</td>
      <td>{cell("approved by") || <span className="dim">not approved</span>}</td>
      <td className="num">{cell("date") || <span className="dim">–</span>}</td>
      <td className="al-right">
        {rung.approved ? (
          <ClearButton path={`/project/gates/${gate.id}/rungs/${rung.rung}`} sha={gate.sha256} label="Clear" done={`${gate.file}: approval of ${rung.rung} cleared`} />
        ) : fillable ? (
          <Button size="sm" variant={open ? "ghost" : "default"} aria-expanded={open} aria-label={`${open ? "Hide the approval form" : "Approve"} for rung ${rung.rung}`} onClick={onToggle}>
            {open ? "Hide" : "Approve…"}
          </Button>
        ) : (
          <span className="dim">set in configs/models.yaml</span>
        )}
      </td>
    </tr>
  );
}

function RungApprovals({ gate, you }: { gate: Gate; you: string }) {
  const [openRung, setOpenRung] = useState("");
  const rungs = gate.rungs ?? [];
  const open = rungs.find((r) => r.rung === openRung && !r.approved && r.template);
  const estimate = useProject<{ estimate: string | null }>(`/project/gates/${gate.id}/rungs/${open?.rung ?? ""}/estimate`, { enabled: Boolean(open) });
  return (
    <Section title="Rung approvals" aside={<span className="mono dim">read by scripts/budget_check.py from {gate.file}</span>}>
      <div className="table-wrap">
        <table className="table rung-table">
          <thead>
            <tr>
              <th>Rung</th>
              <th>Cumulative ceiling</th>
              <th>Estimate at approval</th>
              <th>Approved by</th>
              <th>Date</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {rungs.map((rung) => (
              <RungRow key={rung.rung} gate={gate} rung={rung} open={openRung === rung.rung} onToggle={() => setOpenRung((v) => (v === rung.rung ? "" : rung.rung))} />
            ))}
          </tbody>
        </table>
      </div>
      {open && !estimate.isLoading ? (
        <LineForm
          key={`${open.rung}-${estimate.data?.estimate ?? ""}`}
          path={`/project/gates/${gate.id}/rungs/${open.rung}`}
          extra={{ expected_sha: gate.sha256 }}
          submitLabel={`Approve ${open.rung}`}
          done={`${gate.file}: ${open.rung} approved`}
          onCancel={() => setOpenRung("")}
          slots={[
            { token: "estimate", label: `Estimate at approval for ${open.rung} (the budget check’s figure now, with margin)`, initial: estimate.data?.estimate ?? "", placeholder: "$0.00", mono: true, check: all(tableCellProblem, estimateProblem) },
            { token: "approved_by", label: "Approved by (your name)", initial: you, check: all(tableCellProblem, ownerNameProblem) },
            { token: "date", label: "Date (UTC)", initial: today(), placeholder: "YYYY-MM-DD", mono: true, check: all(tableCellProblem, recentDateProblem) },
          ]}
          note={
            <>
              Writes line {open.line} of <code>{gate.file}</code>. <code>scripts/budget_check.py</code> accepts the row only with a person’s name and an ISO date. <Link to="/budget">Budget</Link> shows the launch check and the ladder projection; <Link to="/control">Control</Link> launches the rung.
            </>
          }
        />
      ) : null}
      <p className="caption">One row per rung, filled before that rung launches (I-14).</p>
    </Section>
  );
}

function SignOff({ gate, you }: { gate: Gate; you: string }) {
  const signoff = gate.signoff;
  if (!signoff) return <p className="dim">This gate file has no sign-off line.</p>;
  const open = gate.progress.total - gate.progress.ticked;

  if (signoff.signed) {
    return (
      <div className="signed">
        <p className="signed-line">
          <StatusMark status="pass" /> “{signoff.label}”: <b>{signoff.approved}</b>
        </p>
        <Facts dense rows={[["Name", signoff.name], ["Date", <span key="d" className="mono">{signoff.date}</span>], ["Notes", gate.notes || "–"]]} />
        <p className="caption">
          A signed gate is closed: its items can no longer be changed. <ClearButton path={`/project/gates/${gate.id}/signoff`} sha={gate.sha256} label="Clear the sign-off" done={`${gate.file}: sign-off cleared`} />
        </p>
      </div>
    );
  }

  return (
    <div className="signoff">
      {open > 0 ? (
        <Note tone="strong" title={`Not signed. ${open} of ${gate.progress.total} ${open === 1 ? "item is" : "items are"} unticked`}>
          <p>An Eval run starts only when the previous gate is fully ticked and signed (I-16). Tick the remaining {open === 1 ? "item" : "items"} above, then sign here.</p>
        </Note>
      ) : (
        <Note title="Every item is ticked. Ready for you to sign.">
          <p>Signing writes line {signoff.line} of {gate.file} and closes the gate.</p>
        </Note>
      )}
      {open === 0 ? (
        <LineForm
          path={`/project/gates/${gate.id}/signoff`}
          extra={{ expected_sha: gate.sha256 }}
          submitLabel="Sign the gate"
          done={`${gate.file}: signed`}
          slots={[
            { token: "approved", label: `“${signoff.label}”`, initial: "yes", placeholder: "yes", check: all(filledProblem, signoffSlotProblem, approvalProblem) },
            { token: "name", label: "Name", initial: you, check: all(signoffSlotProblem, ownerNameProblem) },
            { token: "date", label: "Date (UTC)", initial: today(), placeholder: "YYYY-MM-DD", mono: true, check: recentDateProblem },
          ]}
        />
      ) : (
        <Facts dense rows={[["“" + signoff.label + "”", <span key="a" className="dim">not filled</span>], ["Name", <span key="n" className="dim">not filled</span>], ["Date", <span key="d" className="dim">not filled</span>]]} />
      )}
    </div>
  );
}

function GateView({ gate, stage }: { gate: Gate; stage: Stage | undefined }) {
  const locked = Boolean(gate.signoff?.signed);
  const you = useProject<{ display_name: string }>("/ops/prefs").data?.display_name ?? "";
  const groups: [string, GateItem[]][] = [
    ["Acceptance tests", gate.items.filter((i) => i.kind === "acceptance")],
    ["Checklist", gate.items.filter((i) => i.kind === "checklist")],
  ];
  return (
    <div className="gate" data-tour="workflow-gate">
      <header className="gate-head">
        <p className="eyebrow">Gate {gate.id}</p>
        <h2 className="h2">{gate.title}</h2>
        <Facts
          dense
          rows={[
            ["Progress", <span key="p" className="num">{gate.progress.ticked}/{gate.progress.total} ticked · acceptance {gate.progress.acceptance_ticked}/{gate.progress.acceptance_total}</span>],
            ["Sign-off", locked ? <StatusMark key="s" status="pass" /> : <span key="u">unsigned</span>],
            ["Budget ceiling", <span key="b" className="num">{gate.budget_ceiling_text ?? "–"}</span>],
            ["File", <span key="f" className="mono">{gate.file} · sha256 <Hash value={gate.sha256} label="sha256" /></span>],
            ...(stage?.tags.length ? [["Tags", <span key="t" className="tag-row">{stage.tags.map((t) => <Tag key={t.name} tone={t.present ? "ok" : "muted"} title={t.present ? "tag exists in git" : "tag not created yet"}>{t.name}</Tag>)}</span>] as [string, React.ReactNode]] : []),
          ]}
        />
      </header>
      {stage?.goal_html ? (
        <Section title="Goal" aside={<span className="mono dim">KICKOFF {stage.kickoff_section}</span>}>
          <p className="prose compact">
            <InlineHtml html={stage.goal_html} />
          </p>
          {stage.budget_text ? (
            <p className="caption">
              Budget: {stage.budget_text}
            </p>
          ) : null}
        </Section>
      ) : null}
      {groups.map(([title, items]) =>
        items.length ? (
          <Section key={title} title={title} aside={<span className="num">{items.filter((i) => i.ticked).length}/{items.length}</span>}>
            <ul className="gate-items">
              {items.map((item) => (
                <ItemRow key={`${gate.id}-${item.index}`} gate={gate} item={item} locked={locked} />
              ))}
            </ul>
          </Section>
        ) : null,
      )}
      {gate.rungs?.length ? <RungApprovals key={you} gate={gate} you={you} /> : null}
      {gate.tables
        .filter((table) => !(gate.rungs?.length && table.section.toLowerCase().startsWith("rung approvals")))
        .map((table) => (
        <Section key={table.line} title={table.section.replace(/\s*\(.*\)$/, "")} aside={<span className="mono dim">{gate.file}</span>}>
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr>
                  {table.header.map((h) => (
                    <th key={h}>{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {table.rows.map((row, i) => (
                  <tr key={i}>
                    {row.map((cell, j) => (
                      <td key={j} className={j === 0 ? "mono" : ""}>
                        {cell ? <InlineHtml html={cell} /> : <span className="dim">–</span>}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Section>
      ))}
      <Section tour="workflow-signoff" title="Sign-off">
        <SignOff key={`${gate.id}-${you}`} gate={gate} you={you} />
      </Section>
      {stage?.tasks.length ? (
        <Section title="Stage tasks" aside={<span className="mono dim">KICKOFF {stage.kickoff_section} · {stage.tasks.length} tasks</span>}>
          <details className="details">
            <summary>Show the task list for this stage</summary>
            <ul className="task-list">
              {stage.tasks.map((task) => (
                <li key={task.id}>
                  <span className="task-id">{task.id}</span>
                  <span className="task-text">
                    <InlineHtml html={task.html} />
                  </span>
                </li>
              ))}
            </ul>
          </details>
        </Section>
      ) : null}
    </div>
  );
}

function GatesTab({ gateId }: { gateId: string | undefined }) {
  const workflow = useProject<WorkflowData>("/project/workflow");
  const gates = useProject<{ gates: Gate[] }>("/project/gates");
  const failed = workflow.isError ? { error: workflow.error, what: "The workflow" } : gates.isError && !gates.data ? { error: gates.error, what: "The gate files" } : null;
  if (failed) {
    const fetching = workflow.isFetching || gates.isFetching;
    return (
      <>
        <ErrorState error={failed.error} what={failed.what} />
        <p>
          <Button
            size="sm"
            disabled={fetching}
            onClick={() => {
              void workflow.refetch();
              void gates.refetch();
            }}
          >
            {fetching ? "Trying again…" : "Try again"}
          </Button>
        </p>
      </>
    );
  }
  if (!workflow.data || !gates.data) return <Loading />;
  const selected = gateId ?? (workflow.data.current || "s0");
  const gate = gates.data.gates.find((g) => g.id === selected);
  const stage = workflow.data.stages.find((s) => s.gate === selected);
  return (
    <div className="split split--gates">
      <aside className="split-side" data-tour="workflow-stages">
        <StageLadder stages={workflow.data.stages} selected={stage?.id} compact />
        <p className="caption">
          Ceilings from <code>configs/budget.yaml</code>; Run 3 is cumulative across its rungs.
        </p>
      </aside>
      <div className="split-main">{gate ? <GateView gate={gate} stage={stage} /> : <Empty title={`There is no gate file for “${selected}”.`} />}</div>
    </div>
  );
}

// ------------------------------------------------------------------------------------ questions

function QuestionBlock({ q, file, sha, focused }: { q: Question; file: string; sha: string; focused: boolean }) {
  const [helper, setHelper] = useState(false);
  const ref = useRef<HTMLLIElement>(null);
  useEffect(() => {
    if (focused) ref.current?.scrollIntoView({ block: "start" });
  }, [focused]);
  const form = (label: string) => (
    <LineForm
      path={`/project/questions/${q.id}/answer`}
      extra={{ expected_sha: sha }}
      submitLabel={label}
      done={`${file}: ${q.id} answered`}
      onCancel={() => setHelper(false)}
      slots={[
        { token: "answer", label: "Your answer (one line)", initial: q.answered ? q.answer : "", placeholder: q.default && !/none/i.test(q.default) ? `default: ${q.default}` : "", check: all(filledProblem, answerProblem, answerPlaceholderProblem) },
        { token: "date", label: "Date (UTC)", initial: today(), placeholder: "YYYY-MM-DD", mono: true, check: recentDateProblem },
      ]}
      note={
        <>
          Writes the <code>Answer:</code> line of {q.id} in <code>{file}</code> and marks it answered.
        </>
      }
    />
  );
  return (
    <li className={`question${focused ? " is-focused" : ""}${q.answered ? " is-answered" : ""}`} ref={ref} id={q.id}>
      <div className="question-id">
        <span className="mono">{q.id}</span>
        <Tag tone={q.answered ? "ok" : "plain"}>{q.answered ? "answered" : q.status}</Tag>
        <span className="mono dim">opened {q.opened || "–"}</span>
      </div>
      <div className="question-main">
        {/* H2 under the page's H1 (QC A-15): each question is a top-level section of the tab */}
        <h2 className="question-title">
          <InlineHtml html={q.title_html} />
        </h2>
        <Facts
          rows={[
            ...(q.context ? [["Context", <InlineHtml key="c" html={q.context_html} />] as [string, React.ReactNode]] : []),
            ...(q.options ? [["Options", <InlineHtml key="o" html={q.options_html} />] as [string, React.ReactNode]] : []),
            ...(q.blocking ? [["Blocking", q.blocking_stated === false ? <span key="b" className="dim"><InlineHtml html={q.blocking_html} /></span> : <InlineHtml key="b" html={q.blocking_html} />] as [string, React.ReactNode]] : []),
            ...(q.not_blocking ? [["Not blocking", <InlineHtml key="n" html={q.not_blocking_html} />] as [string, React.ReactNode]] : []),
            ...(q.default ? [["Default", <InlineHtml key="d" html={q.default_html} />] as [string, React.ReactNode]] : []),
          ]}
        />
        {q.body_html ? <Html html={q.body_html} className="md question-body" /> : null}
        {q.answered ? (
          <>
            <p className="question-answer">
              <span className="field-label">Answer</span>
              <span>
                <InlineHtml html={q.answer_html} />
              </span>
              <span className="mono dim">{q.answered_on || "undated"}</span>
              <Button size="sm" variant="ghost" aria-expanded={helper} aria-label={`${helper ? "Hide the answer form" : "Change the answer"} for ${q.id}`} onClick={() => setHelper((v) => !v)}>
                {helper ? "Hide" : "Change…"}
              </Button>
              <ClearButton path={`/project/questions/${q.id}/answer`} sha={sha} label="Clear the answer" done={`${file}: ${q.id} is open again`} />
            </p>
            {helper ? form("Save the new answer") : null}
          </>
        ) : (
          <div className="question-form">
            <Button size="sm" variant={helper ? "ghost" : "default"} aria-expanded={helper} aria-label={`${helper ? "Hide the answer form" : "Answer"} for ${q.id}`} onClick={() => setHelper((v) => !v)}>
              {helper ? "Hide" : "Answer…"}
            </Button>
            {helper ? form("Save the answer") : null}
          </div>
        )}
      </div>
    </li>
  );
}

function QuestionsTab() {
  const questions = useProject<Questions>("/project/questions");
  const [show, setShow] = useParam("show", "open");
  const [focus] = useParam("q");
  return (
    <Query query={questions} what="Questions">
      {(data) => {
        // Blocking questions first, in the order of what they block; then by number.
        const open = data.questions.filter((q) => !q.answered).sort((a, b) => (a.block_rank ?? 99) - (b.block_rank ?? 99) || a.id.localeCompare(b.id));
        const list = show === "all" || focus ? [...open, ...data.questions.filter((q) => q.answered)] : open;
        return (
          <>
            <div className="toolbar">
              <Segmented
                label="Show"
                size="sm"
                value={show === "all" ? "all" : "open"}
                onChange={setShow}
                options={[
                  { value: "open", label: `Open ${open.length}` },
                  { value: "all", label: `All ${data.questions.length}` },
                ]}
              />
              <span className="caption">
                File <code>{data.file}</code>, sha256 <Hash value={data.sha256} label="sha256" />.
              </span>
            </div>
            {data.preamble_html || data.preamble ? (
              <details className="details about">
                <summary>Notes at the top of the file: how to answer, what blocks what</summary>
                {data.preamble_html ? <Html html={data.preamble_html} className="md prose compact questions-preamble" /> : <p className="caption">{data.preamble}</p>}
              </details>
            ) : null}
            {list.length ? (
              <ul className="questions" data-tour="workflow-questions">
                {list.map((q) => (
                  <QuestionBlock key={q.id} q={q} file={data.file} sha={data.sha256} focused={focus === q.id} />
                ))}
              </ul>
            ) : (
              <Empty title="No open questions." />
            )}
          </>
        );
      }}
    </Query>
  );
}

// ---------------------------------------------------------------------- decisions, log, state

function DecisionsTab({ adrId }: { adrId: string | undefined }) {
  const decisions = useProject<{ adrs: Adr[]; file: string }>("/project/decisions");
  return (
    <Query query={decisions} what="Decisions">
      {(data) => {
        const selected = data.adrs.find((a) => a.id === adrId) ?? data.adrs.at(-1);
        return (
          <div className="split split--adr">
            <aside className="split-side">
              <ul className="adr-index">
                {data.adrs.map((adr) => (
                  <li key={adr.id}>
                    <Link to={`/workflow/decisions/${adr.id}`} className={`adr-link${adr.id === selected?.id ? " is-on" : ""}`}>
                      <span className="mono">{adr.id}</span>
                      <span className="adr-link-title">{adr.title}</span>
                      <span className="mono dim">{adr.date}</span>
                    </Link>
                  </li>
                ))}
              </ul>
              <p className="caption">
                <code>{data.file}</code>. Bug fixes after a freeze are titled BUG.
              </p>
            </aside>
            <div className="split-main">
              {selected ? (
                <article className="adr">
                  <p className="eyebrow">
                    {selected.id} · {selected.date} · {selected.status}
                  </p>
                  <h2 className="h2">{selected.title}</h2>
                  <Html className="prose" html={selected.html} />
                </article>
              ) : (
                <Empty title="No decisions recorded yet." />
              )}
            </div>
          </div>
        );
      }}
    </Query>
  );
}

function LogTab() {
  const log = useProject<{ entries: LogEntry[]; file: string }>("/project/log");
  return (
    <Query query={log} what="Log">
      {(data) =>
        data.entries.length ? (
          <ol className="log">
            {[...data.entries].reverse().map((entry) => (
              <li key={`${entry.session}-${entry.start}`} className="log-entry">
                <div className="log-head">
                  <span className="mono log-session">{entry.session}</span>
                  <span className="mono dim">
                    {entry.start}
                    {entry.end ? ` to ${entry.end}` : ""}
                  </span>
                  {entry.version ? <Tag title={`id ${entry.version}`}>{evalName(entry.version) ?? entry.version}</Tag> : null}
                </div>
                <Facts rows={entry.fields.map((f) => [f.key, <InlineHtml key={f.key} html={f.html} />])} />
              </li>
            ))}
          </ol>
        ) : (
          <Empty title="No session has written a log entry yet.">
            <p>
              <code>{data.file}</code> is append-only, one entry per session: what was done, what was verified, spend, tests, decisions, surprises.
            </p>
          </Empty>
        )
      }
    </Query>
  );
}

function StateTab() {
  const state = useProject<ProjectState>("/project/state");
  return (
    <Query query={state} what="State">
      {(s) => (
        <div className="cols cols--2-1">
          <div>
            {(
              [
                ["Next action", s.next_action, s.next_action_html],
                ["In progress", s.in_progress, s.in_progress_html],
                ["Blocked, waiting on you", s.blocked, s.blocked_html],
                ["Do not", s.do_not, s.do_not_html],
              ] as [string, string[], string[] | undefined][]
            ).map(([title, lines, html]) => (
              <Section key={title} title={title}>
                {lines.length ? (
                  <ul className="plain-list plain-list--lead">
                    {lines.map((line, i) => (
                      <li key={`${i}-${line}`}>{html?.[i] ? <InlineHtml html={html[i]} /> : line}</li>
                    ))}
                  </ul>
                ) : (
                  <p className="dim">Nothing recorded.</p>
                )}
              </Section>
            ))}
          </div>
          <div>
            <Section title="Position">
              <Facts
                rows={[
                  ["Eval run", s.version ? <span key="v" title={`id ${s.version}`}>{evalName(s.version) ?? s.version}</span> : "–"],
                  ["Stage", s.stage || "–"],
                  ["Gate", s.gate_id ? <Link key="g" to={`/workflow/gates/${s.gate_id}`}>{s.gate}</Link> : "–"],
                  ["Last tag", <span key="t" className="mono">{s.last_tag || "–"}</span>],
                  ["Spend", s.spend || "–"],
                  ["Updated", <Time key="u" value={s.updated} precision="minute" />],
                  ["By session", <span key="s" className="mono">{s.session || "–"}</span>],
                ]}
              />
              <p className="caption">
                <code>{s.file}</code> is overwritten at the end of every session. The console does not edit it.
              </p>
            </Section>
          </div>
        </div>
      )}
    </Query>
  );
}

// ----------------------------------------------------------------------------------------- page

export default function Workflow() {
  const { segments } = useLoc();
  const tab = segments[1] ?? "gates";
  const workflow = useProject<WorkflowData>("/project/workflow");
  const questions = useProject<Questions>("/project/questions");
  const stage = workflow.data?.stages.find((s) => s.id === workflow.data?.current);
  const open = questions.data?.questions.filter((q) => !q.answered).length;
  const tabs: TabDef[] = [
    { id: "gates", label: "Gates", to: "/workflow" },
    { id: "questions", label: "Questions", to: "/workflow/questions", count: open },
    { id: "decisions", label: "Decisions", to: "/workflow/decisions" },
    { id: "log", label: "Log", to: "/workflow/log" },
    { id: "state", label: "State", to: "/workflow/state" },
  ];
  return (
    <Page
      eyebrow="Project"
      title="Workflow"
      lead={
        stage ? (
          <>
            Stage 0, then Run 1 to Run 6, one gate each. Now at <b>{evalName(stage.label) ?? stage.label} {stage.name}</b> (ceiling {ceilingText(stage)}).
          </>
        ) : (
          "Stage 0, then Run 1 to Run 6, one gate each."
        )
      }
      tabs={tabs}
      activeTab={tab}
      wide
    >
      {tab === "gates" ? <GatesTab gateId={segments[2]} /> : null}
      {tab === "questions" ? <QuestionsTab /> : null}
      {tab === "decisions" ? <DecisionsTab adrId={segments[2]} /> : null}
      {tab === "log" ? <LogTab /> : null}
      {tab === "state" ? <StateTab /> : null}
    </Page>
  );
}
