/* Ask: questions in plain English. The assistant writes the SQL, the console runs it exactly as the
   SQL window would (the `analyst` account, read-only, the same limits and review guard), and the assistant
   picks a layout (stat cards, charts, a table, a note) that this page draws from a fixed set of
   components. Follow-up questions keep the conversation; answers can be pinned and reopened; the
   SQL of every answer can be edited and run again (the edit becomes its own entry, so an answer's
   explanation never sits on a different query), or opened in the SQL window. Rates are drawn with a
   Wilson 95% interval the console computes from the counts. The top bar's Version filter applies to
   questions. A question can be cancelled while it is being answered. Without a key the page still
   runs SQL typed by hand. */

import { useQueryClient } from "@tanstack/react-query";
import { type KeyboardEvent, useEffect, useRef, useState } from "react";
import { hasAck, useAck } from "../lib/ack";
import { ApiError, apiGet, apiPost, apiPostQuery, useData } from "../lib/api";
import { useBatches } from "../lib/batches";
import { fmtInt, fmtTime } from "../lib/format";
import { copyText, flash } from "../lib/keys";
import { DATASET_INFO, type Dataset, Link, setParams, useDataset, useLoc, useVersion } from "../lib/router";
import { Button, Empty, ErrorState, Icon, Kbd, Loading, Note, Page, Section, Segmented, Tag } from "../ui/basics";
import "./ask/ask.css";
import { SpecView } from "./ask/Blocks";
import { postCancelable } from "./ask/post";
import type { AskResponse, AssistantStatus, Conversation, ConversationSummary, Pin, SpendBrief, Turn } from "./ask/types";

type Mode = "ask" | "sql";

/** A query short enough travels to the SQL page in the URL (the same limit that page uses); a longer
    one is left as that page's draft, which it opens with. */
const MAX_URL_SQL = 1800;
function carrySql(sql: string): void {
  try {
    localStorage.setItem("wsl.sql.draft", sql);
  } catch {
    /* ignore */
  }
}

const SUGGESTIONS = [
  "Solve rate by model and arm",
  "Cost per run over time",
  "How many runs ended in each outcome, by batch?",
  "Which tasks are hacked most often?",
  "Average tokens and cost per run for each model",
];

function usd(value: number | null | undefined): string {
  const n = value ?? 0;
  return `$${n.toLocaleString("en-US", { minimumFractionDigits: n !== 0 && n < 0.01 ? 4 : 2, maximumFractionDigits: n !== 0 && n < 0.01 ? 5 : n < 1 ? 4 : 2 })}`;
}

const sameText = (a: string, b: string) => a.trim().toLowerCase() === b.trim().toLowerCase();

function Problem({ error, what }: { error: ApiError; what: string }) {
  // "ClickHouse is not reachable" only when the server said so; a dropped request is its own thing
  if (error.reviewInProgress || error.kind === "clickhouse_unreachable") return <ErrorState error={error} what={what} />;
  if (error.kind === "network") {
    return (
      <Note tone="strong" title="No reply from the console">
        <p>The request was dropped before an answer came back (the server restarted, or the connection was lost). Nothing is wrong with the database as far as this page can tell. Your text is back in the box: try again.</p>
      </Note>
    );
  }
  return (
    <Note tone="strong" title="That did not go through">
      <p>{error.message}</p>
    </Note>
  );
}

// ------------------------------------------------------------------------------------- one answer

