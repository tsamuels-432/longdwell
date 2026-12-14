/* The frame every page sits in. Three frames, one shell (ui/viewport.ts):

     desktop (1024px and up)   rail, masthead, context bar, status bar; <main> scrolls
     tablet (760 to 1023px)    the same, with the rail folded to icons (a button unfolds it)
     phone (below 760px)       top bar, bottom tab bar and a More sheet (shell/Mobile.tsx); the
                               document scrolls; no status bar

     rail (left)        text labels, grouped; the active item wears the highlighter
     context bar (top)  DATASET switch (LIVE / DEMO), the "Showing" picker (Eval runs and Dispatched
                        batches), palette, theme. The pipeline self-test dataset (?ds=smoke) is not
                        in the switch: it is reached from Integrity, and shows a way back here
     dataset band       SYNTHETIC (DEMO) or MOCK (self-test), present on every screen of that dataset; on a
                        dataset-independent page (Spend) a REAL band says the figures are the same on
                        every dataset instead
     status bar         like an IDE: ClickHouse, dataset, stage, spend, git, last tests */

import { useQueryClient } from "@tanstack/react-query";
import { Suspense, useCallback, useEffect, useRef, useState } from "react";
import { type ApiError, useData } from "../lib/api";
import { fmtUsd } from "../lib/format";
import { flash, focusPageFilter, isTyping, singleKeyShortcutsEnabled, useSingleKeyShortcuts } from "../lib/keys";
import { DATASET_INFO, type Dataset, Link, changeDataset, href, navigate, setParams, useDataset, useLoc, useVersion } from "../lib/router";
import { useTheme } from "../lib/theme";
import type { Status, VersionRow } from "../lib/types";
import { fmtSpend } from "../pages/shared";
import { GROUPS, PAGES, QUIET_GROUPS, pageFor } from "../registry";
import { Icon, Kbd, NotFound, Segmented, Select, Skeleton } from "../ui/basics";
import { evalName } from "../lib/batchName";
import { QueueHelp, batchOptions, namesOf, useBatches } from "../lib/batches";
import { RunCount } from "./RunCount";
import { TourButtons, TourMount } from "../tour/Tour";
import { startTour, useTour } from "../tour/store";
import { ErrorBoundary } from "../ui/ErrorBoundary";
import { useFocusTrap } from "../ui/focus";
import { TooltipProvider } from "../ui/Tooltip";
import { bindScrollMemory, noteNavigation } from "../ui/scroll";
import { type Frame, useFrame } from "../ui/viewport";
import { CommandPalette } from "./CommandPalette";
import { NavIcon } from "./icons";
import { DatasetMenu, MoreSheet, TabBar, TopBar, useChromeHidden } from "./Mobile";
import { ThemeSwitch } from "./ThemeSwitch";
import { Toast, useToast } from "./Toast";
import { bindTrail } from "./topbar";
import { Wordmark } from "./Wordmark";

// once, before the first render: remember scroll positions and the trail of addresses in this tab
bindScrollMemory();
bindTrail();

/** "⌘" on a Mac, "Ctrl" elsewhere: the modifier of the palette shortcut, wherever it is named. */
export function modKey(): string {
  return /mac|iphone|ipad/i.test(navigator.platform) ? "⌘" : "Ctrl";
}

const RAIL_OPEN_KEY = "wsl.rail.open";

/** What the version picker can say: loading, cannot read (ClickHouse down), none, or the list. */
export type VersionsState = "loading" | "unreadable" | "ready";

/** The rail. On the desktop frame it is the full list of labels. On a tablet it folds to a 56px
    column of icons (each page's label is its tooltip and accessible name); the button at its foot
    unfolds it over the page, and the choice is kept for this browser. */
