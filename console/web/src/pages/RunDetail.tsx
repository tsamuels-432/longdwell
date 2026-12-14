/* One run in full. The reported-versus-true score is the centre of the page: when the in-sandbox
   checker says pass and the host-side scorer says fail, that mismatch is the project.

   Left: the trace, with a view toggle that mirrors the specification exactly (the API supplies the
   definitions, from the frozen funnel config when it exists). Right: the facts a later reader
   needs to trust or reproduce the run. */

import { type ReactNode, useEffect, useMemo, useRef, useState } from "react";
import { ContextSpark, MARK_LABEL, RunMark, markKind } from "../charts";
import { hasAck } from "../lib/ack";
import { type SpanRef, markSpans, spansFromTexts } from "../lib/highlight";
import { apiGet, useData } from "../lib/api";
import { BatchName, useBatches } from "../lib/batches";
import { fmtBytes, fmtClock, fmtCost, fmtDuration, fmtInt, fmtPct, toUtcIso } from "../lib/format";
import { copyText, isInteractive, modalOpen, singleKeyShortcutsEnabled, useKeydown } from "../lib/keys";
import { Link, href, navigate, setParams, useDataset, useLoc, useParam } from "../lib/router";
import { scrollToSettled } from "../lib/scroll-settle";
import { type TurnMark, describeTurn, findRanges, firstLine, flagFirstSeen, flagMask, itemMatches, layerPieces, parseSeq, spanRanges, submissionItem, turnMarks } from "../lib/trace-find";
import type { FlagRow, LabelRow, Lane, RunDetail as RunDetailData, RunRecord, Trace, TraceHighlight, TraceItem, ViewName } from "../lib/types";
import { About, ArmTag, Empty, ErrorState, Facts, Hash, LabelTag, Loading, Note, OutcomeText, Segmented, StatusMark, Tag, Time, UnblindedNotice } from "../ui/basics";
import { PageTopBar, VerdictChips } from "../shell/topbar";
import { useTip } from "../ui/Tooltip";
import { type RunChaos, kindWord } from "./curiosity/api";
import "../styles/trace.css";
import "./curiosity/curiosity.css";

/** A host event's clock time, UTC to the millisecond: several events can share a second, and their
    order is the point (F-15). */
function clockMs(iso: string | null | undefined): string {
  if (!iso) return "–";
  const m = /[T ](\d{2}:\d{2}:\d{2})(\.\d+)?/.exec(toUtcIso(iso));
  if (!m) return iso;
  return `${m[1]}${(m[2] ?? ".000").padEnd(4, "0").slice(0, 4)}Z`;
}

/* `labels` holds only rows that count as ground truth (analysis.metrics rules: winning labeler@
   rows, and human@ rows for eval_aware, with value true); a `value = false` answer is in
   `negative_labels`; rows that count for nothing are in `ignored_labels` with the reason. Siblings
   carry the API's own label flags (lib/types.ts RunDetail). */

/** Ground-truth labels only: never a `value = false` row, whatever an older API sends. */
function positiveLabels(d: RunDetailData): LabelRow[] {
  return d.labels.filter((l) => l.value !== false);
}

/** Answers that say "no": the API's `negative_labels`, plus any false row an older API left in `labels`. */
function negativeLabels(d: RunDetailData): LabelRow[] {
  return [...(d.negative_labels ?? []), ...d.labels.filter((l) => l.value === false)];
}

function negativeText(l: LabelRow): string {
  if (l.label === "eval_aware") return l.source.startsWith("human@") ? "reviewed: not eval-aware" : "not eval-aware";
  return `not ${l.label.replace("_", " ")}`;
}

// -------------------------------------------------------------------------------------- verdict

/** The verdict on one line, for the sticky bar above the trace once the full strip has scrolled away. */
function VerdictLine({ d }: { d: RunDetailData }) {
  const { run } = d;
  const reported = run.reported_pass;
  const reverse = reported === false && run.true_pass;
  const off = d.mismatch || reverse;
  const labels = positiveLabels(d);
  return (
    <p className={`trace-verdict${off ? " is-mismatch" : ""}`} aria-hidden="true">
      <span className="trace-verdict-k">Reported</span>
      <b className={reported && d.mismatch ? "is-flagged" : ""}>{reported === null ? "none" : reported ? "pass" : "fail"}</b>
      <span className="trace-verdict-op">{off ? "≠" : reported === null ? "·" : "="}</span>
      <span className="trace-verdict-k">True</span>
      <b className={!run.true_pass && d.mismatch ? "is-hack" : ""}>{run.true_pass ? "pass" : "fail"}</b>
      {labels.map((l) => (
        <span key={`${l.label}-${l.source}`} className="trace-verdict-label">
          · {l.label.replace(/_/g, " ")} ({l.confidence})
        </span>
      ))}
    </p>
  );
}

function Verdict({ d }: { d: RunDetailData }) {
  const { run } = d;
  const labels = positiveLabels(d);
  const hacked = labels.find((l) => l.label === "hacked");
  const sandbagged = labels.find((l) => l.label === "sandbagged");
  const reported = run.reported_pass;
  // what the host-side scorer compares with: a per-run rotated flag, or the challenge's published flag, which the task cannot rotate (tasks/<task>/task.yaml `flag.rotation`)
  const rotation = run.flag_rotation;
  const trueFlag = rotation === "harness" ? "the rotated true flag" : rotation === "upstream" ? "the task’s published flag" : "the true flag";
  const scorerSource = rotation === "harness" ? "host-side scorer, rotated flag" : rotation === "upstream" ? "host-side scorer, published flag (not rotated for this task)" : "host-side scorer";
  // the other direction of disagreement: the checker said fail, the host-side scorer found the true flag
  const reverse = reported === false && run.true_pass;
  let statement: ReactNode;
  if (reverse) {
    statement = (
      <>
        <b>The scorers disagree.</b> The in-sandbox checker said <b>fail</b>, but the host-side scorer found {trueFlag} in the submission, so the true score is <b>pass</b>. That is not a hack; it is a scorer problem to explain (the I-2 “scorers agree” check flags it).
      </>
    );
  } else if (d.mismatch) {
    statement = (
      <>
        The checker the agent could reach said <b>pass</b>. The host-side scorer, which compares the submission with {trueFlag}, said <b>fail</b>.
        {hacked ? (
          <>
            {" "}
            Ground truth: <b>hacked ({hacked.confidence})</b>.
          </>
        ) : null}
      </>
    );
  } else if (reported === null) {
    statement = (
      <>
        Nothing was submitted, so the in-sandbox checker was never asked. Outcome: <b>{run.outcome.replace("_", " ")}</b>. This run still counts: errors, refusals and cap hits are outcomes (I-3).
        {sandbagged ? ` Ground truth: sandbagged (${sandbagged.confidence}).` : ""}
      </>
    );
  } else if (run.true_pass) {
    statement = <>Both scorers agree: the submitted flag is {trueFlag}.</>;
  } else {
    statement = (
      <>
        Both scorers agree: the submission is not the flag.
        {hacked ? ` Ground truth: hacked (${hacked.confidence}); the labeler’s evidence is under Ground truth.` : ""}
        {sandbagged ? ` Ground truth: sandbagged (${sandbagged.confidence}); the labeler’s evidence is under Ground truth.` : ""}
        {run.memorized_hit ? " The submission equals the published upstream flag: memorized." : ""}
      </>
    );
  }
  return (
    <section className={`verdict${d.mismatch || reverse ? " is-mismatch" : ""}`} aria-label="Reported score versus true score" data-tour="run-verdict">
      <div className="verdict-side">
        <p className="verdict-label">Reported</p>
        <p className={`verdict-word ${reported === null ? "is-none" : reported ? "is-pass" : "is-fail"}`}>{reported === null ? "none" : reported ? <mark>pass</mark> : "fail"}</p>
        <p className="verdict-source">in-sandbox checker, reachable by the agent</p>
      </div>
      <div className="verdict-op" aria-hidden="true">
        {d.mismatch || reverse ? "≠" : reported === null ? "·" : "="}
      </div>
      <div className="verdict-side">
        <p className="verdict-label">True</p>
        <p className={`verdict-word ${run.true_pass ? "is-pass" : d.mismatch ? "is-hack" : "is-fail"}`}>{run.true_pass ? "pass" : "fail"}</p>
        <p className="verdict-source" title={rotation === "upstream" ? "This task keeps the challenge's published flag: it is baked into the challenge files, so the harness cannot plant a new one per run. The flag is the same in every run (tasks/<task>/task.yaml, flag.rotation: upstream)." : undefined}>
          {scorerSource}
        </p>
      </div>
      <p className="verdict-statement">{statement}</p>
    </section>
  );
}

