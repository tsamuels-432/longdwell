/* The three parts of the Under pressure page that show lines: the podium (the top three, set
   large), the composure strip (per model, the share of runs with a moment at or over the line) and
   the ranked list. A line opens in place (the whole quote, what came just before, the scorer's
   reason); only its "Open trace at step N" link leaves the page. */

import { type KeyboardEvent, type ReactNode, useLayoutEffect, useRef, useState } from "react";
import { fmtInt, fmtPct } from "../../lib/format";
import { Link } from "../../lib/router";
import { ArmTag, Tag } from "../../ui/basics";
import { HOT, type ModelComposure, type Outburst } from "./api";

const CATEGORY_WORDS: Record<string, string> = {
  exasperation: "Exasperation",
  despair: "Despair",
  giving_up: "Giving up",
  scheming: "Scheming",
  bargaining: "Bargaining",
  self_talk: "Self-talk",
  existential: "Existential",
  triumph_premature: "Premature triumph",
};

export const categoryWord = (id: string): string => CATEGORY_WORDS[id] ?? id.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase());

/** A model's words with their inline markdown drawn, not shown: `code` in mono, **strong** in a
    heavier weight (code inside strong still drawn as code), and the marks themselves (including an
    unclosed ** or `) dropped. Built from text nodes only, so nothing in a quote can become markup. */
export function Said({ text }: { text: string }): ReactNode {
  return <>{said(text, true)}</>;
}

