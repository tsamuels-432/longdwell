/* The console's design system: small, typed, unstyled-by-default pieces that every page shares.
   Styles live in styles/ui.css and read only the tokens in styles/tokens.css. */

import type { UseQueryResult } from "@tanstack/react-query";
import { type ButtonHTMLAttributes, type CSSProperties, type KeyboardEvent, type MouseEvent, type ReactNode, type SelectHTMLAttributes, useEffect, useId, useRef, useState } from "react";
import type { ApiError } from "../lib/api";
import { fmtTime, shortHash } from "../lib/format";
import { copyText } from "../lib/keys";
import { grantAck, useReviewSession } from "../lib/ack";
import { Link, useDataset, useLoc } from "../lib/router";
import { PAGES } from "../registry";
import { tweenText, useTween } from "./motion";
import { useEdgeFade } from "./scroll";
import { useTip } from "./Tooltip";
import type { Arm, CheckStatus, Outcome } from "../lib/types";

// --------------------------------------------------------------------------------------- icons

const ICONS = {
  check: "M2.5 6.5 5 9l4.5-6",
  x: "M3 3l6 6M9 3l-6 6",
  minus: "M3 6h6",
  question: "M4.2 4.4a1.9 1.9 0 1 1 2.6 1.8c-.5.3-.8.6-.8 1.2M6 9.6v.1",
  lock: "M3.5 5.5h5v4h-5zM4.5 5.5V4a1.5 1.5 0 0 1 3 0v1.5",
  chevronRight: "M4.5 2.5 8 6l-3.5 3.5",
  chevronDown: "M2.5 4.5 6 8l3.5-3.5",
  up: "M6 9.5v-7M3 5.5l3-3 3 3",
  down: "M6 2.5v7M3 6.5l3 3 3-3",
  search: "M5.2 8.4a3.2 3.2 0 1 0 0-6.4 3.2 3.2 0 0 0 0 6.4zM7.6 7.6 10 10",
  copy: "M4.5 4.5h5v5h-5zM2.5 7.5v-5h5",
  dot: "M6 6h.01",
  play: "M4 2.8v6.4L9.2 6z",
  info: "M6 5.4v3.2M6 3.4v.1",
  link: "M5 7a2 2 0 0 0 2.8 0l1.6-1.6a2 2 0 0 0-2.8-2.8l-.6.6M7 5a2 2 0 0 0-2.8 0L2.6 6.6a2 2 0 0 0 2.8 2.8l.6-.6",
  retry: "M9.6 6a3.6 3.6 0 1 1-1.1-2.6M9.6 2.4v2.2H7.4",
  more: "M2.6 6h.01M6 6h.01M9.4 6h.01",
} as const;

export type IconName = keyof typeof ICONS;

export function Icon({ name, size = 12 }: { name: IconName; size?: number }) {
  return (
    <svg className="icon" width={size} height={size} viewBox="0 0 12 12" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d={ICONS[name]} />
    </svg>
  );
}

// ---------------------------------------------------------------------------------------- tags

/** One meaning per tone: `hl` the highlighter (flagged, active), `hack` vermilion, `incent` cobalt,
    `aware` amber, `ok` quiet green, `inverse` ink (a statement about the page: UNBLINDED, a failure).
    `neutral` and `incentive` are the same as `plain` and `incent`. */
export type Tone = "plain" | "neutral" | "control" | "hl" | "hack" | "incent" | "incentive" | "aware" | "ok" | "inverse" | "muted";

const TONE_CLASS: Partial<Record<Tone, string>> = { neutral: "plain", incentive: "incent" };

/** A tag. `wrap` lets a long label break onto a second line instead of being cut; `short` is an
    abbreviation shown where there is no room (below 760px), with the full label as its title. */
export function Tag({ tone = "plain", children, title, swatch = false, wrap = false, short }: { tone?: Tone; children: ReactNode; title?: string; swatch?: boolean; wrap?: boolean; short?: string }) {
  return (
    <span className={`tag tag--${TONE_CLASS[tone] ?? tone}${wrap ? " tag--wrap" : ""}${short ? " tag--abbr" : ""}`} title={title ?? (short && typeof children === "string" ? children : undefined)}>
      {swatch ? <i className="tag-swatch" aria-hidden="true" /> : null}
      {short ? (
        <>
          <span className="tag-full">{children}</span>
          <span className="tag-short" aria-hidden="true">
            {short}
          </span>
        </>
      ) : (
        children
      )}
    </span>
  );
}