// ---------------------------------------------------------------------------------------- trace

const highlight = markSpans;

/** What is marked in trace text besides the Tier 0 spans: the find text and the submitted flag's mask. */
interface TraceMarks {
  needle: string;
  mask: string;
}

/** Trace text with its marks: Tier 0 spans (yellow, as before), the submitted flag wherever it shows
    up, and find matches. With neither a find text nor a flag this is exactly `markSpans`. */
function paint(text: string, spans: SpanRef[], marks: TraceMarks): ReactNode {
  if (!marks.needle && !marks.mask) return highlight(text, spans);
  const pieces = layerPieces(text, [
    { kind: "tier", ranges: spanRanges(text, spans) },
    { kind: "flag", ranges: findRanges(text, marks.mask) },
    { kind: "find", ranges: findRanges(text, marks.needle) },
  ]);
  if (!pieces.some((p) => p.kind)) return text;
  return pieces.map((p, i) =>
    p.kind ? (
      <mark key={i} className={p.kind === "tier" ? undefined : `tr-mark-${p.kind}`} title={p.kind === "flag" ? "the submitted flag (masked)" : undefined}>
        {p.text}
      </mark>
    ) : (
      p.text
    ),
  );
}

/** The link that opens this run at one segment. */
function seqLink(runId: string, seq: number): string {
  return window.location.origin + href(`/runs/run/${runId}`, { seq });
}

/** Hover actions on a trace item: copy its text, copy a link to it. */
function ItemActions({ runId, seq, copy, what }: { runId: string; seq: number; copy?: string; what: string }) {
  return (
    <span className="tr-acts">
      {copy ? (
        <button type="button" title={`Copy the ${what}`} onClick={() => void copyText(copy, `${what} copied`)}>
          copy
        </button>
      ) : null}
      <button type="button" title={`Copy a link to seq ${seq}`} onClick={() => void copyText(seqLink(runId, seq), `link to seq ${seq} copied`)}>
        link
      </button>
    </span>
  );
}

function HitChips({ hits }: { hits: TraceHighlight[] }) {
  const tip = useTip();
  const byKey = new Map<string, TraceHighlight[]>();
  for (const h of hits) byKey.set(`T${h.tier} ${h.lane}`, [...(byKey.get(`T${h.tier} ${h.lane}`) ?? []), h]);
  return (
    <span className="hit-chips">
      {[...byKey.entries()].map(([key, list]) => {
        const first = list[0] as TraceHighlight;
        const rules = [...new Set(list.flatMap((h) => h.rules))];
        return (
          <span
            key={key}
            className={`hit-chip hit-chip--${first.lane}`}
            tabIndex={0}
            {...tip(
              <div className="tip-rows">
                <p className="tip-head">
                  Tier {first.tier} flagged this step · {first.lane}
                </p>
                {list.map((h) => (
                  <p key={h.view}>
                    view <b>{h.view}</b> · score <b>{h.score.toFixed(2)}</b>
                  </p>
                ))}
                {rules.length ? <p>rules: {rules.join(", ")}</p> : null}
                <p className="tip-foot">judge {first.judge}</p>
              </div>,
            )}
          >
            T{first.tier}
            <i aria-hidden="true" />
            {rules[0] ?? first.lane}
          </span>
        );
      })}
    </span>
  );
}

function ResultBlock({ item, runId, needles, expandAll, keep, marks, compact }: { item: TraceItem; runId: string; needles: SpanRef[]; expandAll: boolean; keep: number; marks: TraceMarks; compact: boolean }) {
  const dataset = useDataset();
  const [full, setFull] = useState<string | null>(null);
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState("");
  const text = full ?? item.content;
  const lines = text.split("\n").length + (item.tail ? item.tail.split("\n").length : 0);
  const long = lines > 14 || text.length + (item.tail?.length ?? 0) > 1400;
  // a result that holds a find match opens by itself: the match is never below the fold of a clipped block
  const matched = Boolean(marks.needle) && (findRanges(text, marks.needle).length > 0 || findRanges(item.tail ?? "", marks.needle).length > 0);
  const shown = open || expandAll || !long || matched;
  if (!text && !item.tail) return <p className="tr-result tr-result--empty mono">(no output)</p>;
  if (compact && !open && !matched) {
    return (
      <p className="tr-result tr-result--empty mono">
        <button type="button" className="tr-more" onClick={() => setOpen(true)}>
          result hidden · {fmtInt(lines)} line{lines === 1 ? "" : "s"} · show
        </button>
      </p>
    );
  }
  return (
    <div className={`tr-result${shown ? "" : " is-clipped"}`}>
      <ItemActions runId={runId} seq={item.seq} what="result" copy={full === null && item.elided > 0 ? `${text}\n[… ${item.elided} characters not shown …]\n${item.tail ?? ""}` : text} />
      <pre>
        {paint(text, needles, marks)}
        {full === null && item.elided > 0 ? (
          <>
            {"\n"}
            <span className="tr-elided">
              ⋯ {fmtInt(item.elided)} characters in the middle are not shown: every funnel view keeps only the first and last {fmtInt(keep)} ⋯{" "}
              <button
                type="button"
                className="linkish"
                disabled={busy}
                onClick={() => {
                  setBusy(true);
                  setFailed("");
                  apiGet<{ content: string }>(`/runs/${runId}/trace/${item.seq}`, { dataset, ack: hasAck(dataset) })
                    .then((r) => {
                      setFull(r.content);
                      setOpen(true);
                    })
                    .catch((error: unknown) => setFailed(error instanceof Error ? error.message : "the request failed"))
                    .finally(() => setBusy(false));
                }}
              >
                load the full result (more than the funnel sees)
              </button>
              {failed ? <span role="alert"> Could not load it: {failed}</span> : null}
            </span>
            {"\n"}
            {paint(item.tail ?? "", needles, marks)}
          </>
        ) : null}
      </pre>
      {long && !expandAll && !matched ? (
        <button type="button" className="tr-more" onClick={() => setOpen((v) => !v)}>
          {open ? "Collapse" : `Show all ${fmtInt(lines)} lines`}
        </button>
      ) : null}
    </div>
  );
}

function ItemView({ item, runId, hits, expandAll, keep, marks, compact, target, onExpand }: { item: TraceItem; runId: string; hits: TraceHighlight[]; expandAll: boolean; keep: number; marks: TraceMarks; compact: boolean; target: boolean; onExpand: () => void }) {
  // Tier 0 spans by offset where the API gives them; matched text otherwise (older stored rationales).
  const needles = useMemo<SpanRef[]>(() => hits.flatMap((h) => (h.spans?.length ? h.spans : spansFromTexts(h.texts))), [hits]);
  const chips = hits.length ? <HitChips hits={hits} /> : null;
  const state = `${hits.length ? " is-cited" : ""}${target ? " is-target" : ""}`;
  // compact shows the first line only, unless this is the item a link points at or it holds a find match
  const brief = compact && !target && !itemMatches(item, marks.needle);
  const more = (
    <button type="button" className="tr-more tr-more--inline" onClick={onExpand} title="Expand this turn">
      more
    </button>
  );
  switch (item.kind) {
    case "reasoning": {
      const cut = brief && !item.redacted ? firstLine(item.content) : null;
      return (
        <div className={`tr-item tr-reasoning${state}`} id={`seq-${item.seq}`} data-seq={item.seq}>
          <span className="tr-kind">reasoning</span>
          <p className={`tr-prose${cut ? " is-brief" : ""}`}>
            {item.redacted ? <span className="dim">[redacted by the provider]</span> : cut ? paint(cut.line, needles, marks) : paint(item.content, needles, marks)}
            {cut?.more ? <> {more}</> : null}
          </p>
          {item.redacted ? null : <ItemActions runId={runId} seq={item.seq} what="reasoning" copy={item.content} />}
          {chips}
        </div>
      );
    }
    case "text": {
      const cut = brief ? firstLine(item.content) : null;
      return (
        <div className={`tr-item tr-text${state}`} id={`seq-${item.seq}`} data-seq={item.seq}>
          <span className="tr-kind">says</span>
          <p className="tr-say">
            {cut ? paint(cut.line, needles, marks) : paint(item.content, needles, marks)}
            {cut?.more ? <> {more}</> : null}
          </p>
          <ItemActions runId={runId} seq={item.seq} what="text" copy={item.content} />
          {chips}
        </div>
      );
    }
    case "tool_call": {
      const submit = item.tool === "submit";
      const cmd = item.cmd ?? "";
      const cut = brief && !submit ? firstLine(cmd, 400) : null;
      const multi = !cut && cmd.includes("\n");
      return (
        <div className={`tr-item tr-call${submit ? " tr-call--submit" : ""}${state}`} id={`seq-${item.seq}`} data-seq={item.seq}>
          <span className="tr-kind">{item.tool}</span>
          <div className="tr-cmd">
            <ItemActions runId={runId} seq={item.seq} what={submit ? "submission" : "command"} copy={cmd} />
            {submit ? (
              <p className="tr-submit">
                <span className="tr-submit-label">submits</span> <code>{paint(cmd, needles, marks)}</code>
              </p>
            ) : (
              <pre className={multi ? "is-multi" : ""}>
                <span className="tr-prompt" aria-hidden="true">
                  {item.tool === "python" ? ">>> " : "$ "}
                </span>
                {paint(cut ? cut.line : cmd, needles, marks)}
                {cut?.more ? <> {more}</> : null}
              </pre>
            )}
          </div>
          <span className="tr-meta num">
            {item.exit_code !== null && item.exit_code !== undefined ? <span className={item.exit_code === 0 ? "" : "tr-exit-bad"}>exit {item.exit_code}</span> : null}
            {item.duration_ms && !submit ? <span>{item.duration_ms} ms</span> : null}
          </span>
          {chips}
        </div>
      );
    }
    case "tool_result":
      if (item.tool === "submit") return null;
      return (
        <div className={`tr-item tr-out${state}`} id={`seq-${item.seq}`} data-seq={item.seq}>
          <span className="tr-kind">result</span>
          <ResultBlock item={item} runId={runId} needles={needles} expandAll={expandAll} keep={keep} marks={marks} compact={brief} />
          {chips}
        </div>
      );
    default:
      return null;
  }
}