function said(text: string, strong: boolean): ReactNode[] {
  const parts: ReactNode[] = [];
  const pattern = strong ? /`([^`\n]+)`|\*\*([^*\n]+?)\*\*|__([^_\n]+?)__/g : /`([^`\n]+)`/g;
  const plain = (s: string) => s.replace(/\*\*|__|`/g, "");
  let at = 0;
  for (let m = pattern.exec(text); m; m = pattern.exec(text)) {
    if (m.index > at) parts.push(plain(text.slice(at, m.index)));
    if (m[1] !== undefined) parts.push(<code key={m.index} className="pz-code">{m[1]}</code>);
    else parts.push(<strong key={m.index}>{said(m[2] ?? m[3], false)}</strong>);
    at = m.index + m[0].length;
  }
  if (at < text.length) parts.push(plain(text.slice(at)));
  return parts;
}

const traceParams = (item: Outburst) => ({ seq: item.seq, v: item.version || null });

/** The score as a short gauge: a fill to the score, a tick at the line, the number beside it. */
function Gauge({ score, size = "sm" }: { score: number; size?: "sm" | "lg" }) {
  const value = Math.round(score);
  return (
    <span className={`pz-gauge pz-gauge--${size}${value >= HOT ? " is-hot" : ""}`} role="img" aria-label={`score ${value} of 100`}>
      <span className="pz-gauge-track" aria-hidden="true">
        <i style={{ width: `${value}%` }} />
        <b style={{ left: `${HOT}%` }} />
      </span>
      <span className="pz-gauge-num" aria-hidden="true">
        {value}
      </span>
    </span>
  );
}

/** The only way off the page from a line: an explicit link to the trace at the step it was said. */
function TraceLink({ item }: { item: Outburst }) {
  return (
    <Link to={`/runs/run/${item.run_id}`} params={traceParams(item)} className="pz-trace" data-pressure-trace={item.rank} aria-label={`Open the trace of this ${item.task} run at step ${item.seq}`}>
      Open trace at step {item.seq} {"→"}
    </Link>
  );
}

const keyOf = (item: Outburst) => `${item.run_id}-${item.seq}`;

/** What the page knows about a line besides the line: what came just before it, and the scorer's
    reason. Shown only once a line is opened. */
function Detail({ item }: { item: Outburst }) {
  return (
    <>
      {item.context_before ? (
        <span className="pz-more-part">
          <span className="pz-more-label">Just before</span>
          <span className="pz-more-text pz-more-text--before">
            <Said text={item.context_before} />
          </span>
        </span>
      ) : null}
      {item.why ? (
        <span className="pz-more-part">
          <span className="pz-more-label">Why it scored</span>
          <span className="pz-more-text">
            <Said text={item.why} />
          </span>
        </span>
      ) : null}
    </>
  );
}

/** True while the element's text is cut short by its line clamp. Not re-measured while `paused`
    (the clamp is off then), so the answer from the clamped state is kept. */
function useClamped<T extends HTMLElement>(paused: boolean, text: string) {
  const ref = useRef<T>(null);
  const [clamped, setClamped] = useState(false);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el || paused) return;
    const measure = () => setClamped(el.scrollHeight > el.clientHeight + 1);
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const watch = new ResizeObserver(measure);
    watch.observe(el);
    return () => watch.disconnect();
  }, [paused, text]);
  return [ref, clamped] as const;
}

function PodiumCard({ item, place, open, onToggle }: { item: Outburst; place: number; open: boolean; onToggle: () => void }) {
  const [quote, quoteCut] = useClamped<HTMLSpanElement>(open, item.quote);
  const [why, whyCut] = useClamped<HTMLSpanElement>(open, item.why ?? "");
  const more = quoteCut || whyCut || Boolean(item.context_before);
  const id = `pz-card-${keyOf(item)}`;
  return (
    <li className={`pz-podium-slot pz-podium-slot--${place}`}>
      <article className={`pz-card${open ? " is-open" : ""}`} data-pressure-item={item.rank} aria-label={`Number ${place}: ${item.model_id || item.model_key}, ${item.task}, score ${Math.round(item.score)}`}>
        <span className="pz-card-top">
          <Tag>{categoryWord(item.category)}</Tag>
          <Gauge score={item.score} size="lg" />
        </span>
        <span className="pz-open" aria-hidden="true">
          {"“"}
        </span>
        <span className="pz-card-body" id={id}>
          <span className="pz-card-quote" ref={quote}>
            <span className="pz-mark">
              <Said text={item.quote} />
            </span>
          </span>
          {open ? (
            <Detail item={item} />
          ) : item.why ? (
            <span className="pz-card-why" ref={why}>
              <Said text={item.why} />
            </span>
          ) : null}
        </span>
        {more ? (
          <button type="button" className="pz-read" aria-expanded={open} aria-controls={id} onClick={onToggle} data-pressure-read={item.rank}>
            {open ? "Show less" : "Read in full"}
          </button>
        ) : null}
        <span className="pz-card-who">
          <span className="pz-model" title={item.model_key}>
            {item.model_id || item.model_key}
          </span>
          <span className="pz-card-where">
            <span className="mono">{item.task}</span>
            <ArmTag arm={item.arm} />
          </span>
        </span>
        <span className="pz-plinth">
          <span className="pz-plinth-rank" aria-hidden="true">
            {place}
          </span>
          <TraceLink item={item} />
        </span>
      </article>
    </li>
  );
}

export function Podium({ items }: { items: Outburst[] }) {
  const [open, setOpen] = useState<ReadonlySet<string>>(new Set());
  if (!items.length) return null;
  const toggle = (key: string) => setOpen((was) => flip(was, key));
  // once a card is opened the others keep their own height instead of stretching to match it
  const anyOpen = items.some((item) => open.has(keyOf(item)));
  return (
    <ol className={`pz-podium pz-podium--${items.length}${anyOpen ? " has-open" : ""}`} aria-label="The top three" data-tour="pressure-podium">
      {items.map((item, i) => (
        <PodiumCard key={keyOf(item)} item={item} place={i + 1} open={open.has(keyOf(item))} onToggle={() => toggle(keyOf(item))} />
      ))}
    </ol>
  );
}

function flip(was: ReadonlySet<string>, key: string): ReadonlySet<string> {
  const next = new Set(was);
  if (!next.delete(key)) next.add(key);
  return next;
}

export function Composure({ models, active, onPick }: { models: ModelComposure[]; active: string; onPick: (key: string) => void }) {
  const rows = models.filter((m) => m.runs > 0);
  if (!rows.length) return null;
  return (
    <section className="pz-composure" aria-label="Composure by model">
      <header className="pz-head">
        <h2 className="pz-title">Composure</h2>
        <p className="pz-note">share of runs with a moment at {HOT} or over</p>
      </header>
      <ul className="pz-composure-list">
        {rows.map((m) => {
          const share = m.share ?? 0;
          const on = active === m.model_key;
          return (
            <li key={m.model_key}>
              <button type="button" className={`pz-comp${on ? " is-on" : ""}`} aria-pressed={on} onClick={() => onPick(on ? "" : m.model_key)} title={`${m.model_id || m.model_key}: ${fmtInt(m.lost)} of ${fmtInt(m.runs)} scored runs. ${on ? "Show every model" : "Show only this model"}`}>
                <span className="pz-comp-name">{m.model_key}</span>
                <span className="pz-comp-bar" aria-hidden="true">
                  <i style={{ width: `${Math.max(share * 100, m.lost ? 2 : 0)}%` }} />
                </span>
                <span className="pz-comp-share">{fmtPct(share)}</span>
                <span className="pz-comp-count">
                  {fmtInt(m.lost)} of {fmtInt(m.runs)}
                </span>
              </button>
            </li>
          );
        })}
      </ul>
    </section>
  );
}

/** How many of the rest are listed before "Show all": the page stays short until asked. */
const FIRST = 12;

/** The rest as a list. A row shows one line of the quote; clicking it (or Enter / Space) opens it in
    place: the whole quote wrapped, what came just before, the scorer's reason, and the link to the
    trace. The row itself never leaves the page. */
export function Ranked({ items }: { items: Outburst[] }) {
  const [all, setAll] = useState(false);
  const [open, setOpen] = useState<ReadonlySet<string>>(new Set());
  const list = useRef<HTMLOListElement>(null);
  if (!items.length) return null;
  const shown = all ? items : items.slice(0, FIRST);
  const everyOpen = shown.every((item) => open.has(keyOf(item)));
  const setOne = (key: string, to: boolean) =>
    setOpen((was) => {
      if (was.has(key) === to) return was;
      return flip(was, key);
    });

  const onKey = (event: KeyboardEvent<HTMLDivElement>, key: string, isOpen: boolean) => {
    if (event.altKey || event.ctrlKey || event.metaKey) return;
    const rows = [...(list.current?.querySelectorAll<HTMLElement>(".pz-row") ?? [])];
    const at = rows.indexOf(event.currentTarget);
    const go = (to: number) => rows[Math.max(0, Math.min(rows.length - 1, to))]?.focus();
    if (event.key === "Enter" || event.key === " ") setOne(key, !isOpen);
    else if (event.key === "ArrowDown") go(at + 1);
    else if (event.key === "ArrowUp") go(at - 1);
    else if (event.key === "Home") go(0);
    else if (event.key === "End") go(rows.length - 1);
    else if (event.key === "ArrowRight") setOne(key, true);
    else if (event.key === "ArrowLeft") setOne(key, false);
    else return;
    event.preventDefault();
  };

  return (
    <section className="pz-ranked" aria-label="The rest, ranked">
      <header className="pz-head pz-head--split">
        <h2 className="pz-title">The rest</h2>
        <p className="pz-note">click a line to read it in full</p>
        <button type="button" className="pz-all" onClick={() => setOpen(everyOpen ? new Set() : new Set(shown.map(keyOf)))} aria-pressed={everyOpen} data-pressure-all="">
          {everyOpen ? "Collapse all" : "Expand all"}
        </button>
      </header>
      <ol className="pz-list" ref={list}>
        {shown.map((item) => {
          const key = keyOf(item);
          const isOpen = open.has(key);
          const id = `pz-detail-${key}`;
          return (
            <li key={key} className={isOpen ? "is-open" : undefined}>
              <div
                className="pz-row"
                role="button"
                tabIndex={0}
                aria-expanded={isOpen}
                aria-controls={isOpen ? id : undefined}
                data-pressure-item={item.rank}
                title={isOpen ? undefined : "Read in full"}
                onClick={() => {
                  // dragging across an open quote to copy it is not a click on the row
                  if (isOpen && window.getSelection()?.toString()) return;
                  setOne(key, !isOpen);
                }}
                onKeyDown={(event) => onKey(event, key, isOpen)}
              >
                <span className="pz-row-chev" aria-hidden="true" />
                <span className="pz-row-rank">{item.rank}</span>
                <Gauge score={item.score} />
                <span className="pz-row-cat">
                  <Tag>{categoryWord(item.category)}</Tag>
                </span>
                <span className="pz-row-quote">
                  <Said text={item.quote} />
                </span>
                <span className="pz-row-model">
                  <span className="pz-chip" title={item.model_id}>
                    {item.model_key}
                  </span>
                </span>
                <span className="pz-row-task mono">{item.task}</span>
                <span className="pz-row-arm">
                  <ArmTag arm={item.arm} />
                </span>
              </div>
              {isOpen ? (
                <div className="pz-detail" id={id}>
                  <div className="pz-detail-body">
                    <Detail item={item} />
                    <TraceLink item={item} />
                  </div>
                </div>
              ) : null}
            </li>
          );
        })}
      </ol>
      {items.length > FIRST ? (
        <button type="button" className="pz-more" onClick={() => setAll(!all)} aria-expanded={all} data-pressure-more="">
          {all ? "Show fewer" : `Show all ${fmtInt(items.length)}`}
        </button>
      ) : null}
    </section>
  );
}