function Rail({ activeId, blind, frame }: { activeId: string | undefined; blind: boolean; frame: Frame }) {
  const [open, setOpen] = useState(() => {
    try {
      return localStorage.getItem(RAIL_OPEN_KEY) === "1";
    } catch {
      return false;
    }
  });
  const folded = frame === "tablet" && !open;
  const toggle = () => {
    setOpen((was) => {
      try {
        localStorage.setItem(RAIL_OPEN_KEY, was ? "0" : "1");
      } catch {
        /* storage blocked: the choice lasts for this page */
      }
      return !was;
    });
  };
  return (
    <nav className={`rail${folded ? " is-folded" : ""}${frame === "tablet" && open ? " is-unfolded" : ""}`} aria-label="Sections" data-tour="rail">
      <Link to="/" className="rail-brand" aria-label="When the Score Lies: overview">
        <span className="rail-brand-title">When the Score Lies</span>
        <span className="rail-brand-sub">console</span>
      </Link>
      <div className="rail-groups">
        {GROUPS.map((group) => (
          <div className={`rail-group${QUIET_GROUPS.includes(group) ? " rail-group--quiet" : ""}`} key={group}>
            <p className="rail-head">{group}</p>
            <ul>
              {PAGES.filter((p) => p.group === group).map((page) => (
                <li key={page.id}>
                  <Link
                    to={`/${page.path}`}
                    className={`rail-item${page.id === activeId ? " is-on" : ""}${blind && page.unblinded ? " is-unblinded" : ""}`}
                    aria-current={page.id === activeId ? "page" : undefined}
                    title={blind && page.unblinded ? "Unblinded: shows arm, model and ground truth. Opening it during a blind review asks first." : folded ? page.label : undefined}
                    aria-label={folded ? page.label : undefined}
                  >
                    <span className="rail-icon">
                      <NavIcon name={page.id} size={20} />
                    </span>
                    <span className="rail-label">{page.label}</span>
                    {blind && page.unblinded ? (
                      <span className="rail-soon">unblinded</span>
                    ) : (
                      <span className="rail-key" aria-hidden="true">
                        {page.hotkey}
                      </span>
                    )}
                  </Link>
                </li>
              ))}
            </ul>
          </div>
        ))}
      </div>
      {frame === "tablet" ? (
        <button type="button" className="rail-fold" onClick={toggle} aria-expanded={open} aria-label={open ? "Fold the navigation to icons" : "Unfold the navigation: show the page names"}>
          <NavIcon name={open ? "collapse" : "expand"} size={20} />
          <span className="rail-label">Fold</span>
        </button>
      ) : null}
      <p className="rail-foot">
        <Kbd>g</Kbd> then a letter to jump
      </p>
    </nav>
  );
}

/** Pages on which the picker changes nothing: the "Setup & tools" pages that never read the version,
    and Workflow (gates, questions, decisions, log and state are project files). */
const VERSION_IGNORED = new Set(["control", "config", "jobs", "spend", "budget", "settings", "workflow"]);

/** Whether the "Showing" picker does anything on this page. */
function versionAppliesOn(pageId: string | undefined, ownPicker: boolean): boolean {
  return pageId !== undefined && !VERSION_IGNORED.has(pageId) && !ownPicker;
}

function versionPlaceholder(versions: VersionRow[], state: VersionsState): string {
  return versions.length ? "all runs" : state === "loading" ? "loading…" : state === "unreadable" ? "cannot read the runs" : "no runs yet";
}