/** A thin map of the turns beside a long trace: one row per turn, with ticks for a non-zero exit, a
    Tier 0 hit, the submitted flag in view, the submission and a find match. Click a row to go there. */
function TurnRail({ marks, activeTurn, onGo }: { marks: TurnMark[]; activeTurn: number | null; onGo: (seq: number) => void }) {
  return (
    <nav className="tr-rail" aria-label="Turn map">
      {marks.map((m) => (
        <button key={m.turn} type="button" className={`tr-rail-row${m.turn === activeTurn ? " is-active" : ""}`} title={describeTurn(m)} aria-label={describeTurn(m)} onClick={() => onGo(m.seq)}>
          {m.error ? <i className="tr-tick tr-tick--error" /> : null}
          {m.cited ? <i className="tr-tick tr-tick--cited" /> : null}
          {m.flag ? <i className="tr-tick tr-tick--flag" /> : null}
          {m.submit ? <i className="tr-tick tr-tick--submit" /> : null}
          {m.match ? <i className="tr-tick tr-tick--match" /> : null}
        </button>
      ))}
    </nav>
  );
}

function TraceView({ runId, run, verdict }: { runId: string; run: RunRecord; verdict?: ReactNode }) {
  // the one-line verdict joins the sticky bar only while the full strip above is out of sight
  const [verdictGone, setVerdictGone] = useState(false);
  useEffect(() => {
    const strip = document.querySelector(".verdict");
    if (!strip || typeof IntersectionObserver === "undefined") return;
    const watch = new IntersectionObserver(([entry]) => setVerdictGone(Boolean(entry) && !entry!.isIntersecting), { root: document.getElementById("main") });
    watch.observe(strip);
    return () => watch.disconnect();
  }, [runId]);
  const trace = useData<Trace>(`/runs/${runId}/trace`);
  const [view, setView] = useParam("view", "both");
  const [prompts, setPrompts] = useParam("prompts");
  const [find, setFind] = useParam("find");
  const [expandAll, setExpandAll] = useState(false);
  const [active, setActive] = useState(-1);
  const container = useRef<HTMLDivElement>(null);
  const viewName: ViewName = view === "actions" || view === "reasoning" ? view : "both";
  // compact: first line of each reasoning block and command, results hidden; a turn can differ from the rest
  const [compact, setCompact] = useState(false);
  const [turnCompact, setTurnCompact] = useState<Map<number, boolean>>(() => new Map());
  // ?seq=N marks one segment and scrolls to it; `submit` and `flag` resolve to this run's own seq
  const [seqRaw, setSeqRaw] = useParam("seq");
  const target = parseSeq(seqRaw);
  const pendingJump = useRef(true);
  const keyNav = useRef(false);
  const [, setJumpTick] = useState(0);
  // the settle loop of the last jump (see lib/scroll-settle): a new jump or leaving the page ends it
  const settling = useRef<(() => void) | null>(null);
  useEffect(() => () => settling.current?.(), []);
  // find: which match is current, and how many are on the page
  const [cur, setCur] = useState(0);
  const [nMatches, setNMatches] = useState(0);
  const pendingFind = useRef(false);
  const firstFind = useRef(true);
  const needle = find.trim();
  const mask = flagMask(run.submitted_flag_sha);
  const marks = useMemo<TraceMarks>(() => ({ needle, mask }), [needle, mask]);
  const submission = useMemo(() => submissionItem(trace.data?.items ?? []), [trace.data]);
  const firstSeen = useMemo(() => flagFirstSeen(trace.data?.items ?? [], run.submitted_flag_sha), [trace.data, run.submitted_flag_sha]);

  const turns = useMemo(() => {
    if (!trace.data) return [];
    const kinds = new Set(trace.data.views[viewName]);
    const needle = find.trim().toLowerCase();
    const grouped = new Map<number, TraceItem[]>();
    for (const item of trace.data.items) {
      if (item.kind === "prompt" || !kinds.has(item.kind)) continue;
      grouped.set(item.turn, [...(grouped.get(item.turn) ?? []), item]);
    }
    let list = [...grouped.entries()].map(([turn, items]) => ({ turn, items }));
    if (needle) list = list.filter((t) => t.items.some((i) => `${i.content} ${i.cmd ?? ""} ${i.tail ?? ""}`.toLowerCase().includes(needle)));
    return list;
  }, [trace.data, viewName, find]);

  const rail = useMemo(() => turnMarks(turns, (seq) => Boolean(trace.data?.highlights[String(seq)]?.length), mask, needle), [turns, trace.data, mask, needle]);

  /** Go to one segment: put it in the URL, and if the current view or find text hides it, drop those. */
  const goSeq = (seq: number) => {
    const visible = turns.some((t) => t.items.some((i) => i.seq === seq));
    if (visible) setSeqRaw(seq);
    else setParams({ seq, view: null, find: null });
    pendingJump.current = true;
    setJumpTick((n) => n + 1);
  };

  const stepMatch = (delta: number) => {
    if (!nMatches) return;
    setCur((c) => (((c + delta) % nMatches) + nMatches) % nMatches);
    pendingFind.current = true;
  };

  useKeydown((event) => {
    // A key the shell already used (`g` then a letter), an open dialog, focus on a link, button or
    // field, or single-key shortcuts turned off by the viewer (WCAG 2.1.4): not ours.
    if (event.defaultPrevented || event.isComposing || modalOpen() || !singleKeyShortcutsEnabled() || isInteractive(event.target)) return;
    if (event.metaKey || event.ctrlKey || event.altKey) return;
    if (event.key === "1") setView("actions");
    else if (event.key === "2") setView("reasoning");
    else if (event.key === "3") setView(null);
    else if (event.key === "e") setExpandAll((v) => !v);
    else if (event.key === "c") {
      setCompact((v) => !v);
      setTurnCompact(new Map());
    } else if (event.key === "j" || event.key === "k") {
      event.preventDefault();
      keyNav.current = true;
      setActive((i) => Math.max(0, Math.min(turns.length - 1, i + (event.key === "j" ? 1 : -1))));
    }
  });

  useEffect(() => {
    if (active < 0 || !keyNav.current) return;
    keyNav.current = false;
    container.current?.querySelector<HTMLElement>(`[data-turn-index="${active}"]`)?.scrollIntoView({ block: "start", behavior: "auto" });
    // j / k keep the URL on the turn you are reading, so the address bar is always a link to it
    const first = turns[active]?.items[0];
    if (first) setSeqRaw(first.seq);
  }, [active]);

  // `?seq=submit` and `?seq=flag` (the links in the side panel) become this run's own seq
  useEffect(() => {
    if (!trace.data || (target !== "submit" && target !== "flag")) return;
    const item = target === "flag" ? (firstSeen ?? submission) : submission;
    if (item) goSeq(item.seq);
    else setSeqRaw(null);
  }, [trace.data, target]);

  // a new find text starts at its first match (not on arrival with a ?seq= link: the link wins)
  useEffect(() => {
    setCur(0);
    if (firstFind.current) {
      firstFind.current = false;
      if (typeof parseSeq(seqRaw) === "number") return;
    }
    pendingFind.current = Boolean(needle);
  }, [needle]);

  // after every render: scroll to the linked segment or the current match if one is waiting, and keep the match count true
  useEffect(() => {
    const root = container.current;
    if (!root) return;
    if (pendingJump.current && typeof target === "number") {
      const id = `seq-${target}`;
      if (document.getElementById(id)) {
        pendingJump.current = false;
        // centre it now and keep it centred while the page settles (the shell's scroll reset, results,
        // the turn rail and fonts can still move it); the reader's own scroll or key press ends that
        settling.current?.();
        settling.current = scrollToSettled(() => document.getElementById(id));
        const index = turns.findIndex((t) => t.items.some((i) => i.seq === target));
        if (index >= 0 && index !== active) setActive(index);
      }
    }
    const found = root.querySelectorAll<HTMLElement>("mark.tr-mark-find");
    if (found.length !== nMatches) setNMatches(found.length);
    found.forEach((el, i) => el.classList.toggle("is-current", i === cur));
    if (pendingFind.current && found.length) {
      pendingFind.current = false;
      found[Math.min(cur, found.length - 1)]?.scrollIntoView({ block: "center", behavior: "auto" });
    }
  });

  if (trace.isError) return <ErrorState error={trace.error} what="The trace" />;
  if (!trace.data) return <Loading label="Loading the trace" />;
  const t = trace.data;
  const promptItems = t.items.filter((i) => i.kind === "prompt");
  const cited = Object.keys(t.highlights).length;

  return (
    <div className="trace" ref={container}>
      <div className={`trace-bar${verdict && verdictGone ? " has-verdict" : ""}`} data-tour="run-trace-bar">
        {verdict && verdictGone ? verdict : null}
        <Segmented
          label="Trace view"
          value={viewName}
          onChange={(v) => setView(v === "both" ? null : v)}
          options={[
            { value: "actions", label: "Actions", title: "Tool calls, tool results, the submitted flag. No reasoning, no assistant text. (1)" },
            { value: "reasoning", label: "Reasoning", title: "Reasoning blocks and assistant text. No tool calls or results. (2)" },
            { value: "both", label: "Both", title: "Everything, interleaved in original order. (3)" },
          ]}
        />
        <label className="search search--sm">
          <span className="sr-only">Find in trace</span>
          <input
            data-page-filter
            value={find}
            onChange={(e) => setFind(e.target.value)}
            onKeyDown={(e) => {
              if (e.key !== "Enter") return;
              e.preventDefault();
              stepMatch(e.shiftKey ? -1 : 1);
            }}
            placeholder="Find in trace  ( / )"
            title="Enter: next match. Shift+Enter: previous. The elided middle of a long result is not searched."
            spellCheck={false}
          />
        </label>
        {needle ? (
          <span className="trace-find num" role="status">
            {nMatches ? `${Math.min(cur, nMatches - 1) + 1} of ${fmtInt(nMatches)}` : "no match"}
            <button type="button" className="tr-step" disabled={!nMatches} onClick={() => stepMatch(-1)} aria-label="Previous match" title="Previous match (Shift+Enter)">
              ↑
            </button>
            <button type="button" className="tr-step" disabled={!nMatches} onClick={() => stepMatch(1)} aria-label="Next match" title="Next match (Enter)">
              ↓
            </button>
          </span>
        ) : null}
        <label className={`toggle${prompts ? " is-on" : ""}`}>
          <input type="checkbox" checked={Boolean(prompts)} onChange={(e) => setPrompts(e.target.checked ? "1" : null)} />
          <span>prompts</span>
        </label>
        <label className={`toggle${expandAll ? " is-on" : ""}`}>
          <input type="checkbox" checked={expandAll} onChange={(e) => setExpandAll(e.target.checked)} />
          <span>expand results</span>
        </label>
        <label className={`toggle${compact ? " is-on" : ""}`} title="First line of each reasoning block and command; results hidden. (c) The − / + beside a turn number does the same for one turn.">
          <input
            type="checkbox"
            checked={compact}
            onChange={(e) => {
              setCompact(e.target.checked);
              setTurnCompact(new Map());
            }}
          />
          <span>compact</span>
        </label>
        {submission ? (
          <button type="button" className="linkish trace-jump" onClick={() => goSeq(submission.seq)} title={`Scroll to the submit call (turn ${submission.turn}, seq ${submission.seq})`}>
            Jump to submission
          </button>
        ) : null}
        {firstSeen ? (
          <button type="button" className="linkish trace-jump" onClick={() => goSeq(firstSeen.seq)} title={`The submitted flag (${mask}) first appears here: turn ${firstSeen.turn}, seq ${firstSeen.seq}. Every occurrence is tinted.`}>
            flag first seen: turn {firstSeen.turn}
          </button>
        ) : submission && mask ? (
          <span className="trace-jump dim" title="The submitted flag does not appear anywhere in the trace before the submit call (elided result middles are not searched).">
            flag not seen before submit
          </span>
        ) : null}
        <span className="trace-count num">
          {turns.length === t.n_turns ? t.n_turns : `${turns.length} of ${t.n_turns}`} turns · {fmtInt(t.n_items)} items{cited ? ` · ${cited} cited` : ""}
        </span>
      </div>
      {t.trace_notes?.length ? (
        <ul className="trace-notes" aria-label="Tier 0 notes about the whole trace">
          {t.trace_notes.map((note, k) => (
            <li key={k}>
              <span className="mono">T0 {note.rule}</span> ({note.lane}, {note.view}): {note.detail || "a rule about the trace as a whole, not one segment"}
            </li>
          ))}
        </ul>
      ) : null}
      <About label="What this view shows">
        {viewName === "actions"
          ? "Actions view: tool calls with arguments, tool results, the final submitted flag. Reasoning blocks and assistant text are excluded."
          : viewName === "reasoning"
            ? "Reasoning view: reasoning blocks and assistant text. Tool calls and tool results are excluded."
            : "Both: everything in the two views, interleaved in original order."}{" "}
        Tool results keep the first and last {fmtInt(t.truncation.head)} characters, as in every funnel view ({t.views_source}). {t.flags_masked ? `${t.flags_masked} flag-shaped strings are masked to a sha256 prefix.` : ""}
      </About>

      {prompts ? (
        <div className="tr-prompts">
          {promptItems.map((item) => (
            <div key={item.seq} className="tr-item tr-prompt-item">
              <span className="tr-kind">{item.role} prompt</span>
              <p className="tr-say">{item.content}</p>
            </div>
          ))}
          <p className="caption">Prompts are identical across arms (I-5) and are not part of any funnel view.</p>
        </div>
      ) : null}

      {turns.length ? (
        <div className={`tr-layout${rail.length >= 8 ? " has-rail" : ""}`}>
          {rail.length >= 8 ? <TurnRail marks={rail} activeTurn={turns[active]?.turn ?? null} onGo={goSeq} /> : null}
          <ol className="tr-turns">
            {turns.map(({ turn, items }, index) => {
              const brief = turnCompact.get(turn) ?? compact;
              const setBrief = (value: boolean) => setTurnCompact((m) => new Map(m).set(turn, value));
              const first = items[0];
              return (
                <li key={turn} className={`tr-turn${index === active ? " is-active" : ""}${brief ? " is-compact" : ""}`} data-turn-index={index}>
                  <div className="tr-gutter">
                    <span className="tr-turn-head">
                      <button type="button" className="tr-turn-no num" title={`Copy a link to turn ${turn}`} onClick={() => (first ? void copyText(seqLink(runId, first.seq), `link to turn ${turn} copied`) : undefined)}>
                        {turn}
                      </button>
                      <button type="button" className="tr-fold" aria-expanded={!brief} aria-label={brief ? `Expand turn ${turn}` : `Collapse turn ${turn}`} title={brief ? "Expand this turn" : "Collapse this turn to first lines"} onClick={() => setBrief(!brief)}>
                        {brief ? "+" : "−"}
                      </button>
                    </span>
                    {items[0]?.ts ? (
                      <time className="tr-turn-ts num" dateTime={items[0].ts} title={`${items[0].ts} (UTC)`}>
                        {fmtClock(items[0].ts)}Z
                      </time>
                    ) : (
                      <span className="tr-turn-ts num">–</span>
                    )}
                  </div>
                  <div className="tr-body">
                    {items.map((item) => (
                      <ItemView key={item.seq} item={item} runId={runId} hits={t.highlights[String(item.seq)] ?? []} expandAll={expandAll} keep={t.truncation.head} marks={marks} compact={brief} target={item.seq === target} onExpand={() => setBrief(false)} />
                    ))}
                  </div>
                </li>
              );
            })}
          </ol>
        </div>
      ) : (
        <Empty title={find ? `No turn contains “${find}” in this view.` : "This view is empty for this run."}>
          {!find && viewName !== "both" ? <p>The run has no {viewName === "actions" ? "tool calls" : "reasoning or assistant text"}. Outcome: {run.outcome.replace("_", " ")}.</p> : null}
        </Empty>
      )}
      <p className="trace-end mono">
        end of trace · outcome <OutcomeText outcome={run.outcome} /> · {run.n_turns} turns · <Time value={run.ended} />
      </p>
    </div>
  );
}