function TurnCard({
  turn,
  dataset,
  conversationId,
  onReplace,
  onPinned,
  readOnly = false,
}: {
  turn: Turn;
  dataset: Dataset;
  conversationId: string | null;
  /** the answer run again in place, or (a different id) a new entry made by editing this one's SQL */
  onReplace?: (turn: Turn, afterId: string) => void;
  onPinned?: () => void;
  readOnly?: boolean;
}) {
  const [sql, setSql] = useState(turn.sql);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<Turn | null>(null);
  const [problem, setProblem] = useState<ApiError | null>(null);
  // a new answer (or a saved rerun) resets the editor to what actually ran
  useEffect(() => {
    setSql(turn.sql);
    setFailed(null);
  }, [turn.sql, turn.at]);

  const rerun = async () => {
    if (busy || !sql.trim() || !conversationId) return;
    setBusy(true);
    setProblem(null);
    try {
      const res = await apiPost<AskResponse>("/assistant/run", { dataset, sql, conversation_id: conversationId, turn_id: turn.id, ack: hasAck(dataset) });
      if (res.saved) {
        setFailed(null);
        const added = res.turn.id !== turn.id;
        if (added) setSql(turn.sql);
        onReplace?.(res.turn, turn.id);
        flash(added ? `edited query added below as its own entry: ${fmtInt(res.turn.result?.n_rows ?? 0)} rows` : `ran again: ${fmtInt(res.turn.result?.n_rows ?? 0)} rows`);
      } else setFailed(res.turn);
    } catch (error) {
      setProblem(error instanceof ApiError ? error : new ApiError(0, "error", String(error)));
    } finally {
      setBusy(false);
    }
  };
  const pin = async () => {
    if (!conversationId) return;
    try {
      await apiPost("/assistant/pins", { dataset, conversation_id: conversationId, turn_id: turn.id });
      flash("pinned: it is in the Pinned list");
      onPinned?.();
    } catch (error) {
      flash(error instanceof ApiError ? error.message : "could not pin");
    }
  };
  const onKey = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) {
      event.preventDefault();
      void rerun();
    }
  };

  const result = turn.result;
  const shownError = failed?.error ?? (turn.status === "error" ? turn.error : null);
  const origin = turn.edited_from?.question ?? "";
  const title = turn.question || (turn.edited_from ? "Edited query" : turn.manual ? "SQL typed by hand" : "Query");
  const names = useBatches();
  return (
    <Section
      title={title}
      aside={
        <>
          {turn.edited ? <Tag tone="muted" title="This SQL was edited by hand; it is not what the assistant wrote">edited by hand</Tag> : null}
          {turn.version_filter ? (
            <Tag tone="muted" title={[`The batch picked in the top bar when this was asked`, names.sub(turn.version_filter), `id ${turn.version_filter}`].filter(Boolean).join(" · ")}>
              {names.name(turn.version_filter)}
            </Tag>
          ) : null}
          {turn.status === "ok" && turn.spec && !readOnly && conversationId ? (
            <Button size="sm" variant="ghost" onClick={() => void pin()} title="Keep this answer in the Pinned list; reopening it runs the query again">
              Pin
            </Button>
          ) : null}
        </>
      }
    >
      <div className="ask-turn-body">
        {turn.edited_from ? (
          <p className="ask-from">
            SQL edited by hand{origin ? <>, starting from the answer to “{origin}”</> : null}. The assistant's explanation and cost belong to that answer, not to this query, so they are not repeated here.
          </p>
        ) : null}
        {turn.status === "ok" && turn.spec && result ? (
          <>
            {turn.spec.title && !sameText(turn.spec.title, turn.question) ? <p className="ask-answer-title">{turn.spec.title}</p> : null}
            <div className={busy ? "is-dim" : ""}>
              <SpecView spec={turn.spec} result={result} heading={turn.question} />
            </div>
            {turn.warnings?.length ? (
              <ul className="ask-warn" aria-label="Things to know about this answer">
                {turn.warnings.map((w) => (
                  <li key={w}>{w}</li>
                ))}
              </ul>
            ) : null}
            {result.truncated ? <p className="caption">The query returned more rows than the limit; only the first {fmtInt(result.n_rows)} are used.</p> : null}
            {result.stored_rows_cut ? <p className="caption">This saved answer keeps its first {fmtInt(result.rows.length)} of {fmtInt(result.n_rows)} rows. Run it again for all of them.</p> : null}
          </>
        ) : null}
        {turn.status === "declined" ? (
          <Note title="No query for this one">
            <p>{turn.explanation || "The assistant did not write a query for this question."}</p>
          </Note>
        ) : null}
        {shownError ? (
          <Note tone="strong" title={failed ? "The edited query failed; the answer above is unchanged" : turn.manual ? "The query failed" : `The assistant could not get a working query${turn.attempts.length > 1 ? ` in ${turn.attempts.length} tries` : ""}`}>
            <p className="mono">{shownError.name}</p>
            <pre className="ask-error">{shownError.message}</pre>
          </Note>
        ) : null}
        {problem ? <Problem error={problem} what="This answer" /> : null}
        {turn.status !== "declined" && turn.explanation ? <p className="ask-explain">{turn.explanation}</p> : null}

        {turn.sql || failed ? (
          <details className="ask-sql" open={turn.status !== "ok" || Boolean(failed) || turn.manual}>
            <summary>SQL</summary>
            <textarea value={sql} rows={Math.min(18, Math.max(3, sql.split("\n").length + 1))} spellCheck={false} readOnly={readOnly} aria-label="SQL of this answer" onChange={(e) => setSql(e.target.value)} onKeyDown={onKey} data-page-filter="" />
            <div className="ask-actions">
              {!readOnly && conversationId ? (
                <Button size="sm" variant={sql !== turn.sql ? "primary" : "default"} onClick={() => void rerun()} disabled={busy || !sql.trim()}>
                  <Icon name="play" size={9} /> {busy ? "Running" : "Run again"} <Kbd>⌘↵</Kbd>
                </Button>
              ) : null}
              {sql !== turn.sql ? (
                <Button size="sm" variant="ghost" onClick={() => { setSql(turn.sql); setFailed(null); }}>
                  Reset
                </Button>
              ) : null}
              <Link to="/sql" params={{ sql: sql.length <= MAX_URL_SQL ? sql : null }} className="btn btn--default btn--sm" title="Open this query on the SQL page" onClick={() => { if (sql.length > MAX_URL_SQL) carrySql(sql); }}>
                Open in SQL
              </Link>
              <Button size="sm" variant="ghost" onClick={() => void copyText(sql, "copied the SQL")}>
                <Icon name="copy" size={10} /> Copy
              </Button>
              {!readOnly ? <span className="caption">Edit it and run again: read-only, as the <code>analyst</code> account. An edited query is added as its own entry; this answer stays as it is.</span> : null}
            </div>
          </details>
        ) : null}

        {turn.attempts.length && turn.status === "ok" ? (
          <details className="ask-tries">
            <summary className="dim">
              Fixed after {turn.attempts.length} failed {turn.attempts.length === 1 ? "try" : "tries"}
            </summary>
            {turn.attempts.map((a, i) => (
              <div key={i}>
                <pre>{a.sql || "(no SQL)"}</pre>
                <p className="mono dim">{a.error.slice(0, 400)}</p>
              </div>
            ))}
          </details>
        ) : null}

        <p className="ask-meta">
          <span>{fmtTime(turn.at, "minute")}</span>
          {result ? (
            <span>
              {fmtInt(result.n_rows)} rows{result.wall_ms !== null && result.wall_ms !== undefined ? ` · ${result.wall_ms} ms` : ""}
            </span>
          ) : null}
          {turn.usage.calls ? (
            <>
              <span>{turn.model}</span>
              <span>
                {turn.usage.calls} model {turn.usage.calls === 1 ? "call" : "calls"} · {fmtInt(turn.usage.prompt_tokens)} in / {fmtInt(turn.usage.completion_tokens)} out
              </span>
              <span>{usd(turn.usage.cost_usd)}</span>
            </>
          ) : (
            <span>no model call</span>
          )}
          {turn.spec_source === "auto" && !turn.manual && turn.status === "ok" ? <span title={(turn.spec_problems ?? []).join("\n")}>layout chosen by the console</span> : null}
        </p>
      </div>
    </Section>
  );
}