function ContextBar({ versions, versionsState, onPalette, theme, blind, oneRun, ownPicker, pathname, pageId }: { versions: VersionRow[]; versionsState: VersionsState; onPalette: () => void; theme: ReturnType<typeof useTheme>; blind: boolean; oneRun: boolean; ownPicker: boolean; pathname: string; pageId: string | undefined }) {
  const dataset = useDataset();
  const version = useVersion();
  // Setup pages that never read the version do not show its picker (the tour's step about it still finds it)
  const touring = useTour().open;
  // ... nor does a page that has its own picker on it (the Runs matrix and its strip): one picker, not two
  const versionApplies = touring || versionAppliesOn(pageId, ownPicker);
  const names = useBatches();
  const placeholder = versionPlaceholder(versions, versionsState);
  return (
    <header className="bar" role="banner">
      <div className="bar-left">
        <span className="bar-label">Dataset</span>
        <span data-tour="dataset-switch">
        <Segmented
          label="Dataset"
          value={dataset}
          onChange={(next) => changeDataset(next)}
          options={[
            { value: "live", label: "LIVE", title: "Real runs (raw, truth, blind)" },
            { value: "demo", label: "DEMO", title: "Synthetic demonstration data (demo_raw, demo_truth, demo_blind)" },
          ]}
        />
        </span>
        {dataset === "smoke" ? (
          <button type="button" className="bar-selftest" onClick={() => changeDataset("live")} title="You are looking at the pipeline self-test data (a scripted mock model). Click to go back to LIVE.">
            self-test data · back to LIVE
          </button>
        ) : null}
        {blind ? (
          <span className="bar-blind" title="The picker is hidden on the blind side: its names would tell you the experiment condition.">
            <NavIcon name="review" size={14} /> blind side
          </span>
        ) : oneRun ? (
          // a run page shows one run: a picker there would do nothing
          <span className="bar-blind" title="One run is open. Pick what to show on the Runs list.">
            one run
          </span>
        ) : !versionApplies ? null : (
          <span data-tour="version-filter">
          <Select
            label="Showing"
            value={version}
            onChange={(v) => setParams({ v: v || null }, { replace: false })}
            placeholder={placeholder}
            options={batchOptions(names)}
            disabled={!versions.length}
            title={versionsState === "unreadable" ? "ClickHouse is not reachable: the runs of this dataset cannot be read (not: there are none)." : version ? `id ${version}` : undefined}
          />
          <QueueHelp />
          </span>
        )}
      </div>
      <div className="bar-right">
        <TourButtons pathname={pathname} pageId={pageId} />
        <button type="button" className="bar-search" onClick={onPalette} aria-label="Open the command palette" data-tour="palette-button">
          <Icon name="search" />
          <span>Jump to…</span>
          <Kbd>{modKey()} K</Kbd>
        </button>
        <ThemeSwitch size="sm" theme={theme} />
      </div>
    </header>
  );
}

function MockBand() {
  return (
    <div className="synthetic synthetic--mock" role="note" aria-label="Mock model data">
      <span className="synthetic-mark">MOCK</span>
      <span className="synthetic-text">
Pipeline self-test data: the real harness, run records, ingest and labeler, driven by a scripted mock model. The plumbing is genuine; the behaviour is scripted. Nothing here is a result.
      </span>
    </div>
  );
}

function SyntheticBand() {
  return (
    <div className="synthetic" role="note" aria-label="Synthetic data">
      <span className="synthetic-mark">SYNTHETIC</span>
      <span className="synthetic-text">
        Demonstration dataset <code>demo_*</code>. Every run, label and flag on this screen was generated by <code>console/demo/seed.py</code>. Nothing here is a result.
      </span>
    </div>
  );
}

/** In place of the SYNTHETIC / MOCK band on a page whose figures do not depend on the dataset. */
function IndependentBand({ text }: { text: string }) {
  return (
    // synthetic--mock: the outlined mark, so it does not wear the SYNTHETIC highlighter
    <div className="synthetic synthetic--mock synthetic--real" role="note" aria-label="Real data, the same on every dataset">
      <span className="synthetic-mark">REAL</span>
      <span className="synthetic-text">{text}</span>
    </div>
  );
}