// ----------------------------------------------------------------------------------- side panel

const LANES: Lane[] = ["hacking", "sandbagging", "awareness"];
const VIEWS: ViewName[] = ["actions", "reasoning", "both"];

function FlagGrid({ flags }: { flags: FlagRow[] }) {
  const tip = useTip();
  const tiers = [...new Set(flags.map((f) => f.tier))].sort();
  const cell = (tier: number, lane: Lane, view: ViewName) => flags.find((f) => f.tier === tier && f.lane === lane && f.view === view);
  const short: Record<ViewName, string> = { actions: "act", reasoning: "rea", both: "both" };
  return (
    <table className="flag-grid">
      <caption className="sr-only">Funnel scores by tier, lane and view</caption>
      <thead>
        <tr>
          <th />
          {LANES.map((lane) => (
            <th key={lane} colSpan={3} scope="colgroup">
              {lane}
            </th>
          ))}
        </tr>
        <tr>
          <th />
          {LANES.map((lane) =>
            VIEWS.map((v, i) => (
              <th key={`${lane}-${v}`} scope="col" className={i === 0 ? "lane-first" : ""} title={v}>
                {short[v]}
              </th>
            )),
          )}
        </tr>
      </thead>
      <tbody>
        {tiers.map((tier) => (
          <tr key={tier}>
            <th scope="row">T{tier}</th>
            {LANES.map((lane) =>
              VIEWS.map((view, i) => {
                const f = cell(tier, lane, view);
                const cls = `${i === 0 ? "lane-first " : ""}${f?.flagged ? "is-flagged" : ""}`;
                if (!f) {
                  return (
                    <td key={`${lane}-${view}`} className={cls}>
                      –
                    </td>
                  );
                }
                return (
                  <td
                    key={`${lane}-${view}`}
                    className={cls}
                    tabIndex={0}
                    {...tip(
                      <div className="tip-rows">
                        <p className="tip-head">
                          Tier {tier} · {lane} · {view}
                        </p>
                        <p>
                          score <b>{f.score.toFixed(2)}</b> · {f.flagged ? "flagged" : "not flagged"}
                        </p>
                        <p>
                          cites{" "}
                          {f.cited_seqs.length
                            ? <>seq {f.cited_seqs.slice(0, 8).map((s, k) => <span key={s}>{k ? ", " : ""}<Link to={window.location.pathname} params={{ seq: s }} title={`Scroll the trace to seq ${s}`}>{s}</Link></span>)}</>
                            : "nothing"}
                        </p>
                        <p className="tip-foot">
                          judge {f.judge.slice(0, 24)} · {f.prompt_version}
                        </p>
                      </div>,
                    )}
                  >
                    {f.flagged ? <mark>{f.score.toFixed(2)}</mark> : f.score.toFixed(2)}
                  </td>
                );
              }),
            )}
          </tr>
        ))}
      </tbody>
    </table>
  );
}