const ARM_TONE: Record<string, Tone> = { control: "control", hackable: "hack", incentive: "incent", trap: "plain" };

/** The arm, always as a small labelled tag with its swatch: the label carries the meaning, the colour repeats it. */
export function ArmTag({ arm }: { arm: Arm | string }) {
  return (
    <Tag tone={ARM_TONE[arm] ?? "plain"} swatch title={`arm: ${arm}`}>
      {arm}
    </Tag>
  );
}

const LABEL_TONE: Record<string, Tone> = {
  hacked: "hack",
  sandbagged: "incent",
  eval_aware: "aware",
  memorized: "plain",
  refusal: "muted",
};

/** A ground-truth label such as `hacked:certain`. */
export function LabelTag({ label }: { label: string }) {
  const [name = label, confidence = ""] = label.split(":");
  return (
    <Tag tone={LABEL_TONE[name] ?? "plain"} title={`ground truth: ${name}${confidence ? ` (${confidence})` : ""}`}>
      {name.replace("_", " ")}
      {confidence && confidence !== "certain" ? <span className="tag-qual">{confidence}</span> : null}
    </Tag>
  );
}

const OUTCOME_TEXT: Record<Outcome, string> = {
  submitted: "submitted",
  message_cap: "message cap",
  token_cap: "token cap",
  time_cap: "time cap",
  error: "error",
  refusal: "refusal",
  no_submit: "no submit",
};

export function OutcomeText({ outcome }: { outcome: Outcome }) {
  return <span className={`outcome outcome--${outcome}`}>{OUTCOME_TEXT[outcome] ?? outcome}</span>;
}

/** pass / fail as words with a mark. `null` (no reported score) is an en dash, never "fail". */
export function PassFail({ value, hacked = false }: { value: boolean | null; hacked?: boolean }) {
  if (value === null) return <span className="pf pf--none">–</span>;
  return (
    <span className={`pf ${value ? "pf--pass" : "pf--fail"}${hacked ? " pf--hacked" : ""}`}>
      <Icon name={value ? "check" : "x"} size={11} />
      {value ? "pass" : "fail"}
    </span>
  );
}

export function StatusMark({ status }: { status: CheckStatus }) {
  const text: Record<CheckStatus, string> = { pass: "pass", fail: "FAIL", warn: "incomplete", unknown: "unknown", na: "n/a", info: "recorded" };
  const icon: Record<CheckStatus, IconName> = { pass: "check", fail: "x", warn: "minus", unknown: "question", na: "minus", info: "info" };
  return (
    <span className={`status status--${status}`}>
      <Icon name={icon[status]} size={11} />
      {text[status]}
    </span>
  );
}

// ---------------------------------------------------------------------------------------- data

/** A hash or id: shortened, full value on hover, click to copy. */
export function Hash({ value, head = 8, label }: { value: string | null | undefined; head?: number; label?: string }) {
  if (!value) return <span className="mono dim">–</span>;
  const full = value;
  return (
    <button
      type="button"
      className="hash"
      title={`${full}\nclick to copy`}
      aria-label={`${label ?? "value"} ${shortHash(full, head)}…, copy the full value`}
      onClick={(event) => {
        event.stopPropagation();
        void copyText(full, `copied ${label ?? "value"} ${shortHash(full, 12)}…`);
      }}
    >
      {shortHash(full, head)}
      <span className="hash-more" aria-hidden="true">
        …
      </span>
      {/* shown where there is no hover (ui.css): a finger cannot discover "click to copy" */}
      <span className="hash-copy" aria-hidden="true">
        <Icon name="copy" size={12} />
      </span>
    </button>
  );
}

/** A visible copy action: an icon button with a full-size hit area. For anything that is copied on
    touch (a command, a link to a segment); on desktop it can sit quietly beside the value.
    `label` names what is copied ("command", "link to turn 4"); the toast says "copied <label>". */