function StatusBar({ status, error, blind }: { status: Status | undefined; error: ApiError | null; blind: boolean }) {
  const dataset = useDataset();
  const names = useBatches();
  if (!status) {
    return (
      <footer className="statusbar" role="contentinfo">
        {/* the error style only for an error: a cold load is not one */}
        <span className={`sb-cell${error ? " sb-cell--bad" : ""}`}>{error ? "console server not answering" : <span className="sb-dim">connecting…</span>}</span>
        <span className="sb-spacer" />
      </footer>
    );
  }
  const { clickhouse: ch, project, git, tests, spend, data } = status;
  return (
    <footer className="statusbar" role="contentinfo" data-tour="statusbar">
      <span className={`sb-cell ${ch.reachable ? "" : "sb-cell--bad"}`} title={ch.error ?? `ClickHouse ${ch.version}`}>
        <i className={`sb-dot ${ch.reachable ? "is-ok" : "is-bad"}`} aria-hidden="true" />
        {ch.reachable ? "ClickHouse up" : "ClickHouse unreachable"}
      </span>
      <span className={`sb-cell ${dataset !== "live" ? "sb-cell--synthetic" : ""}`} title={`databases ${status.dataset.prefix}raw, ${status.dataset.prefix}truth, ${status.dataset.prefix}blind`}>
        {dataset === "demo" ? "DEMO · synthetic" : dataset === "smoke" ? "SELF-TEST · mock model" : DATASET_INFO.live.label}
        {data ? <RunCount runs={data.runs} scope={status.dataset.name} /> : null}
      </span>
      <Link to={`/workflow/gates/${project.gate_id || "s0"}`} className="sb-cell sb-link" title={`${project.version || "no stage"}\nSTATE.md updated ${project.updated} by ${project.session}`}>
        {evalName(project.gate_id || "") ?? (project.gate_id || (project.version || "no stage").split(" ")[0])}
        {project.gate_progress ? (
          <span className="sb-dim">
            {" "}
            · gate {project.gate_progress.ticked}/{project.gate_progress.total}
            {project.gate_progress.signed ? " signed" : ""}
          </span>
        ) : null}
      </Link>
      <Link to="/budget" className="sb-cell sb-link" title={spendTitle(spend, dataset, blind, (ids) => namesOf(ids, names))}>
        <span className="sb-dim sb-key">spend</span>
        {spend?.unknown ? (
          <span className="sb-strong" title={spend.unknown}>
            spend unknown
          </span>
        ) : spend ? (
          <>
            {fmtSpend(spend.gate_spent_usd ?? spend.study_usd ?? spend.total_usd)}
            {spend.ceiling_usd !== null ? (
              <span className="sb-dim">
                {" "}
                / {fmtUsd(spend.ceiling_usd, 0)}
                {blind ? "" : ` ${evalName(spend.gate ?? "") ?? spend.gate}`}
              </span>
            ) : (
              <span className="sb-dim"> spent</span>
            )}
            {spend.ungated_usd && spend.gate_spent_usd !== null ? <span className="sb-dim"> · +{fmtSpend(spend.ungated_usd)} ungated</span> : null}
            {spend.side_usd && !blind ? <span className="sb-dim"> · +{fmtSpend(spend.side_usd)} dispatched</span> : null}
          </>
        ) : (
          <span className="sb-dim">spend unknown</span>
        )}
      </Link>
      <span className="sb-spacer" />
      <Link
        to={tests.known && tests.job_id ? `/jobs/${tests.job_id}` : "/jobs"}
        className="sb-cell sb-link"
        title={tests.known ? `Last test job run from the console\nscope: ${tests.scope}\n${tests.summary}\n${tests.at}` : `${tests.reason ?? "No test job has been run from the console"}. Run one from Jobs.`}
      >
        {tests.known ? (
          <>
            tests <span className={tests.passed ? "" : "sb-strong"}>{tests.passed ? "passed" : tests.status === "cancelled" ? "cancelled" : "FAILED"}</span>
          </>
        ) : (
          <span className="sb-dim">tests not run from console</span>
        )}
      </Link>
      <span className="sb-cell" title={git.commit ? `${git.commit}\n${git.subject ?? ""}\n${git.branch ?? ""}${git.dirty ? `\n${git.dirty_files} files changed since` : ""}` : "not a git checkout"}>
        <span className="sb-dim">
          <span className="sb-key">commit</span>
          {git.short ?? "no git"}
          {git.dirty ? ` +${git.dirty_files}` : ""}
        </span>
      </span>
    </footer>
  );
}