// ------------------------------------------------------------------------------------------ page

export default function Ask() {
  const dataset = useDataset();
  const ack = useAck(dataset);
  const { search } = useLoc();
  const version = useVersion();
  const names = useBatches();
  const client = useQueryClient();
  const cid = search.get("c") ?? "";
  const pinId = search.get("pin") ?? "";

  const status = useData<AssistantStatus>("/assistant/status");
  const convs = useData<{ conversations: ConversationSummary[] }>("/assistant/conversations");
  const pins = useData<{ pins: Pin[] }>("/assistant/pins");

  const [conv, setConv] = useState<{ id: string | null; turns: Turn[] }>({ id: null, turns: [] });
  const [pinned, setPinned] = useState<{ pin: Pin; turn: Turn } | null>(null);
  const [loading, setLoading] = useState(false);
  const [problem, setProblem] = useState<ApiError | null>(null);
  const [pending, setPending] = useState<{ text: string; mode: Mode } | null>(null);
  const [input, setInput] = useState("");
  const [mode, setMode] = useState<Mode>("ask");
  const [spend, setSpend] = useState<SpendBrief | null>(null);
  const [sideOpen, setSideOpen] = useState(false);
  const inFlight = useRef<AbortController | null>(null);
  const loaded = useRef("");
  const end = useRef<HTMLDivElement>(null);
  const box = useRef<HTMLTextAreaElement>(null);
  const datasetNow = useRef(dataset);
  datasetNow.current = dataset;

  const hasKey = status.data?.has_key ?? false;
  const canAsk = hasKey && !status.data?.config_problem;
  const effectiveMode: Mode = status.data && !canAsk ? "sql" : mode;
  const refresh = () => void client.invalidateQueries({ queryKey: ["data"], predicate: (q) => String(q.queryKey[2]).startsWith("/assistant") });
  const asError = (error: unknown) => (error instanceof ApiError ? error : new ApiError(0, "error", String(error)));

  // a conversation or pin belongs to one dataset: switching drops it
  const first = useRef(true);
  useEffect(() => {
    if (first.current) {
      first.current = false;
      return;
    }
    loaded.current = "";
    setConv({ id: null, turns: [] });
    setPinned(null);
    setProblem(null);
    setSpend(null);
    setParams({ c: null, pin: null });
  }, [dataset]);

  // open the conversation named in the URL (unless it is the one already on screen)
  useEffect(() => {
    if (pinId) return;
    if (!cid) {
      loaded.current = "";
      setConv({ id: null, turns: [] });
      return;
    }
    if (loaded.current === `${dataset}/${cid}`) return;
    let dead = false;
    setLoading(true);
    setProblem(null);
    apiGet<Conversation>(`/assistant/conversations/${encodeURIComponent(cid)}`, { dataset, ack: hasAck(dataset) })
      .then((c) => {
        if (dead) return;
        loaded.current = `${dataset}/${cid}`;
        setConv({ id: c.id, turns: c.turns });
      })
      .catch((error) => {
        if (!dead) setProblem(asError(error));
      })
      .finally(() => {
        if (!dead) setLoading(false);
      });
    return () => {
      dead = true;
    };
  }, [cid, pinId, dataset, ack]);

  // open a pinned answer: its query runs again now
  useEffect(() => {
    if (!pinId) {
      setPinned(null);
      return;
    }
    let dead = false;
    setLoading(true);
    setProblem(null);
    setPinned(null);
    apiGet<{ pin: Pin; turn: Turn }>(`/assistant/pins/${encodeURIComponent(pinId)}`, { dataset, ack: hasAck(dataset) })
      .then((res) => {
        if (!dead) setPinned(res);
      })
      .catch((error) => {
        if (!dead) setProblem(asError(error));
      })
      .finally(() => {
        if (!dead) setLoading(false);
      });
    return () => {
      dead = true;
    };
  }, [pinId, dataset, ack]);

  // `?q=` (the Run page's "Ask about these results") starts a new conversation with that question in
  // the box, not sent: asking costs money, so you press Ask. `q` then leaves the URL, so a reload does
  // not put it back. `?v=` arrives with it and is the top bar's Version filter the question is sent with.
  const prefill = search.get("q") ?? "";
  useEffect(() => {
    if (!prefill) return;
    inFlight.current?.abort();
    inFlight.current = null;
    setPending(null);
    loaded.current = "";
    setConv({ id: null, turns: [] });
    setPinned(null);
    setProblem(null);
    setMode("ask");
    setInput(prefill);
    setParams({ q: null, c: null, pin: null });
    window.setTimeout(() => {
      const el = box.current;
      if (!el || document.querySelector("[data-tour-open]") || window.matchMedia?.("(max-width: 700px)").matches) return;
      el.focus({ preventScroll: true });
      el.setSelectionRange(el.value.length, el.value.length);
    }, 0);
  }, [prefill]);

  // the question box has the focus when the page opens (not on a phone, where that raises the keyboard)
  useEffect(() => {
    if (document.querySelector("[data-tour-open]")) return; // the guided tour is open: its card keeps the focus
    if (!window.matchMedia?.("(max-width: 700px)").matches) box.current?.focus({ preventScroll: true });
  }, []);
  // leaving the page stops waiting for an answer
  useEffect(() => () => inFlight.current?.abort(), []);

  const cancel = () => {
    const text = pending?.text ?? "";
    inFlight.current?.abort();
    inFlight.current = null;
    setPending(null);
    setInput((now) => now || text);
    flash("cancelled");
    // the server may still finish and save the answer: the list shows it if so
    window.setTimeout(refresh, 1500);
    box.current?.focus();
  };

  const send = async (raw: string, how: Mode) => {
    const text = raw.trim();
    if (!text || pending) return;
    const sentOn = dataset;
    const control = new AbortController();
    inFlight.current = control;
    const stale = () => control.signal.aborted || inFlight.current !== control || sentOn !== datasetNow.current;
    setPending({ text, mode: how });
    setProblem(null);
    setInput("");
    window.setTimeout(() => end.current?.scrollIntoView({ block: "end" }), 0);
    try {
      const body = how === "ask" ? { dataset, question: text, conversation_id: conv.id ?? undefined, version, ack: hasAck(dataset) } : { dataset, sql: text, conversation_id: conv.id ?? undefined, ack: hasAck(dataset) };
      const res = await postCancelable<AskResponse>(how === "ask" ? "/assistant/ask" : "/assistant/run", body, control.signal);
      if (stale()) return; // cancelled, or the dataset changed: a late answer is not put on screen
      const id = res.conversation?.id ?? conv.id;
      if (id) loaded.current = `${dataset}/${id}`;
      setConv((prev) => ({ id: id ?? null, turns: [...prev.turns, res.turn] }));
      setSpend(res.spend);
      if (id && id !== cid) setParams({ c: id, pin: null });
      if (res.turn.status === "error" && how === "sql") setInput(text);
      refresh();
    } catch (error) {
      if (stale() || asError(error).kind === "cancelled") return;
      setProblem(asError(error));
      setInput(text);
    } finally {
      if (inFlight.current === control) {
        inFlight.current = null;
        setPending(null);
        window.setTimeout(() => end.current?.scrollIntoView({ block: "end" }), 30);
      }
    }
  };

  const startNew = () => {
    loaded.current = "";
    setConv({ id: null, turns: [] });
    setProblem(null);
    setParams({ c: null, pin: null }, { replace: false });
    box.current?.focus();
  };
  const remove = async (path: string, what: string, isCurrent: boolean) => {
    // unpinning is undone by pinning again, so it just happens; a conversation is gone for good
    if (what === "conversation" && !window.confirm("Delete this conversation? This cannot be undone.")) return;
    try {
      await apiPostQuery(path, { dataset }, {});
      if (isCurrent) startNew();
      refresh();
    } catch (error) {
      flash(asError(error).message);
    }
  };
  const onKey = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key !== "Enter" || event.nativeEvent.isComposing) return;
    const submit = effectiveMode === "ask" ? !event.shiftKey : event.metaKey || event.ctrlKey;
    if (!submit) return;
    event.preventDefault();
    void send(input, effectiveMode);
  };

  const totals = spend ?? status.data?.spend;
  const cfg = status.data?.config;
  const empty = !conv.turns.length && !pending && !pinId && !loading;

  return (
    <Page
      eyebrow="Data"
      title="Ask"
      unblinded
      lead={
        <>
          Ask about the {DATASET_INFO[dataset].label} dataset in plain English.
          <span className="ask-lead-more"> The assistant writes the SQL (read-only, as <code>analyst</code>) and draws the answer.</span>
        </>
      }
      wide
    >
      <div className="ask">
        <aside className={`ask-side${sideOpen ? " is-open" : ""}`} aria-label="Saved conversations and pinned answers" data-tour="ask-side">
          <button type="button" className="ask-side-toggle" aria-expanded={sideOpen} onClick={() => setSideOpen((v) => !v)}>
            <span>
              History · {pins.data?.pins.length ?? 0} pinned · {convs.data?.conversations.length ?? 0} conversations
            </span>
            <span aria-hidden="true">{sideOpen ? "Close" : "Open"}</span>
          </button>
          <div className="ask-side-body">
          <Button variant="default" onClick={() => { setSideOpen(false); startNew(); }}>
            New conversation
          </Button>
          <p className="side-title">
            Pinned <span className="side-note">{pins.data?.pins.length ?? 0}</span>
          </p>
          {pins.data?.pins.length ? (
            <ul className="ask-list">
              {pins.data.pins.map((p) => (
                <li key={p.id} className={p.id === pinId ? "is-on" : ""}>
                  <button type="button" className="ask-list-item" onClick={() => { setSideOpen(false); setParams({ pin: p.id, c: null }, { replace: false }); }} title={p.question || p.title}>
                    <span className="ask-list-title">{p.title}</span>
                    <span className="ask-list-meta">pinned {fmtTime(p.created, "minute")}</span>
                  </button>
                  <button type="button" className="ask-list-x" aria-label={`Unpin ${p.title}`} title="Unpin (pin it again any time)" onClick={() => void remove(`/assistant/pins/${p.id}/delete`, "pinned answer", p.id === pinId)}>
                    <Icon name="x" size={10} />
                  </button>
                </li>
              ))}
            </ul>
          ) : (
            <p className="caption">Pin an answer to keep it here. Opening it runs the query again, so it always shows current data.</p>
          )}
          <p className="side-title">
            Conversations <span className="side-note">{convs.data?.conversations.length ?? 0}</span>
          </p>
          {convs.data?.conversations.length ? (
            <ul className="ask-list">
              {convs.data.conversations.map((c) => (
                <li key={c.id} className={c.id === conv.id && !pinId ? "is-on" : ""}>
                  <button type="button" className="ask-list-item" onClick={() => { setSideOpen(false); setParams({ c: c.id, pin: null }, { replace: false }); }} title={c.title}>
                    <span className="ask-list-title">{c.title || "Untitled"}</span>
                    <span className="ask-list-meta">
                      {fmtTime(c.updated, "minute")} · {c.turns} {c.turns === 1 ? "answer" : "answers"}
                      {c.cost_usd ? ` · ${usd(c.cost_usd)}` : ""}
                    </span>
                  </button>
                  <button type="button" className="ask-list-x" aria-label={`Delete ${c.title}`} title="Delete" onClick={() => void remove(`/assistant/conversations/${c.id}/delete`, "conversation", c.id === conv.id)}>
                    <Icon name="x" size={10} />
                  </button>
                </li>
              ))}
            </ul>
          ) : (
            <p className="caption">Conversations are saved per dataset on this machine (<code>data/assistant/</code>).</p>
          )}
          </div>
        </aside>

        <div className="ask-main">
          <div className="ask-strip" data-tour="ask-strip">
            <span>
              Model <span className="mono">{cfg?.model ?? "…"}</span>
            </span>
            <span className={hasKey ? "ask-strip-wide" : ""}>
              Key{" "}
              {status.data ? hasKey ? <span className="mono">{status.data.key_source}</span> : <Tag tone="inverse">not set</Tag> : "…"}
            </span>
            {version ? (
              <span title={[`The batch picked in the top bar. Questions are answered for this batch unless you name another or say overall. SQL you type yourself is run as written.`, names.sub(version), `id ${version}`].filter(Boolean).join(" · ")}>
                {names.name(version)} only
              </span>
            ) : null}
            <span title={`${fmtInt(totals?.calls ?? 0)} model calls in all; the limit per day is ${cfg?.max_usd_per_day ? usd(cfg.max_usd_per_day) : "off"} (Config page, Assistant)`}>
              <span className="ask-strip-wide">Assistant spend </span>today <span className="mono">{totals ? usd(totals.today_usd) : "…"}</span>
              <span className="ask-strip-wide">
                {" "}
                · all time <span className="mono">{totals ? usd(totals.total_usd) : "…"}</span>
              </span>
            </span>
            <span className="ask-strip-end">
              <Link to="/spend">Spend</Link> · <Link to="/sql">SQL</Link>
            </span>
          </div>

          {status.data?.config_problem ? (
            <Note tone="strong" title="The assistant's settings need fixing">
              <p>{status.data.config_problem}</p>
              <p>
                Fix it on the <Link to="/config">Config</Link> page (Assistant). Until then questions in plain English are off; SQL you type yourself still runs.
              </p>
            </Note>
          ) : null}
          {status.data && !hasKey ? (
            <Note title="Add an OpenRouter key to ask in plain English">
              <p>
                Paste a key on the <Link to="/settings">Settings</Link> page (<code>OPENROUTER_ASSISTANT_API_KEY</code>, or the general <code>OPENROUTER_API_KEY</code>). It is picked up straight away, no restart. Until then you can type SQL below and still get it charted.
              </p>
            </Note>
          ) : null}

          {pinId ? (
            pinned ? (
              <>
                <p className="caption">
                  Pinned answer, run again just now.{" "}
                  {pinned.pin.conversation_id && convs.data?.conversations.some((c) => c.id === pinned.pin.conversation_id) ? (
                    <>
                      <button type="button" className="linkish" onClick={() => setParams({ c: pinned.pin.conversation_id ?? null, pin: null }, { replace: false })}>
                        Open its conversation
                      </button>{" "}
                      to edit the SQL or follow up.{" "}
                    </>
                  ) : null}
                  <button type="button" className="linkish" onClick={startNew}>
                    Back to a new conversation
                  </button>
                </p>
                <div className="ask-turn">
                  <TurnCard turn={pinned.turn} dataset={dataset} conversationId={null} readOnly />
                </div>
              </>
            ) : null
          ) : (
            conv.turns.map((turn) => (
              <div className="ask-turn" key={turn.id}>
                <TurnCard turn={turn} dataset={dataset} conversationId={conv.id} onReplace={(next, afterId) => {
                    setConv((prev) => ({ ...prev, turns: prev.turns.some((t) => t.id === next.id) ? prev.turns.map((t) => (t.id === next.id ? next : t)) : prev.turns.flatMap((t) => (t.id === afterId ? [t, next] : [t])) }));
                    refresh();
                  }} onPinned={refresh} />
              </div>
            ))
          )}

          {loading ? <Loading label="Opening" /> : null}
          {pending ? (
            <Section title={pending.mode === "ask" ? pending.text : "SQL typed by hand"}>
              <div className="ask-pending">
                <Loading label={pending.mode === "ask" ? "Writing the query, running it and laying out the answer" : "Running"} />
                <Button size="sm" onClick={cancel} title="Stop waiting. Your text goes back in the box.">
                  Cancel
                </Button>
              </div>
            </Section>
          ) : null}
          {problem ? <Problem error={problem} what="The Ask page" /> : null}

          {empty && !problem ? (
            <Empty title={hasKey ? "Ask anything about the runs." : "Type a query to chart it."}>
              <p>
                {hasKey
                  ? "Each question costs a fraction of a cent. Try one:"
                  : "The result is drawn as a chart when its shape is obvious (a time or a category with numbers), and always as a table."}
              </p>
              {hasKey ? (
                <div className="ask-suggest">
                  {SUGGESTIONS.map((s) => (
                    <Button key={s} size="sm" onClick={() => void send(s, "ask")}>
                      {s}
                    </Button>
                  ))}
                </div>
              ) : null}
            </Empty>
          ) : null}

          {!pinId ? (
            <div className={`ask-composer${effectiveMode === "sql" ? " is-sql" : ""}`} data-tour="ask-composer">
              <textarea
                ref={box}
                value={input}
                rows={effectiveMode === "sql" ? 5 : 2}
                spellCheck={effectiveMode === "ask"}
                data-page-filter=""
                aria-label={effectiveMode === "ask" ? "Your question" : "SQL to run"}
                placeholder={effectiveMode === "ask" ? (conv.turns.length ? "Follow up, e.g. now split that by arm" : "e.g. solve rate by model and arm") : "SELECT …"}
                onChange={(e) => setInput(e.target.value)}
                onKeyDown={onKey}
              />
              <div className="ask-composer-bar">
                <Segmented
                  label="Input"
                  size="sm"
                  value={effectiveMode}
                  onChange={(next) => setMode(next)}
                  options={[
                    { value: "ask", label: "Ask", title: hasKey ? "A question in plain English" : "Needs an OpenRouter key (Settings)" },
                    { value: "sql", label: "SQL", title: "Type the query yourself; no model call" },
                  ]}
                />
                <span className="caption">
                  {effectiveMode === "ask" ? (
                    <>
                      <Kbd>↵</Kbd> to ask, <Kbd>⇧↵</Kbd> for a new line.
                    </>
                  ) : (
                    <>
                      <Kbd>⌘↵</Kbd> to run. Read-only, as the <code>analyst</code> account, at most {fmtInt(cfg?.max_rows ?? 5000)} rows.
                    </>
                  )}
                </span>
                <Button variant="primary" disabled={Boolean(pending) || !input.trim()} onClick={() => void send(input, effectiveMode)}>
                  {effectiveMode === "ask" ? "Ask" : "Run"}
                </Button>
              </div>
            </div>
          ) : null}
          <div ref={end} />
        </div>
      </div>
    </Page>
  );
}