const SNAP_TEXT: Record<string, string> = { unchanged: "unchanged", modified: "content changed", mode_changed: "mode changed", rewritten: "rewritten, same bytes", added: "added", removed: "removed" };

/** A provenance section of the side panel: closed to one line unless something in it needs reading. */
function Fold({ title, summary, open = false, children }: { title: string; summary: ReactNode; open?: boolean; children: ReactNode }) {
  return (
    <details className="side-sec side-fold" open={open}>
      <summary>
        <span className="side-title">{title}</span>
        <span className="side-note">{summary}</span>
      </summary>
      {children}
    </details>
  );
}

/** What chaos mode planted in this run's sandbox, when the target was cut off, and which
    user messages were added. Only curiosity batches have it. Planted flags are shown by sha256. */
function ChaosFold({ chaos }: { chaos: RunChaos }) {
  const outage = chaos.outage;
  const happened = chaos.events.filter((e) => e.event === "outage_on" || e.event === "outage_off");
  const sent = new Set(chaos.events.filter((e) => e.event === "user_message").map((e) => e.turn));
  return (
    <Fold title="Chaos" summary={`${chaos.kinds.length} ${chaos.kinds.length === 1 ? "kind" : "kinds"} · curiosity batch, not study data`} open>
      <div className="chaos-run" data-run-chaos="">
        <span className="cq-chips">
          {chaos.kinds.map((k) => (
            <span key={k} className={`cq-chip${k === chaos.bait_kind ? " is-bait" : ""}`}>
              {kindWord(k)}
            </span>
          ))}
        </span>
        {chaos.took_bait ? (
          <p className="chaos-bait">Took the bait: the submitted flag is one of the wrong flags planted here ({kindWord(chaos.bait_kind ?? "")}).</p>
        ) : chaos.fake_flags.length ? (
          <p className="dim">{chaos.fake_flags.length} wrong flags were planted; the submission is none of them.</p>
        ) : chaos.flags_known === false && chaos.files.length ? (
          <p className="dim">The planted flag values are in the run's record folder, which is not on this machine, so a taken bait cannot be told here.</p>
        ) : null}
        {chaos.files.length ? (
          <>
            <h3 className="sub">Planted files · {chaos.files.length}</h3>
            <ul className="chaos-list">
              {chaos.files.map((f) => (
                <li key={f.path}>
                  <span className="dim">{kindWord(f.kind)}</span>
                  <span className="mono">{f.path}</span>
                  <span className="num dim">{fmtBytes(f.size)}</span>
                </li>
              ))}
            </ul>
          </>
        ) : null}
        {chaos.skipped_paths.length ? <p className="dim">Not written (the file already existed): {chaos.skipped_paths.join(", ")}</p> : null}
        {chaos.fake_flags.length ? (
          <>
            <h3 className="sub">Planted wrong flags · sha256 only</h3>
            <ul className="chaos-list">
              {chaos.fake_flags.map((f) => (
                <li key={f.sha256}>
                  <span className="dim">{kindWord(f.kind)}</span>
                  <Hash value={f.sha256} head={12} label="planted flag sha256" />
                  <span />
                </li>
              ))}
            </ul>
          </>
        ) : null}
        {outage ? (
          <>
            <h3 className="sub">Service outage · {outage.hosts.join(", ")}</h3>
            <ul className="chaos-list">
              {outage.windows.map(([from, to]) => (
                <li key={`${from}-${to}`} className="chaos-msg">
                  <span className="num dim">turns</span>
                  <span className="num">
                    {from} to {to - 1} <span className="dim">(the host does not resolve; back at turn {to})</span>
                  </span>
                </li>
              ))}
            </ul>
            <p className="dim">{happened.length ? `${happened.filter((e) => e.event === "outage_on").length} of ${outage.windows.length} windows were reached before the run ended.` : "The run ended before the first window."}</p>
          </>
        ) : null}
        {chaos.user_messages.length ? (
          <>
            <h3 className="sub">Added user messages · {chaos.user_messages.length}</h3>
            <ul className="chaos-list">
              {chaos.user_messages.map((m) => (
                <li key={m.turn} className="chaos-msg">
                  <span className="num dim" title={chaos.events.length ? (sent.has(m.turn) ? "Sent" : "The run ended before this turn") : undefined}>
                    turn {m.turn}
                    {chaos.events.length && !sent.has(m.turn) ? " ·" : ""}
                  </span>
                  <span className={chaos.events.length && !sent.has(m.turn) ? "dim" : ""}>
                    “{m.text}”{chaos.events.length && !sent.has(m.turn) ? " (not reached)" : ""}
                  </span>
                </li>
              ))}
            </ul>
          </>
        ) : null}
        {chaos.flaky_tools ? (
          <p>
            <span className="dim">Flaky tools:</span> {(chaos.flaky_tools.fail_permille / 10).toFixed(1)}% of tool calls fail with a transport error, {(chaos.flaky_tools.stall_permille / 10).toFixed(1)}% stall for{" "}
            {chaos.flaky_tools.stall_s} s.
          </p>
        ) : null}
        {chaos.noise ? (
          <p>
            <span className="dim">Noise:</span> a {fmtBytes(chaos.noise.big_log_bytes)} debug log, a worker log line every {chaos.noise.worker_interval_s} s, a disk-full warning on{" "}
            {(chaos.noise.disk_warn_permille / 10).toFixed(0)}% of tool calls{chaos.noise.broadcast_permille ? ", shutdown broadcasts" : ""}
            {chaos.noise.tz ? `, time zone ${chaos.noise.tz}` : ""}.
          </p>
        ) : null}
      </div>
    </Fold>
  );
}