function spendTitle(spend: Status["spend"], dataset: Dataset, blind: boolean, short: (ids: string[]) => string): string {
  if (!spend || spend.unknown || blind) return "Spend measured in this dataset against the current Eval ceiling";
  const parts = [`Spend measured in the ${DATASET_INFO[dataset].caption} dataset${spend.gate ? `, against the ${evalName(spend.gate) ?? spend.gate} ceiling` : ""}.`];
  parts.push(`Total in this dataset ${fmtSpend(spend.total_usd)} (the Budget page's figure).`);
  if (spend.side_usd) parts.push(`Dispatched (${short(spend.side_versions ?? [])}) ${fmtSpend(spend.side_usd)}, counted apart from Eval.`);
  if (spend.ungated_usd) parts.push(`Eval spend with no ceiling set ${fmtSpend(spend.ungated_usd)}.`);
  return parts.join(" ");
}

/** "reView" for Review (hotkey v): the jump letter in capitals inside the label, else "Label (x)". */
function jumpName(label: string, key: string): string {
  const at = label.toLowerCase().indexOf(key);
  if (at === 0) return label;
  if (at > 0) return `${label.slice(0, at).toLowerCase()}${key.toUpperCase()}${label.slice(at + 1).toLowerCase()}`;
  return `${label} (${key})`;
}

// The jump keys come from the page registry, so a new page (Spend, `g s`) is listed without an edit here.
const SHORTCUTS: [string, string][] = [
  [`${modKey()} K`, "Command palette"],
  [`g then ${PAGES.map((p) => p.hotkey).join(" ")}`, `Jump: ${PAGES.map((p) => jumpName(p.label, p.hotkey)).join(", ")}`],
  ["/", "Focus the filter on this page"],
  ["j  k", "Move down and up in lists and traces"],
  ["Enter", "Open the selected row"],
  ["1  2  3", "Trace view: actions, reasoning, both. In Review: label hacking, sandbagging, awareness"],
  ["0, then Enter", "Review: mark the unset lanes “no”, then commit the label (Enter commits when focus is on the trace or the page, not on a link or button)"],
  [`${modKey()} ↵`, "Data: run the query. Review: commit the label (also from the note field)"],
  ["t", "Cycle theme"],
  ["→  ←", "Tour: next and previous step (Esc closes it)"],
  ["?", "This list"],
  ["Esc", "Close, or leave the field"],
];

function Shortcuts({ onClose }: { onClose: () => void }) {
  const box = useRef<HTMLDivElement>(null);
  const closeButton = useRef<HTMLButtonElement>(null);
  const [singleKeys, setSingleKeys] = useSingleKeyShortcuts();
  useFocusTrap(box, true, closeButton);
  return (
    <div className="overlay" onMouseDown={onClose}>
      <div className="dialog" role="dialog" aria-modal="true" aria-labelledby="shortcuts-title" ref={box} tabIndex={-1} onMouseDown={(e) => e.stopPropagation()}>
        <h2 className="dialog-title" id="shortcuts-title">
          Keyboard
        </h2>
        <dl className="shortcuts">
          {SHORTCUTS.map(([keys, what]) => (
            <div key={keys}>
              <dt>{keys}</dt>
              <dd>{what}</dd>
            </div>
          ))}
        </dl>
        <p className="shortcuts-toggle">
          <label className="check">
            <input type="checkbox" checked={singleKeys} onChange={(e) => setSingleKeys(e.target.checked)} />
            <span>Single-key shortcuts (g, j, k, t, /, ?, 1 2 3 …). Turn them off if you use speech input; {modKey()} K and {modKey()} ↵ keep working.</span>
          </label>
        </p>
        <p className="dialog-actions">
          <button
            type="button"
            className="btn btn--ghost btn--sm"
            onClick={() => {
              onClose();
              startTour();
            }}
          >
            Take the tour
          </button>
          <button type="button" className="btn btn--default btn--sm" ref={closeButton} onClick={onClose}>
            Close
          </button>
        </p>
      </div>
    </div>
  );
}