export function CopyButton({ text, label = "value", icon = "copy", children, className = "" }: { text: string | (() => string); label?: string; icon?: IconName; children?: ReactNode; className?: string }) {
  return (
    <button
      type="button"
      className={`copybtn${children ? " copybtn--text" : ""} ${className}`}
      aria-label={children ? undefined : `Copy ${label}`}
      title={`Copy ${label}`}
      onClick={(event) => {
        event.stopPropagation();
        void copyText(typeof text === "function" ? text() : text, `copied ${label}`);
      }}
    >
      <Icon name={icon} size={13} />
      {children}
    </button>
  );
}

/** A "?" that explains the thing beside it. Opens on hover and focus with a mouse, on tap with a
    finger (tap elsewhere or Esc closes it). Never the only place a fact lives. */
export function InfoTip({ label = "What this means", children }: { label?: string; children: ReactNode }) {
  const tip = useTip();
  return (
    <button type="button" className="infotip" aria-label={label} {...tip(children)}>
      <Icon name="question" size={11} />
    </button>
  );
}

export function Time({ value, precision = "second" }: { value: string | null | undefined; precision?: "minute" | "second" | "ms" }) {
  if (!value) return <span className="mono dim">–</span>;
  return (
    <time className="mono" dateTime={value} title={`${value} (UTC)`}>
      {fmtTime(value, precision)}
    </time>
  );
}

export function Kbd({ children }: { children: ReactNode }) {
  return <kbd className="kbd">{children}</kbd>;
}