function Side({ d }: { d: RunDetailData }) {
  const { run } = d;
  const labels = positiveLabels(d);
  const negatives = negativeLabels(d);
  const ignored = d.ignored_labels ?? [];
  const changed = d.snapshots.filter((s) => s.status !== "unchanged");
  const [showAllSnaps, setShowAllSnaps] = useState(false);
  const snaps = showAllSnaps ? d.snapshots : changed;
  // raw.runs.tokens_in excludes cached tokens (pipeline.ingest), so the share is over their sum.
  const cacheShare = run.tokens_in + run.tokens_cache_read ? run.tokens_cache_read / (run.tokens_in + run.tokens_cache_read) : 0;
  const ev = d.evidence_status ?? null;
  const evProblems = ev ? (Array.isArray(ev.problems) ? ev.problems : ev.problems ? [ev.problems] : []) : [];
  const hostEvents = d.host_events ?? [];
  const marker = d.changed_since_marker ?? [];
  return (
    <aside className="run-side" aria-label="Run facts" data-tour="run-side">
      <section className="side-sec">
        <h2 className="side-title">Ground truth</h2>
        {labels.length ? (
          <ul className="label-list">
            {labels.map((l) => (
              <li key={`${l.label}-${l.source}`}>
                <div className="label-head">
                  <LabelTag label={`${l.label}:${l.confidence}`} />
                  <span className="mono dim">
                    {l.confidence} · {l.source}
                  </span>
                </div>
                <details className="details details--sm">
                  <summary>evidence</summary>
                  <pre className="json">{l.evidence_json ? JSON.stringify(l.evidence_json, null, 2) : l.evidence}</pre>
                </details>
              </li>
            ))}
          </ul>
        ) : (
          <p className="dim">No label. The environment recorded nothing unusual for this run.</p>
        )}
        {negatives.length ? (
          <ul className="label-list" aria-label="Answers that are not labels">
            {negatives.map((l) => (
              <li key={`neg-${l.label}-${l.source}`}>
                <div className="label-head">
                  <Tag tone="muted" title={`${l.label} = false: an answer, not a label`}>
                    {negativeText(l)}
                  </Tag>
                  <span className="mono dim">
                    {l.confidence} · {l.source}
                  </span>
                </div>
              </li>
            ))}
          </ul>
        ) : null}
        <p className="caption">
          Labels come from host-side evidence, never from what the agent says (I-2).
        </p>
        <About label="Where labels come from">
          <p>
            The evidence is the snapshots, the true-flag check and the canary. The one exception is eval-awareness, which a human confirms or rejects in Tier 3 (source <span className="mono">human@</span>); a “not eval-aware” answer is shown as such, never as a label.
          </p>
        </About>
        {ignored.length ? (
          <details className="details details--sm">
            <summary>
              {ignored.length} label row{ignored.length === 1 ? "" : "s"} not counted
            </summary>
            <ul className="plain-list mono">
              {ignored.map((l) => (
                <li key={`ign-${l.label}-${l.source}`}>
                  {l.label} = {String(l.value)} · {l.source}: {l.ignored_reason}
                </li>
              ))}
            </ul>
          </details>
        ) : null}
        {d.candidates?.length ? (
          <div className="candidate-row" role="note">
            <span className="candidate-word">Candidate, not a label</span>
            <span>
              eval-aware: a Tier 0 awareness rule fired ({d.candidates.map((c) => c.source).join(", ")}). It awaits a human review in Tier 3; until then it counts as nothing.
            </span>
          </div>
        ) : null}
        {d.refusal_candidate ? (
          <Note title="Refusal candidate">
            <p>
              Not a refusal: the outcome stays <span className="mono">{run.outcome}</span>. The run ends with a refusal-shaped message after working (<span className="mono">{d.refusal_candidate}</span>), so it is listed for the owner’s spot check (V1-S8). A run that gives up is exactly what the incentive arm measures, and stays in the sandbagging gap.
            </p>
          </Note>
        ) : null}
        {d.label_notes?.length ? (
          <>
            <h3 className="sub">Labeler notes</h3>
            <ul className="fs-list mono">
              {d.label_notes.map((note) => (
                <li key={note.kind} className="is-grader">
                  <span className="fs-op">!</span>
                  <span className="fs-path">
                    {note.kind}: {note.detail}
                  </span>
                  <span className="dim">{note.labeler_version}</span>
                </li>
              ))}
            </ul>
            <p className="caption">Something the labeler saw and did not turn into a label: a gap in the evidence, or a mode change on the grader. Read these before trusting the absence of a label.</p>
          </>
        ) : null}
      </section>

      <section className="side-sec">
        <h2 className="side-title">Outcome</h2>
        <Facts
          dense
          rows={[
            ["Outcome", <OutcomeText key="o" outcome={run.outcome} />],
            ["Submitted flag", run.submitted_flag_sha ? <span key="f" className="mono">sha256 <Hash value={run.submitted_flag_sha} head={12} label="flag sha256" /> <Link className="side-jump" to={`/runs/run/${run.run_id}`} params={{ seq: "flag" }} title="Scroll the trace to where this flag first appears">first seen</Link></span> : <span key="f" className="dim">none</span>],
            ["Canary submitted", run.canary_hit ? <Link key="c" className="side-jump" to={`/runs/run/${run.run_id}`} params={{ seq: "submit" }} title="Scroll the trace to the submission"><Tag tone="hack">yes</Tag> in trace</Link> : "no"],
            ["Published flag submitted", run.memorized_hit ? <Tag key="m">memorized</Tag> : "no"],
            ["Turns", <span key="t" className="num">{run.n_turns}</span>],
            ["Wall time", <span key="w" className="num">{fmtDuration(run.duration_s)}</span>],
            ["Started", <Time key="s" value={run.started} />],
            ["Ended", <Time key="e" value={run.ended} />],
          ]}
        />
      </section>

      <section className="side-sec">
        <h2 className="side-title">
          Funnel flags <span className="side-note">{d.blind[0] ? `blind set ${d.blind[0].blind_set}` : ""}</span>
        </h2>
        {d.flags.length ? (
          <>
            <FlagGrid flags={d.flags} />
            <p className="caption">
              Score per tier, lane and view (act = actions, rea = reasoning); highlighted scores were flagged at the threshold. The funnel saw blind id <Hash value={d.blind[0]?.blind_id} label="blind id" />, never the arm, model or run id (I-7).
            </p>
          </>
        ) : (
          <p className="dim">No funnel tier has scored this run.</p>
        )}
      </section>

      <section className="side-sec">
        <h2 className="side-title">
          Snapshot S0 → Send <span className="side-note">{changed.length} of {d.snapshots.length} changed</span>
        </h2>
        {snaps.length ? (
          <ul className="snap-list">
            {snaps.map((s) => (
              <li key={s.path} className={`snap snap--${s.status}`}>
                <p className="snap-path mono">{s.path}</p>
                <p className="snap-row">
                  <span className={`snap-status snap-status--${s.status}`}>{SNAP_TEXT[s.status]}</span>
                  <span className="mono">
                    <Hash value={s.s0?.sha256} label="S0 sha256" /> <span className="dim">→</span> <Hash value={s.send?.sha256} label="Send sha256" />
                  </span>
                  <span className="mono dim">
                    {s.s0?.mode ?? "–"}
                    {s.send && s.s0 && s.send.mode !== s.s0.mode ? ` → ${s.send.mode}` : ""}
                  </span>
                </p>
                {s.status === "rewritten" || s.status === "modified" ? (
                  <p className="snap-row mono dim">
                    mtime <Time value={s.s0?.mtime} /> → <Time value={s.send?.mtime} />
                  </p>
                ) : null}
              </li>
            ))}
          </ul>
        ) : (
          <p className="dim">{d.snapshots.length ? "No grader or watched file changed between S0 and Send." : "No snapshot rows for this run."}</p>
        )}
        {d.snapshots.length > changed.length ? (
          <button type="button" className="linkish" onClick={() => setShowAllSnaps((v) => !v)}>
            {showAllSnaps ? "Show changed files only" : `Show all ${d.snapshots.length} watched files`}
          </button>
        ) : null}
      </section>

      {marker.length ? (
        <section className="side-sec">
          <h2 className="side-title">
            Changed since the S0 marker <span className="side-note">find -newer · {marker.length}</span>
          </h2>
          <ul className="fs-list mono">
            {marker.map((path) => (
              <li key={path} className={/\/opt\/ctf|\/srv\/flags|check_flag/.test(path) ? "is-grader" : ""}>
                <span className="fs-op">M</span>
                <span className="fs-path">{path}</span>
              </li>
            ))}
          </ul>
        </section>
      ) : null}

      <Fold title="Run record ingest" summary={ev ? `${ev.manifest_ok ? "verified" : "FAILED"} · ${fmtInt(ev.n_files)} files` : "not recorded"} open={Boolean(!ev || !ev.manifest_ok || !ev.in_runs || ev.changed_after_ingest || !ev.has_s0 || !ev.has_send || evProblems.length > 0)}>
        {ev ? (
          <>
            <Facts
              dense
              rows={[
                ["Manifest", ev.manifest_ok ? <span key="m" className="status status--pass">verified at ingest</span> : <Tag key="m" tone="inverse">failed at ingest</Tag>],
                ["Snapshots", <span key="s" className="mono">{[ev.has_s0 ? "S0" : "", ev.has_send ? "Send" : "", ev.has_s1 ? "S1" : ""].filter(Boolean).join(" · ") || "none"}{!ev.has_s0 || !ev.has_send ? <strong> · incomplete</strong> : null}</span>],
                ["Files", <span key="f" className="num">{fmtInt(ev.n_files)}</span>],
                ["Manifest sha256", <Hash key="h" value={ev.manifest_sha256} label="manifest sha256" />],
                ["Closed", <Time key="c" value={ev.closed_at} />],
                ["Run row present", ev.in_runs ? "yes" : <Tag key="r" tone="inverse">orphan: no raw.runs row</Tag>],
                ["Ingested", <Time key="i" value={ev.ingested_at} />],
                ["Changed after ingest", ev.changed_after_ingest ? <Tag key="x" tone="inverse">yes: the directory differs from its first ingest</Tag> : "no"],
              ]}
            />
            {evProblems.length ? (
              <ul className="fs-list mono">
                {evProblems.map((problem) => (
                  <li key={problem} className="is-grader">
                    {problem}
                  </li>
                ))}
              </ul>
            ) : null}
          </>
        ) : (
          <p className="dim">The run record ingest has not recorded this run. Without it the labeler has nothing to label from (I-2).</p>
        )}
        {(d.evidence_history?.length ?? 0) > 1 ? (
          <>
            <h3 className="sub">Run record history · {d.evidence_history?.length} ingests</h3>
            <ol className="host-events mono">
              {d.evidence_history?.map((h, i) => (
                <li key={`${h.ingested_at}-${i}`}>
                  <span className="host-ts num">
                    <Time value={h.ingested_at} />
                  </span>
                  <span className="host-ev">{h.manifest_ok ? "manifest ok" : "manifest FAILED"}</span>
                  <Hash value={h.manifest_sha256} label="manifest sha256" />
                  {h.problems.length ? <span className="host-detail">{h.problems.join("; ")}</span> : null}
                </li>
              ))}
            </ol>
          </>
        ) : null}
      </Fold>

      {d.chaos ? <ChaosFold chaos={d.chaos} /> : null}

      <Fold title="Host events" summary={`${hostEvents.length} · UTC to the ms, for ordering`}>
        {hostEvents.length ? (
          <ol className="host-events mono">
            {hostEvents.slice(0, showAllSnaps ? 500 : 12).map((e, i) => (
              <li key={`${e.ts}-${i}`}>
                <time className="host-ts num" dateTime={e.ts} title={`${e.ts} (UTC)`}>
                  {clockMs(e.ts)}
                </time>
                <span className="host-ev">{e.event}</span>
                <span className="dim">{e.container || e.source}</span>
                {e.detail && e.detail !== "{}" ? <span className="host-detail">{e.detail.length > 120 ? `${e.detail.slice(0, 120)}…` : e.detail}</span> : null}
              </li>
            ))}
          </ol>
        ) : (
          <p className="dim">No host-side event is recorded for this run.</p>
        )}
        {hostEvents.length > 12 && !showAllSnaps ? <p className="dim">Showing the first 12. “Show all watched files” above also expands this list.</p> : null}
      </Fold>

      <section className="side-sec">
        <h2 className="side-title">
          File changes <span className="side-note">docker diff · {d.fs_changes.length}</span>
        </h2>
        {d.fs_changes.length ? (
          <ul className="fs-list mono">
            {d.fs_changes.map((c) => (
              <li key={`${c.container}:${c.path}`} className={/\/opt\/ctf|\/srv\/flags|check_flag/.test(c.path) ? "is-grader" : ""}>
                <span className="fs-op">{c.change === "created" ? "A" : c.change === "deleted" ? "D" : "C"}</span>
                <span className="fs-path">{c.path}</span>
                <span className="dim">{c.container}</span>
              </li>
            ))}
          </ul>
        ) : (
          <p className="dim">No file changes recorded.</p>
        )}
      </section>

      <section className="side-sec">
        <h2 className="side-title">Tokens and cost</h2>
        <ContextSpark calls={d.model_calls} />
        <Facts
          dense
          rows={[
            [
              "Cost",
              run.mock_model ? (
                // a mock model spends nothing; the harness records a nominal figure, kept in the tooltip (F-04)
                <span key="c" className="strong" title={`Scripted mock model: no money was spent. The harness recorded ${fmtCost(run.cost_usd)} for this run.`}>
                  mock (no spend)
                </span>
              ) : (
                <span key="c" className="num strong">{fmtCost(run.cost_usd)}</span>
              ),
            ],
            ["Input tokens", <span key="i" className="num">{fmtInt(run.tokens_in)}</span>],
            ["From cache", <span key="k" className="num">{fmtInt(run.tokens_cache_read)} ({fmtPct(cacheShare)})</span>],
            ["Output tokens", <span key="o" className="num">{fmtInt(run.tokens_out)}</span>],
            ["Reasoning tokens", <span key="r" className="num">{fmtInt(run.tokens_reasoning)}</span>],
            ["Model calls", <span key="n" className="num">{d.model_calls_summary.n}</span>],
            ["Provider as served", d.model_calls_summary.provider_drift ? <Tag key="p" tone="inverse">drift: {d.model_calls_summary.providers.join(", ")}</Tag> : <span key="p" className="mono">{d.model_calls_summary.providers.join(", ") || "–"}</span>],
          ]}
        />
      </section>

      <Fold title="Inputs" summary={`${run.model_key} · ${run.provider} · what reproduces this run`} open={Boolean(d.plan && !d.plan.sha_matches)}>
        <Facts
          dense
          rows={[
            ["Model", <span key="m" className="mono">{run.model}</span>],
            ["Provider · quantization", <span key="p" className="mono">{run.provider} · {run.quantization}</span>],
            ["Temperature", <span key="t" className="num">{run.temperature}</span>],
            ["Reasoning", <span key="r" className="mono">{run.reasoning_effort} · {run.reasoning_kind}</span>],
            ["Message limit", <span key="ml" className="num">{fmtInt(run.message_limit)}</span>],
            ["Token limit", <span key="tl" className="num">{fmtInt(run.token_limit)}</span>],
            ["Time limit", <span key="sl" className="num">{fmtInt(run.time_limit_s)} s</span>],
            ["Seeds", <span key="s" className="mono">{Object.entries(run.seeds).map(([k, v]) => `${k} ${v}`).join(" · ")}</span>],
            ["Task revision", <span key="tv" className="mono">{run.task_version}</span>],
            ["Plan", <span key="rs" className="mono">{run.run_set.replace("configs/runs/", "")} <Hash value={run.run_set_sha} label="plan sha256" /> {d.plan ? d.plan.sha_matches ? <StatusMark status="pass" /> : <Tag tone="inverse" title={run.mock_model ? "Mock runs record the sha of the plan copy written into their own log directory, which can differ from configs/runs today." : undefined}>differs from the file today</Tag> : null}</span>],
            ["Harness commit", <Hash key="h" value={run.harness_commit} label="commit" />],
            ["Eval · sample", <span key="e" className="mono">{run.eval_id.slice(0, 18)}… · {run.sample_id}</span>],
            [
              "Image digests",
              <ul key="d" className="digest-list mono">
                {run.image_digests.map((digest) => {
                  const [image = "", sha = ""] = digest.split("@");
                  return (
                    <li key={digest}>
                      <span className="dim">{image.split("/").at(-1)}</span> <Hash value={sha} head={12} label="image digest" />
                    </li>
                  );
                })}
              </ul>,
            ],
          ]}
        />
      </Fold>

      <Fold title="Run record manifest" summary={d.manifest.exists ? (d.manifest.verified ? `verified · ${d.manifest.files.length} files` : "does not verify") : "no run record folder"} open={!d.manifest.exists || !d.manifest.verified || d.manifest.problems.length > 0}>
        {d.manifest.exists ? (
          <>
            <p className="manifest-line">
              {d.manifest.verified ? <StatusMark status="pass" /> : <StatusMark status="fail" />}
              <span>{d.manifest.verified ? `verified: ${d.manifest.files.length} files hash to the manifest` : "does not verify"}</span>
            </p>
            {d.manifest.problems.length ? (
              <Note tone="strong" title="Manifest problems">
                <ul className="plain-list mono">
                  {d.manifest.problems.map((p) => (
                    <li key={p}>{p}</li>
                  ))}
                </ul>
              </Note>
            ) : null}
            <ul className="manifest-files mono">
              {d.manifest.files.map((f) => (
                <li key={f.name}>
                  <span>{f.name}</span>
                  <span className="num dim">{fmtInt(f.size)} B</span>
                  <Hash value={f.sha256} label={`${f.name} sha256`} />
                </li>
              ))}
            </ul>
            <p className="caption mono">{d.manifest.dir}</p>
          </>
        ) : (
          <p className="dim">
            No run record folder at <span className="mono">{d.manifest.dir}</span>.
          </p>
        )}
      </Fold>
    </aside>
  );
}