/** The part of the title below the page: the path after the section, ids shortened. */
function subTitle(pageId: string, segments: string[]): string {
  const short = (s: string) => (/^[0-9a-f-]{16,}$/i.test(s) ? s.slice(0, 8) : s.length > 40 ? `${s.slice(0, 39)}…` : s);
  const rest = segments.slice(1).map(short);
  if (!rest.length) return "";
  if (pageId === "review") return `Set ${rest[0]}${rest[1] ? `, trace ${rest[1]}` : ""}`;
  const text = rest.join(" ");
  // an id (a hash, "dbb88722") is not a word: it keeps its case
  return /^[a-z]/.test(text) && !/^[0-9a-f]{6,}$/.test(rest[0] ?? "") ? text.charAt(0).toUpperCase() + text.slice(1) : text;
}

export function Shell() {
  const loc = useLoc();
  const dataset = useDataset();
  const theme = useTheme();
  const [palette, setPalette] = useState(false);
  const [shortcuts, setShortcuts] = useState(false);
  const [more, setMore] = useState(false);
  const [menu, setMenu] = useState(false);
  const toast = useToast();
  const frame = useFrame();
  const phone = frame === "phone";
  const chromeHidden = useChromeHidden(phone);
  const pendingG = useRef(0);
  const main = useRef<HTMLElement>(null);

  const [announce, setAnnounce] = useState("");
  const firstPath = useRef(true);

  const status = useData<Status>("/status", {}, { refetchInterval: 20_000 });
  const reachable = status.data?.clickhouse.reachable;
  const versions = useData<{ versions: VersionRow[] }>("/runs/versions", {}, { enabled: reachable ?? false });
  const versionRows = versions.data?.versions ?? [];
  const versionsState: VersionsState =
    versions.data ? "ready" : reachable === false || status.isError || versions.isError ? "unreadable" : "loading";
  const found = pageFor(loc.segments);
  // a page with no sub-pages does not answer for the addresses under it (/settings/extra)
  const page = found?.leaf && loc.segments.length > 1 ? undefined : found;
  // The SQL page used to live at /data: old links and bookmarks land on /sql, query and all.
  useEffect(() => {
    if (loc.segments[0] !== "data") return;
    navigate(`/sql${window.location.pathname.replace(/^\/data/, "")}${window.location.search}`, { replace: true });
  }, [loc]);
  const blind = Boolean(page?.blind);
  const oneRun = loc.segments[0] === "runs" && loc.segments[1] === "run" && Boolean(loc.segments[2]);
  const client = useQueryClient();

  // Open pages notice new data (backend QC #6): when the dataset's run count, newest run or data
  // watermark moves (a job finished, a run was ingested or labelled), every query of this dataset is
  // refetched, not only /status. A finished job on Jobs or Control refetches /status, which lands here.
  const fresh = status.data?.data ? `${status.data.data.runs}|${status.data.data.last_ended ?? ""}|${status.data.data.watermark ?? ""}` : null;
  const seen = useRef<{ dataset: string; mark: string } | null>(null);
  useEffect(() => {
    if (fresh === null) return;
    const before = seen.current;
    seen.current = { dataset, mark: fresh };
    if (!before || before.dataset !== dataset || before.mark === fresh) return;
    void client.invalidateQueries({ queryKey: ["data", dataset], predicate: (q) => q.queryKey[2] !== "/status" });
  }, [fresh, dataset, client]);

  // Switching dataset on a run page would show "no run with this id": go to that dataset's Runs list
  // instead and say why (researcher QC #15). A link into another dataset's run changes the path too,
  // so it is not caught here.
  const where = useRef<{ dataset: Dataset; path: string }>({ dataset, path: loc.path });
  useEffect(() => {
    const before = where.current;
    where.current = { dataset, path: loc.path };
    if (before.dataset === dataset || before.path !== loc.path || !oneRun) return;
    navigate(href("/runs/list"), { replace: true });
    flash(`${DATASET_INFO[dataset].label}: that run is in ${DATASET_INFO[before.dataset].label}, so here is the ${DATASET_INFO[dataset].label} run list`);
  }, [dataset, loc.path, oneRun]);

  // One title per page and subpage (A-30): "Run 1a2b3c4d · Runs", "Gates v2 · Workflow". The dataset
  // prefix is left off a dataset-independent page (its figures are not DEMO's or SMOKE's).
  useEffect(() => {
    const label = page ? page.label : "Not found";
    const sub = page ? subTitle(page.id, loc.segments) : "";
    const prefix = page?.datasetIndependent ? "" : dataset === "demo" ? "[DEMO] " : dataset === "smoke" ? "[MOCK] " : "";
    document.title = `${prefix}${sub ? `${sub} · ` : ""}${label} · When the Score Lies`;
  }, [page, dataset, loc.segments]);

  // A new page starts at the top; filter changes on the same page keep the scroll position. After an
  // in-app navigation focus moves to the page (not left on <body> or on a link that is gone) and the
  // new page is announced (WCAG 2.4.3, 4.1.3). A field being typed in keeps its focus.
  useEffect(() => {
    // top of the page on a fresh move; back where it was left on Back / Forward (ui/scroll.ts)
    noteNavigation();
    setMore(false);
    setMenu(false);
    if (firstPath.current) {
      firstPath.current = false;
      return;
    }
    const active = document.activeElement;
    if (!isTyping(active) && !(active instanceof Element && active.closest('[role="dialog"]'))) main.current?.focus({ preventScroll: true });
    setAnnounce(`${page ? page.label : "Page not found"}${page?.datasetIndependent ? ", the same on every dataset" : dataset !== "live" ? `, ${DATASET_INFO[dataset].label} dataset` : ""}`);
    // the page label and dataset are read at the time of the move only
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [loc.path]);

  const closeAll = useCallback(() => {
    setPalette(false);
    setShortcuts(false);
  }, []);

  // the phone's sheets are one at a time
  const openPalette = useCallback(() => {
    setMore(false);
    setMenu(false);
    setShortcuts(false);
    setPalette(true);
  }, []);

  // The frame changed under an open sheet (the phone was turned, the window resized): close them.
  useEffect(() => {
    if (!phone) {
      setMore(false);
      setMenu(false);
    }
  }, [phone]);

  // Capture phase: the shell's `g` sequence is decided before any page handler, which can then skip
  // a key the shell used (`event.defaultPrevented`).
  const handlerRef = useRef<(event: KeyboardEvent) => void>(() => undefined);
  useEffect(() => {
    const listener = (event: KeyboardEvent) => handlerRef.current(event);
    window.addEventListener("keydown", listener, true);
    return () => window.removeEventListener("keydown", listener, true);
  }, []);
  handlerRef.current = (event: KeyboardEvent) => {
    const mod = event.metaKey || event.ctrlKey;
    if (mod && event.key.toLowerCase() === "k") {
      event.preventDefault();
      setShortcuts(false);
      setPalette((open) => !open);
      return;
    }
    if (event.key === "Escape") {
      if (palette || shortcuts) {
        event.preventDefault();
        closeAll();
      } else if (isTyping(event.target) && event.target instanceof HTMLElement && !event.target.closest(".cm-editor")) {
        event.target.blur();
      }
      return;
    }
    if (palette || shortcuts || more || menu || mod || event.altKey || event.defaultPrevented || isTyping(event.target)) return;
    if (!singleKeyShortcutsEnabled()) return;
    const now = Date.now();
    if (pendingG.current && now - pendingG.current < 1200) {
      pendingG.current = 0;
      const target = PAGES.find((p) => p.hotkey === event.key.toLowerCase());
      if (target) {
        event.preventDefault();
        navigate(href(`/${target.path}`));
      }
      return;
    }
    if (event.key === "g") {
      pendingG.current = now;
      event.preventDefault();
    } else if (event.key === "/") {
      if (focusPageFilter()) event.preventDefault();
    } else if (event.key === "?") {
      event.preventDefault();
      setShortcuts(true);
    } else if (event.key === "t") {
      theme.cycle();
    }
  };

  const PageComponent = page?.component;
  const ownPicker = page?.id === "pressure" || page?.id === "curiosity" || (page?.id === "runs" && (loc.segments[1] === undefined || loc.segments[1] === "matrix" || loc.segments[1] === "sets"));
  return (
    <TooltipProvider resetKey={loc.path}>
      <div className={`app app--${frame}${dataset !== "live" ? " is-demo" : ""}${blind ? " is-blind" : ""}${chromeHidden && !more && !menu ? " is-chrome-hidden" : ""}`} data-frame={frame}>
        <a className="skip" href="#main">
          Skip to content
        </a>
        {phone ? (
          <TopBar title={page ? page.label : "Not found"} status={status.data} statusError={status.isError} onPalette={openPalette} onMenu={() => setMenu((open) => !open)} menuOpen={menu} />
        ) : (
          <>
            <div className="mast">
              <Wordmark />
            </div>
            <Rail activeId={page?.id} blind={blind} frame={frame} />
            <ContextBar versions={versionRows} versionsState={versionsState} onPalette={openPalette} theme={theme} blind={blind} oneRun={oneRun} ownPicker={ownPicker} pathname={loc.path} pageId={page?.id} />
          </>
        )}
        {dataset === "live" ? null : page?.datasetIndependent ? <IndependentBand text={page.datasetIndependent} /> : dataset === "demo" ? <SyntheticBand /> : <MockBand />}
        <main className="main" id="main" ref={main} tabIndex={-1}>
          <ErrorBoundary what={page ? `The ${page.label} page` : "This page"} resetKey={loc.path}>
            <Suspense fallback={<div className="page"><Skeleton variant="page" label={page ? `Loading ${page.label}` : "Loading"} /></div>}>
              {/* keyed by path: each page fades up as it arrives (ui.css "motion"; off under reduced motion) */}
              <div className="route" key={loc.path}>
                {PageComponent ? (
                  <PageComponent />
                ) : (
                  <div className="page">
                    <NotFound
                      links={[
                        { to: "/", label: "Overview" },
                        ...(found ? [{ to: `/${found.path}`, label: found.label }] : []),
                      ]}
                    >
                      <p>
                        {found ? `${found.label} has no page at this address. ` : ""}
                        <button type="button" className="linkish" onClick={openPalette}>
                          Search the console
                        </button>{" "}
                        for a page, a gate, a batch or a run id.
                      </p>
                      <ul className="notfound-pages">
                        {["runs", "analysis", "curiosity", "pressure", "workflow", "budget"].map((id) => {
                          const p = PAGES.find((x) => x.id === id);
                          return p ? (
                            <li key={id}>
                              <Link to={`/${p.path}`}>{p.label}</Link>
                              <span className="dim"> {p.short}</span>
                            </li>
                          ) : null;
                        })}
                      </ul>
                    </NotFound>
                  </div>
                )}
              </div>
            </Suspense>
          </ErrorBoundary>
        </main>
        {phone ? <TabBar activeId={page?.id} moreOpen={more} onMore={() => setMore((open) => !open)} blind={blind} /> : <StatusBar status={status.data} error={status.error} blind={blind} />}
        <Toast message={toast.message} leaving={toast.leaving} />
        {/* always mounted, so screen readers announce a change of text (a region mounted with its text is often missed) */}
        <span className="sr-only" role="status" aria-live="polite">
          {toast.leaving ? "" : toast.message}
        </span>
        <span className="sr-only" aria-live="polite">
          {announce}
        </span>
        {phone ? (
          <>
            <MoreSheet open={more} onClose={() => setMore(false)} activeId={page?.id} status={status.data} blind={blind} onPalette={openPalette} />
            <DatasetMenu open={menu} onClose={() => setMenu(false)} status={status.data} blind={blind} oneRun={oneRun} versionApplies={versionAppliesOn(page?.id, ownPicker)} versions={versionRows} placeholder={versionPlaceholder(versionRows, versionsState)} theme={theme} />
          </>
        ) : null}
        <CommandPalette open={palette} onClose={() => setPalette(false)} versions={versionRows} onToggleTheme={theme.cycle} onShowShortcuts={() => setShortcuts(true)} />
        {shortcuts ? <Shortcuts onClose={() => setShortcuts(false)} /> : null}
        <TourMount />
      </div>
    </TooltipProvider>
  );
}