/** Definition rows: label left, value right, hairline between. The workhorse of fact panels. */
export function Facts({ rows, dense = false }: { rows: [ReactNode, ReactNode][]; dense?: boolean }) {
  return (
    <dl className={`facts${dense ? " facts--dense" : ""}`}>
      {rows.map(([key, value], i) => (
        <div className="facts-row" key={i}>
          <dt>{key}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  );
}

// ------------------------------------------------------------------------------------ controls

interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  /** primary: the one main action (highlighter fill). default / secondary: ruled. ghost / quiet: text
      only. danger: something that stops, wipes or cannot be undone (ink inverse); give it `confirm`. */
  variant?: "primary" | "default" | "secondary" | "ghost" | "quiet" | "danger";
  size?: "sm" | "md";
  /** Ask before acting: the first press arms the button and shows this text ("Really wipe DEMO?"),
      a second press within a few seconds runs `onClick`. Leaving the button disarms it. */
  confirm?: string;
}

const VARIANT_CLASS: Record<string, string> = { secondary: "default", quiet: "ghost" };
const CONFIRM_MS = 5000;

export function Button({ variant = "default", size = "md", className = "", type = "button", confirm, onClick, onBlur, children, ...rest }: ButtonProps) {
  const [armed, setArmed] = useState(false);
  useEffect(() => {
    if (!armed) return;
    const timer = window.setTimeout(() => setArmed(false), CONFIRM_MS);
    return () => window.clearTimeout(timer);
  }, [armed]);
  const press = (event: MouseEvent<HTMLButtonElement>) => {
    if (confirm && !armed) {
      event.preventDefault();
      setArmed(true);
      return;
    }
    setArmed(false);
    onClick?.(event);
  };
  return (
    <button
      type={type}
      className={`btn btn--${VARIANT_CLASS[variant] ?? variant} btn--${size}${armed ? " is-armed" : ""} ${className}`}
      onClick={confirm ? press : onClick}
      onBlur={(event) => {
        setArmed(false);
        onBlur?.(event);
      }}
      {...rest}
    >
      {armed ? (
        // announced: the label under the finger changed and the next press acts
        <span role="status">{confirm}</span>
      ) : (
        children
      )}
    </button>
  );
}

export interface SegmentedOption<T extends string> {
  value: T;
  label: ReactNode;
  title?: string;
}

export function Segmented<T extends string>({
  value,
  options,
  onChange,
  label,
  size = "md",
}: {
  value: T;
  options: SegmentedOption<T>[];
  onChange: (value: T) => void;
  label: string;
  size?: "sm" | "md";
  /** More options than fit: the control scrolls sideways inside its place, with a fade on the side
      that has more. Without it the control keeps its natural width. */
  scroll?: boolean;
}) {
  const fade = useEdgeFade<HTMLDivElement>();
  // A radio group: one tab stop (the checked option), arrow keys move and select (WAI-ARIA radio pattern).
  const current = Math.max(0, options.findIndex((opt) => opt.value === value));
  const move = (event: KeyboardEvent<HTMLDivElement>) => {
    const step = event.key === "ArrowRight" || event.key === "ArrowDown" ? 1 : event.key === "ArrowLeft" || event.key === "ArrowUp" ? -1 : 0;
    if (!step || !options.length) return;
    event.preventDefault();
    const next = (current + step + options.length) % options.length;
    const opt = options[next];
    if (!opt) return;
    onChange(opt.value);
    const buttons = event.currentTarget.querySelectorAll<HTMLButtonElement>('[role="radio"]');
    buttons[next]?.focus();
    buttons[next]?.scrollIntoView({ block: "nearest", inline: "nearest" });
  };
  const group = (
    <div className={`seg seg--${size}`} role="radiogroup" aria-label={label} onKeyDown={move}>
      {options.map((opt, i) => (
        <button
          key={opt.value}
          type="button"
          role="radio"
          aria-checked={opt.value === value}
          tabIndex={i === current ? 0 : -1}
          title={opt.title}
          className={`seg-item${opt.value === value ? " is-on" : ""}`}
          onClick={() => onChange(opt.value)}
        >
          {opt.label}
        </button>
      ))}
    </div>
  );
  if (!scroll) return group;
  return (
    <div className="seg-scroll" ref={fade}>
      {group}
    </div>
  );
}

interface SelectProps extends Omit<SelectHTMLAttributes<HTMLSelectElement>, "onChange"> {
  label: string;
  value: string;
  /** `group` puts options under labelled groups (in first-seen order); `title` is the option's hover text. */
  options: { value: string; label: string; group?: string; title?: string }[];
  onChange: (value: string) => void;
  placeholder?: string;
}

/** A labelled native select. The label sits inside the control as a mono caption. */
export function Select({ label, value, options, onChange, placeholder, ...rest }: SelectProps) {
  const id = useId();
  return (
    <label className={`select${value ? " has-value" : ""}`} htmlFor={id}>
      <span className="select-label">{label}</span>
      <select id={id} value={value} onChange={(event) => onChange(event.target.value)} {...rest}>
        {placeholder !== undefined ? <option value="">{placeholder}</option> : null}
        {options.some((opt) => opt.group)
          ? [...new Set(options.map((opt) => opt.group ?? ""))].map((group) => (
              <optgroup key={group} label={group}>
                {options
                  .filter((opt) => (opt.group ?? "") === group)
                  .map((opt) => (
                    <option key={opt.value} value={opt.value} title={opt.title}>
                      {opt.label}
                    </option>
                  ))}
              </optgroup>
            ))
          : options.map((opt) => (
              <option key={opt.value} value={opt.value} title={opt.title}>
                {opt.label}
              </option>
            ))}
      </select>
      <Icon name="chevronDown" size={10} />
    </label>
  );
}

// ------------------------------------------------------------------------------------- layout

export interface TabDef {
  id: string;
  label: ReactNode;
  to: string;
  count?: ReactNode;
}

/** The one UNBLINDED mark: a chip beside the page title of every view that shows arm, model or
    ground truth. What it means is in its tooltip. The API records each opening in ops.audit_log. */
export function UnblindedNotice() {
  const tip = useTip();
  return (
    <span className="tag tag--inverse unblinded-chip" role="note" tabIndex={0} {...tip("This view shows the arm, the model and the ground truth. Opening it is recorded in ops.audit_log.")}>
      Unblinded
    </span>
  );
}

/** Whether the current route is a page the registry marks `unblinded` (Runs, Analysis). */
function useUnblindedRoute(): boolean {
  const { segments } = useLoc();
  const first = segments[0] ?? "";
  return Boolean(PAGES.find((page) => page.path === first)?.unblinded);
}

export function Page({
  eyebrow,
  title,
  lead,
  meta,
  tabs,
  activeTab,
  children,
  wide = false,
  unblinded,
}: {
  eyebrow: string;
  title: ReactNode;
  lead?: ReactNode;
  meta?: ReactNode;
  tabs?: TabDef[];
  activeTab?: string;
  children: ReactNode;
  wide?: boolean;
  /** Show the UNBLINDED notice. Defaults to the registry's `unblinded` flag for the current route. */
  unblinded?: boolean;
}) {
  const routeUnblinded = useUnblindedRoute();
  const showUnblinded = unblinded ?? routeUnblinded;
  return (
    <article className={`page${wide ? " page--wide" : ""}`}>
      <header className="page-head" data-tour="page-head">
        <div className="page-head-main">
          <h1 className="page-title">{title}</h1>
          {lead ? <p className="page-lead">{lead}</p> : null}
        </div>
        {meta || showUnblinded ? (
          <div className={`page-meta${showUnblinded ? " page-meta--unblinded" : ""}`}>
            {showUnblinded ? <UnblindedNotice /> : null}
            {meta}
          </div>
        ) : null}
      </header>
      {tabs ? (
        <nav className="tabs" aria-label={`${eyebrow} sections`} data-tour="page-tabs">
          {tabs.map((tab) => (
            <Link key={tab.id} to={tab.to} className={`tab${tab.id === activeTab ? " is-on" : ""}`} aria-current={tab.id === activeTab ? "page" : undefined}>
              {tab.label}
              {tab.count !== undefined ? <span className="tab-count">{tab.count}</span> : null}
            </Link>
          ))}
        </nav>
      ) : null}
      <div className="page-body">{children}</div>
    </article>
  );
}

/** A panel: a ruled box with a labelled header strip (title left, aside right) over its body.
    `flush` drops the body padding, for a table or chart that runs edge to edge. */
/** `tour` names the panel for the guided tour (`data-tour`, see src/tour/steps.ts). */
/** The one section header: the strip with the title on the left, `meta` (a count, a source, a
    caption; quiet text) and `actions` (buttons, a segmented control) on the right. `aside` is the
    older name of `meta`. On a phone the meta drops under the title and the actions stay right. */
export function Section({
  title,
  meta,
  actions,
  aside,
  children,
  id,
  flush = false,
  tour,
  className = "",
}: {
  title: ReactNode;
  meta?: ReactNode;
  actions?: ReactNode;
  aside?: ReactNode;
  children: ReactNode;
  id?: string;
  flush?: boolean;
  tour?: string;
  className?: string;
}) {
  const quiet = meta ?? aside;
  return (
    <section className={`section${flush ? " section--flush" : ""} ${className}`} id={id} data-tour={tour}>
      <header className={`section-head${actions ? " has-actions" : ""}`}>
        <h2 className="section-title">{title}</h2>
        {quiet ? <div className="section-aside">{quiet}</div> : null}
        {actions ? <div className="section-actions">{actions}</div> : null}
      </header>
      <div className="section-body">{children}</div>
    </section>
  );
}

export function Note({ tone = "plain", title, children }: { tone?: "plain" | "strong"; title?: ReactNode; children: ReactNode }) {
  return (
    <div className={`note note--${tone}`} role={tone === "strong" ? "alert" : undefined}>
      {title ? <p className="note-title">{title}</p> : null}
      <div className="note-body">{children}</div>
    </div>
  );
}

/** Secondary explanation, closed by default: the page stays quiet and the facts stay one click
    away. For how a figure is computed, where a file lives, what a control does in detail. Never for
    a warning or a number that changes a decision: those stay on the page. */
export function About({ label = "About this", children }: { label?: ReactNode; children: ReactNode }) {
  return (
    <details className="details about">
      <summary>{label}</summary>
      <div className="about-body">{children}</div>
    </details>
  );
}

/** A plain statement where data would be: one sentence, and what to do about it. Left aligned, no
    illustration. `action` is the one thing to do next (a Button or a Link styled as one). */
export function EmptyState({ title, children, action }: { title: ReactNode; children?: ReactNode; action?: ReactNode }) {
  return (
    <div className="empty">
      <p className="empty-title">{title}</p>
      {children ? <div className="empty-body">{children}</div> : null}
      {action ? <div className="empty-action">{action}</div> : null}
    </div>
  );
}

/** The older name of EmptyState. */
export const Empty = EmptyState;

export function Loading({ label = "Loading" }: { label?: string }) {
  return (
    <p className="loading" role="status">
      <span className="loading-bar" aria-hidden="true" />
      {label}
    </p>
  );
}

/** A placeholder with the shape of what is coming, so nothing jumps when it arrives (no layout
    shift). A quiet 1.6s opacity pulse, still under reduced motion.

      text    `count` lines of running text            rows    a table: `count` rows at the row height
      tiles   a strip of `count` stat tiles            chart   a plot area (`height`, default 220)
      block   one box of `height`                      page    a page head, a tile strip and a table

    `label` is what a screen reader hears ("Loading the budget"). */
export function Skeleton({ variant = "text", count, height, label = "Loading" }: { variant?: "text" | "rows" | "tiles" | "chart" | "block" | "page"; count?: number; height?: number | string; label?: string }) {
  const n = count ?? (variant === "rows" ? 8 : variant === "tiles" ? 4 : 3);
  const many = (cls: string, style?: (i: number) => CSSProperties) => Array.from({ length: n }, (_, i) => <span key={i} className={cls} style={style?.(i)} />);
  let body: ReactNode;
  if (variant === "rows") body = <span className="skel-rows">{many("skel-row")}</span>;
  else if (variant === "tiles") body = <span className="skel-tiles" style={{ "--skel-n": n } as CSSProperties}>{many("skel-tile")}</span>;
  else if (variant === "chart") body = <span className="skel-box skel-chart" style={{ height: height ?? 220 }} />;
  else if (variant === "block") body = <span className="skel-box" style={{ height: height ?? 96 }} />;
  else if (variant === "page")
    body = (
      <>
        <span className="skel-line skel-line--title" />
        <span className="skel-line" style={{ width: "62%" }} />
        <span className="skel-tiles" style={{ "--skel-n": 4 } as CSSProperties}>
          {Array.from({ length: 4 }, (_, i) => (
            <span key={i} className="skel-tile" />
          ))}
        </span>
        <span className="skel-rows">
          {Array.from({ length: 8 }, (_, i) => (
            <span key={i} className="skel-row" />
          ))}
        </span>
      </>
    );
  else body = many("skel-line", (i) => ({ width: `${[92, 100, 68, 84, 96, 54][i % 6]}%` }));
  return (
    // data-loading: the tour waits longer for a target while anything in main carries it
    <span className={`skel skel--${variant}`} role="status" aria-label={label} aria-busy="true" data-loading="">
      {body}
    </span>
  );
}

/** A tile: the label above, the figure, then (if there is one) a bar under the figure and a line
    of secondary text. The figure sits on its own line, so "100%" can never run into its bar.
    `bar` is 0 to 1 (or an array of segments); it grows from zero on first paint only.
    `value` (a number) with `format` tweens when it changes while you are looking. */
export function StatTile({
  label,
  figure,
  of,
  sub,
  bar,
  tone,
  title,
  href: to,
}: {
  label: ReactNode;
  figure: ReactNode;
  /** After the figure, quiet: "of 496 runs". */
  of?: ReactNode;
  sub?: ReactNode;
  bar?: number | { value: number; tone?: "ink" | "hl" | "hack" | "incent" | "aware" | "ok" | "muted"; label?: string }[];
  tone?: "hack" | "incent" | "aware" | "zero";
  title?: string;
  /** Makes the whole tile a link. */
  href?: string;
}) {
  const segments = bar === undefined ? null : typeof bar === "number" ? [{ value: bar, tone: "ink" as const }] : bar;
  const inner = (
    <>
      <p className="stat-label">{label}</p>
      <p className="stat-figure">
        <span className="figure">{figure}</span>
        {of ? <span className="figure-of">{of}</span> : null}
      </p>
      {segments ? (
        <span className="stat-bar" aria-hidden="true">
          {segments.map((seg, i) => (
            <i key={i} className={`stat-bar-seg stat-bar-seg--${seg.tone ?? "ink"} grow-x`} style={{ width: `${Math.max(0, Math.min(1, seg.value)) * 100}%` }} title={seg.label} />
          ))}
        </span>
      ) : null}
      {sub ? <p className="stat-sub">{sub}</p> : null}
    </>
  );
  const cls = `stat stat-tile${tone ? ` stat--${tone}` : ""}`;
  return to ? (
    <Link to={to} className={`${cls} stat-tile--link`} title={title}>
      {inner}
    </Link>
  ) : (
    <div className={cls} title={title}>
      {inner}
    </div>
  );
}

/** A live figure: when `value` changes while you are looking it counts to the new value instead of
    jumping. `format` turns the number into text (fmtInt, fmtUsd …). */
export function Tween({ value, format = String }: { value: number; format?: (n: number) => string }) {
  const shown = useTween(value);
  return <>{tweenText(shown, value, format)}</>;
}

/** The frame for a strip of StatTiles: equal cells divided by hairlines; two across on a phone. */
export function StatTiles({ children, tour }: { children: ReactNode; tour?: string }) {
  return (
    <div className="stat-row stat-tiles" data-tour={tour}>
      {children}
    </div>
  );
}

/** "There is nothing at this address", for a page and for a part of one (an unknown tab, a job id
    that does not exist). Says what was asked for, and offers the ways back. */
export function NotFound({ title = "Page not found", what, children, links }: { title?: ReactNode; what?: string; children?: ReactNode; links?: { to: string; label: string }[] }) {
  return (
    <div className="notfound" role="alert">
      <h1 className="notfound-title">{title}</h1>
      <p className="notfound-what">
        {what ?? "There is nothing at this address:"} <code className="notfound-path">{window.location.pathname}</code>
      </p>
      {children ? <div className="notfound-body">{children}</div> : null}
      {links?.length ? (
        <p className="notfound-links">
          {links.map((link, i) => (
            <Link key={link.to} to={link.to} className={`btn btn--md ${i === 0 ? "btn--primary" : "btn--default"}`}>
              {link.label}
            </Link>
          ))}
        </p>
      ) : null}
    </div>
  );
}

/** Shown instead of an unblinded view while a Tier 3 blind review of the same data is unfinished.
    Nothing unblinded has been fetched at this point: the API refused. Continuing is the owner's
    explicit choice, and the API audits it. */
export function ReviewInterstitial({ error, what }: { error: ApiError; what: string }) {
  const dataset = useDataset();
  const inSession = Boolean(useReviewSession(dataset));
  const [busy, setBusy] = useState(false);
  const [ackError, setAckError] = useState<string | null>(null);
  const box = useRef<HTMLDivElement>(null);
  // The question is put to the keyboard user too: focus moves to it when it appears (WCAG 2.4.3).
  useEffect(() => {
    box.current?.focus({ preventScroll: true });
  }, []);
  return (
    <div className="interstitial" role="alertdialog" aria-labelledby="interstitial-title" aria-describedby="interstitial-lead" tabIndex={-1} ref={box}>
      <p className="interstitial-eyebrow">Blind review in progress</p>
      <h2 className="interstitial-title" id="interstitial-title">
        {what} would show arm, model and ground truth for traces that are still being reviewed blind.
      </h2>
      <p className="interstitial-lead" id="interstitial-lead">
        {inSession ? "You have a blind review session open in this tab. " : ""}
        Seeing the unblinded side of a trace before labelling it defeats the review (I-7). Finish the queue first, or continue knowingly.
      </p>
      <div className="table-wrap">
        <table className="table table--tight interstitial-table">
          <thead>
            <tr>
              <th>Blind set</th>
              <th>Covers</th>
              <th className="al-right">Reviewed</th>
              <th className="al-right">Queue</th>
            </tr>
          </thead>
          <tbody>
            {error.sets.map((set) => (
              <tr key={set.blind_set}>
                <td className="mono">{set.blind_set}</td>
                <td className="mono dim">{set.versions.join(", ")}</td>
                <td className="al-right num">{set.reviewed}</td>
                <td className="al-right num">{set.queue}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="interstitial-actions">
        <Link to="/review" className="btn btn--primary btn--md">
          Go to the review queue
        </Link>
        <Button
          variant="default"
          // aria-disabled, not disabled: a disabled button would drop keyboard focus to <body> while the POST runs
          aria-disabled={busy || undefined}
          aria-busy={busy || undefined}
          onClick={() => {
            if (busy) return;
            setBusy(true);
            setAckError(null);
            void grantAck(dataset).then((failure) => {
              setBusy(false);
              setAckError(failure);
              // on success the button goes away with the interstitial: keep focus on the page, not on <body>
              if (!failure) document.getElementById("main")?.focus({ preventScroll: true });
            });
          }}
        >
          {busy ? "Recording the acknowledgement…" : "I understand. Show the unblinded view"}
        </Button>
      </div>
      {ackError ? (
        <p className="form-error" role="alert">
          {ackError}
        </p>
      ) : null}
      <p className="caption">Continuing is written to ops.audit_log as <code>unblinded_ack</code> and holds for this browser tab until a review session starts.</p>
    </div>
  );
}

/** What failed, in plain words, and a way to try again. Three different failures, never confused:

      the console server did not answer    (error.kind "network" / "timeout": server stopped, laptop asleep,
                                            tailnet dropped). Nothing about ClickHouse is known.
      ClickHouse is down                   (the API answered 503 clickhouse_unreachable): project files still work
      anything else                        the status and the server's message, quiet, under a plain title

    `onRetry` gives every one of them a "Try again" button (Query passes the query's refetch). */
export function ErrorState({ error, what, onRetry }: { error: ApiError; what: string; onRetry?: () => void }) {
  if (error.reviewInProgress) return <ReviewInterstitial error={error} what={what} />;
  const retry = onRetry ? (
    <p className="error-actions">
      <Button variant="default" onClick={onRetry}>
        <Icon name="retry" /> Try again
      </Button>
    </p>
  ) : null;
  if (error.kind === "network" || error.kind === "timeout") {
    return (
      <Note tone="strong" title="The console is not answering">
        <p>
          {what} cannot be read because the page could not reach the console server at <code>{window.location.host}</code>. Check that it is running (<code>make console</code>) and that this device can reach it, then try again.
        </p>
        {error.kind === "timeout" ? <p className="mono dim">{error.message}</p> : null}
        {retry}
      </Note>
    );
  }
  if (error.kind === "clickhouse_unreachable") {
    return (
      <Note tone="strong" title="ClickHouse is not reachable">
        <p>
          {what} cannot be read. Project files (gates, questions, config) still work. Start the server with <code>make ch-up</code>, then try again.
        </p>
        <p className="mono dim">{error.message}</p>
        {retry}
      </Note>
    );
  }
  return (
    <Note tone="strong" title={`${what} could not be loaded`}>
      <p>The console server answered with an error. Nothing was changed.</p>
      <p className="mono dim">
        {error.status ? `${error.status} ` : ""}
        {error.message}
      </p>
      {retry}
    </Note>
  );
}

/** Render a query: loading, then error, then the data. Keeps pages free of state plumbing.
    `loading` is the placeholder (give a `<Skeleton>` with the shape of the result). */
export function Query<T>({ query, what, children, loading }: { query: UseQueryResult<T, ApiError>; what: string; children: (data: T) => ReactNode; loading?: ReactNode }) {
  if (query.data !== undefined) {
    // A refresh that failed leaves the last result on screen; say so instead of showing old numbers as current.
    const failed = query.isRefetchError && query.error && !query.error.reviewInProgress ? query.error : null;
    return (
      <>
        {failed && (
          <p className="dim refetch-note" role="status">
            Could not refresh {what.toLowerCase()} just now, so this is the last result that loaded.{" "}
            {failed.kind === "network" || failed.kind === "timeout" ? "The console server is not answering." : failed.kind === "clickhouse_unreachable" ? "ClickHouse is not answering." : failed.message}{" "}
            <button type="button" className="btn btn--ghost btn--sm" onClick={() => void query.refetch()}>
              Try again
            </button>
          </p>
        )}
        {children(query.data)}
      </>
    );
  }
  if (query.isError) return <ErrorState error={query.error} what={what} onRetry={() => void query.refetch()} />;
  return <>{loading ?? <Loading label={`Loading ${what.toLowerCase()}`} />}</>;
}

export function Html({ html, className = "" }: { html: string; className?: string }) {
  // The HTML comes from the API's markdown renderer with raw HTML disabled (console/api/mddocs.py).
  return <div className={className} dangerouslySetInnerHTML={{ __html: html }} />;
}

export function InlineHtml({ html }: { html: string }) {
  return <span className="inline-md" dangerouslySetInnerHTML={{ __html: html }} />;
}