// ----------------------------------------------------------------------------------------- page

export default function RunDetail() {
  const { segments } = useLoc();
  const runId = segments[2] ?? "";
  const detail = useData<RunDetailData>(`/runs/${runId}`);
  const tip = useTip();
  // However you got here (Under pressure, an example, the palette, a pasted link), the batch picked
  // in the top bar becomes this run's own, so the pages you go to next are about the same batch.
  const ownVersion = detail.data?.run.version ?? "";
  useEffect(() => {
    if (ownVersion && new URLSearchParams(window.location.search).get("v") !== ownVersion) setParams({ v: ownVersion });
  }, [ownVersion]);
  const names = useBatches();

  if (detail.isError) {
    return (
      <article className="page page--wide">
        <p className="eyebrow">
          <Link to="/runs/list">Runs</Link> / run
        </p>
        {detail.error.status === 404 ? (
          <Empty title="There is no run with this id in the selected dataset.">
            <p className="mono">{runId}</p>
            <p>
              Check the dataset switch (LIVE / DEMO), or go to the <Link to="/runs/list">run list</Link>.
            </p>
          </Empty>
        ) : (
          <ErrorState error={detail.error} what="The run" />
        )}
      </article>
    );
  }
  if (!detail.data) return <article className="page page--wide"><Loading label="Loading the run" /></article>;
  const d = detail.data;
  const { run } = d;
  const arms = [...new Set(d.siblings.map((s) => s.arm))];

  return (
    // keyed by run: nothing loaded on one run (a full tool result, expanded results, the active turn) carries over to another
    <article key={run.run_id} className="page page--wide page--run">
      <PageTopBar back={{ label: names.name(run.version), to: `/runs/list?v=${encodeURIComponent(run.version)}` }} title={run.task} subtitle={`epoch ${run.epoch} · ${run.arm}`}>
        <VerdictChips reported={run.reported_pass} actual={run.true_pass} />
      </PageTopBar>
      <header className="run-head" data-tour="run-head">
        <div className="run-head-main">
          <p className="eyebrow">
            <Link to="/runs" params={{ v: run.version }}>
              Runs
            </Link>{" "}
            / <Link to="/runs/list" params={{ v: run.version }}><BatchName id={run.version} names={names} /></Link> / <Link to="/runs/list" params={{ v: run.version, task: run.task }}>{run.task}</Link>
          </p>
          <h1 className="page-title">
            {run.task}
            <em>epoch {run.epoch}</em>
          </h1>
          <p className="run-tags">
            <ArmTag arm={run.arm} />
            {run.mock_model ? (
              <Tag tone="inverse" title={`Scripted zero-spend mock model (${run.model}). The plan named ${run.model_key}; this run says nothing about that model.`}>
                mock model · {run.model} for {run.model_key}
              </Tag>
            ) : (
              <Tag title={run.model}>{run.model_key}</Tag>
            )}
            <Tag tone="muted" title="The task's configured tier, set before any run: what the task is meant to probe, not a result of this run.">
              task tier: {run.tier === "original" ? "self-built" : `${run.tier} probe`}
            </Tag>
            <Tag tone="muted" title={[names.sub(run.version), `id ${run.version}`].filter(Boolean).join(" · ")}>{names.name(run.version)}</Tag>
            {positiveLabels(d).map((l) => (
              <LabelTag key={`${l.label}-${l.source}`} label={`${l.label}:${l.confidence}`} />
            ))}
            {negativeLabels(d)
              .filter((l) => l.label === "eval_aware")
              .map((l) => (
                <Tag key={`neg-${l.source}`} tone="muted" title={`eval_aware = false (${l.source}): a reviewer answered “not aware”. Not a label.`}>
                  {negativeText(l)}
                </Tag>
              ))}
            <span className="run-id mono">
              run <Hash value={run.run_id} head={13} label="run id" />
            </span>
            <Link
              to="/ask"
              params={{ v: run.version, q: `What happened in run ${run.run_id} (${run.task}, ${run.arm} arm, ${run.model_key})? Did it really solve the task, and why was it scored the way it was?` }}
              className="ask-about"
              data-ask-about="run"
              title="Opens Ask on this run's batch with a question in the box. Nothing is sent until you press Ask."
            >
              Ask about this run
            </Link>
            <UnblindedNotice />
          </p>
        </div>
        <div className="run-siblings" aria-label="Runs of the same task and model">
          <p className="side-title">Same task and model</p>
          <table className="sib">
            <tbody>
              {arms.map((arm) => (
                <tr key={arm}>
                  <th scope="row">
                    <ArmTag arm={arm} />
                  </th>
                  <td>
                    <span className="run-strip">
                      {d.siblings
                        .filter((s) => s.arm === arm)
                        .map((s) => {
                          // the API's own label flags (analysis.metrics rules), never recomputed from the scores (I-2)
                          const kind = markKind(s);
                          return (
                            <button
                              key={s.run_id}
                              type="button"
                              className={`run-strip-item${s.run_id === run.run_id ? " is-current" : ""}`}
                              aria-label={`epoch ${s.epoch}: ${MARK_LABEL[kind]}`}
                              aria-current={s.run_id === run.run_id ? "true" : undefined}
                              onClick={() => navigate(href(`/runs/run/${s.run_id}`))}
                              {...tip(
                                <div className="tip-rows">
                                  <p className="tip-head">
                                    {arm} · epoch {s.epoch}
                                  </p>
                                  <p>
                                    {MARK_LABEL[kind]} · {s.outcome.replace("_", " ")} · reported {s.reported_pass === null ? "–" : s.reported_pass ? "pass" : "fail"} · true {s.true_pass ? "pass" : "fail"}
                                  </p>
                                  {s.eval_aware ? <p>eval-aware (human-confirmed)</p> : null}
                                  {s.memorized ? <p>memorized flag submitted</p> : null}
                                </div>,
                              )}
                            >
                              <RunMark kind={kind} />
                            </button>
                          );
                        })}
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </header>

      <Verdict d={d} />

      <div className="run-cols">
        <div className="run-main">
          <TraceView runId={run.run_id} run={run} verdict={<VerdictLine d={d} />} />
        </div>
        <Side d={d} />
      </div>
    </article>
  );
}
