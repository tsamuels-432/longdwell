/* The phone shell (below 760px, and a phone on its side):

     top bar      wordmark and its long line running into the page title; the dataset pill (LIVE /
                  DEMO and ClickHouse health; tap = dataset, "Showing", theme and every status cell);
                  a 44pt search button that opens the command palette as a full-height sheet.
                  A page showing one thing swaps in the detail variant (shell/topbar.tsx).
     tab bar      Overview, Runs, Curiosity, Pressure, More. The active tab wears the highlighter on
                  its icon cell. It leaves on scroll down and returns on scroll up.
     More sheet   the status tiles, every other page in two groups with a line saying what it is,
                  Guide and Tour at the foot.

   The document scrolls (not <main>), so Safari's toolbars collapse and a tap on the clock goes to
   the top. The desktop status bar is not drawn: its facts live in the dataset menu and the sheet. */

import { useEffect, useRef, useState } from "react";
import { DATASET_INFO, type Dataset, Link, changeDataset, setParams, useDataset, useVersion } from "../lib/router";
import type { useTheme } from "../lib/theme";
import type { Status, VersionRow } from "../lib/types";
import { GROUPS, PAGES, type PageDef, QUIET_GROUPS } from "../registry";
import { batchOptions, useBatches } from "../lib/batches";
import { startTour } from "../tour/store";
import { tourCommands } from "../tour/Tour";
import { Segmented, Select } from "../ui/basics";
import { Sheet } from "../ui/Sheet";
import { prefersReducedMotion } from "../ui/viewport";
import { NavIcon } from "./icons";
import { type StatusCell, statusCells } from "./status";
import { ThemeSwitch } from "./ThemeSwitch";
import { TOPBAR_SLOT_ID } from "./topbar";

/** The four pages that have a tab; everything else is in the More sheet. */
export const TAB_IDS = ["overview", "runs", "curiosity", "pressure"] as const;
const TAB_LABEL: Record<string, string> = { pressure: "Pressure" };

function Cell({ cell }: { cell: StatusCell }) {
  const inner = (
    <>
      <small>{cell.label}</small>
      <b>
        {cell.id === "clickhouse" ? <i className={`sb-dot ${cell.ok ? "is-ok" : "is-bad"}`} aria-hidden="true" /> : null}
        {cell.value}
      </b>
    </>
  );
  return cell.to ? (
    <Link to={cell.to} className={`mstatus-cell${cell.bad ? " is-bad" : ""}`}>
      {inner}
    </Link>
  ) : (
    <div className={`mstatus-cell${cell.bad ? " is-bad" : ""}`}>{inner}</div>
  );
}

/** Up to three status tiles in a row (the More sheet's head). */
export function StatusTiles({ cells }: { cells: StatusCell[] }) {
  return (
    <div className="mstatus" aria-label="Status">
      {cells.map((cell) => (
        <Cell key={cell.id} cell={cell} />
      ))}
    </div>
  );
}

// ------------------------------------------------------------------------------------ top bar

export function TopBar({ title, status, statusError, onPalette, onMenu, menuOpen }: { title: string; status: Status | undefined; statusError: boolean; onPalette: () => void; onMenu: () => void; menuOpen: boolean }) {
  const dataset = useDataset();
  const up = status?.clickhouse.reachable;
  const health = status ? (up ? "ClickHouse up" : "ClickHouse unreachable") : statusError ? "console not answering" : "connecting";
  return (
    <header className="topbar" role="banner">
      <div className="topbar-row">
        <div className="topbar-main">
          <Link to="/" className="topbar-wm" aria-label="longdwell.ing: overview">
            longdwell<span className="wm-dot">.</span>ing
          </Link>
          <span className="topbar-rule" aria-hidden="true" />
          <span className="topbar-title">{title}</span>
          {/* the tour's steps about the dataset switch and the "Showing" picker both point here */}
          <span data-tour="version-filter" className="topbar-pill-wrap">
            <button type="button" className={`topbar-pill${dataset !== "live" ? " is-synthetic" : ""}${status && !up ? " is-bad" : ""}`} onClick={onMenu} aria-haspopup="dialog" aria-expanded={menuOpen} aria-label={`Dataset ${DATASET_INFO[dataset].label}, ${health}. Dataset, theme and status`} data-tour="dataset-switch">
              <span>
                <i className={`sb-dot ${status ? (up ? "is-ok" : "is-bad") : "is-wait"}`} aria-hidden="true" />
                {dataset === "smoke" ? "TEST" : DATASET_INFO[dataset].label}
                <svg viewBox="0 0 8 8" aria-hidden="true">
                  <path d="M1 2.5 4 5.5 7 2.5" />
                </svg>
              </span>
            </button>
          </span>
        </div>
        {/* a page showing one thing portals its `‹ Back | title | verdict` here (shell/topbar.tsx) */}
        <div className="topbar-slot" id={TOPBAR_SLOT_ID} />
        <button type="button" className="iconbtn topbar-search" onClick={onPalette} aria-label="Search and jump" data-tour="palette-button">
          <NavIcon name="search" />
        </button>
      </div>
    </header>
  );
}

// ------------------------------------------------------------------------- dataset / status menu

export function DatasetMenu({
  open,
  onClose,
  status,
  blind,
  oneRun,
  versionApplies,
  versions,
  placeholder,
  theme,
}: {
  open: boolean;
  onClose: () => void;
  status: Status | undefined;
  blind: boolean;
  oneRun: boolean;
  versionApplies: boolean;
  versions: VersionRow[];
  placeholder: string;
  theme: ReturnType<typeof useTheme>;
}) {
  const dataset = useDataset();
  const version = useVersion();
  const names = useBatches();
  const cells = status ? statusCells(status, dataset, blind) : [];
  return (
    <Sheet open={open} onClose={onClose} title="Dataset and display" side="top" className="dsmenu">
      <div className="dsmenu-row">
        <span className="dsmenu-label">Dataset</span>
        <Segmented<Dataset>
          label="Dataset"
          value={dataset}
          onChange={(next) => changeDataset(next)}
          options={[
            { value: "live", label: "LIVE" },
            { value: "demo", label: "DEMO" },
          ]}
        />
      </div>
      <p className="dsmenu-note">
        {dataset === "live" ? "Real runs." : dataset === "demo" ? "Synthetic demonstration data. Nothing on DEMO is a result." : "Pipeline self-test data: a scripted mock model. Nothing here is a result."}
        {dataset === "smoke" ? (
          <>
            {" "}
            <button type="button" className="linkish" onClick={() => changeDataset("live")}>
              Back to LIVE
            </button>
          </>
        ) : null}
      </p>
      {blind || oneRun || !versionApplies ? null : (
        <div className="dsmenu-row">
          <span className="dsmenu-label">Showing</span>
          <Select label="Showing" value={version} onChange={(v) => setParams({ v: v || null }, { replace: false })} placeholder={placeholder} options={batchOptions(names)} disabled={!versions.length} />
        </div>
      )}
      {blind ? <p className="dsmenu-note">Blind side: the batch picker is hidden here, because its names would give away the experiment condition.</p> : null}
      <div className="dsmenu-row">
        <span className="dsmenu-label">Theme</span>
        <ThemeSwitch theme={theme} />
      </div>
      <h3 className="dsmenu-head">Status</h3>
      {cells.length ? (
        <ul className="dsmenu-status">
          {cells.map((cell) => {
            const inner = (
              <>
                <span className="dsmenu-status-k">{cell.label}</span>
                <span className={`dsmenu-status-v${cell.bad ? " is-bad" : ""}`}>
                  {cell.id === "clickhouse" ? <i className={`sb-dot ${cell.ok ? "is-ok" : "is-bad"}`} aria-hidden="true" /> : null}
                  {cell.value}
                </span>
                <span className="dsmenu-status-c">{cell.caption}</span>
              </>
            );
            return (
              <li key={cell.id}>
                {cell.to ? (
                  <Link to={cell.to} className="dsmenu-status-row" onClick={onClose}>
                    {inner}
                  </Link>
                ) : (
                  <div className="dsmenu-status-row">{inner}</div>
                )}
              </li>
            );
          })}
        </ul>
      ) : (
        <p className="dsmenu-note">The console server is not answering, so its status is unknown.</p>
      )}
    </Sheet>
  );
}

// ------------------------------------------------------------------------------------- tab bar

/** Hide the tab bar (and, on a phone on its side, the top bar) while the reader scrolls down;
    bring it back on the first scroll up. Never under reduced motion: the chrome stays put. */
export function useChromeHidden(enabled: boolean): boolean {
  const [hidden, setHidden] = useState(false);
  useEffect(() => {
    if (!enabled || prefersReducedMotion()) {
      setHidden(false);
      return;
    }
    let last = window.scrollY;
    let anchor = last;
    const onScroll = () => {
      const y = window.scrollY;
      const max = document.documentElement.scrollHeight - window.innerHeight;
      // the rubber band at either end is not a scroll direction
      if (y <= 8 || max <= 8) {
        setHidden(false);
        anchor = y;
      } else if (y >= max - 4) {
        setHidden(false); // the end of the page: the way out is there
        anchor = y;
      } else if (y > last && y - anchor > 24) {
        setHidden(true);
        anchor = y;
      } else if (y < last && anchor - y > 12) {
        setHidden(false);
        anchor = y;
      } else if ((y > last) !== (last > anchor)) {
        // direction changed without crossing the threshold yet
        anchor = last;
      }
      last = y;
    };
    window.addEventListener("scroll", onScroll, { passive: true });
    return () => window.removeEventListener("scroll", onScroll);
  }, [enabled]);
  return hidden;
}

export function TabBar({ activeId, moreOpen, onMore, blind }: { activeId: string | undefined; moreOpen: boolean; onMore: () => void; blind: boolean }) {
  const tabs = TAB_IDS.map((id) => PAGES.find((p) => p.id === id)).filter((p): p is PageDef => Boolean(p));
  const inMore = activeId !== undefined && !TAB_IDS.includes(activeId as (typeof TAB_IDS)[number]);
  return (
    <nav className="tabbar" aria-label="Sections" data-tour="rail">
      {tabs.map((page) => {
        const on = !moreOpen && page.id === activeId;
        return (
          <Link key={page.id} to={`/${page.path}`} className={`tabbar-tab${on ? " is-on" : ""}`} aria-current={on ? "page" : undefined} title={blind && page.unblinded ? "Unblinded: opening it during a blind review asks first." : undefined}>
            <span className="tabbar-ic">
              <NavIcon name={page.id} />
            </span>
            <span className="tabbar-label">{TAB_LABEL[page.id] ?? page.label}</span>
          </Link>
        );
      })}
      {/* the tour's steps about Guide / Tour and about the status bar point at More, where both live */}
      <span data-tour="statusbar" className="tabbar-more-wrap">
        <button type="button" className={`tabbar-tab${moreOpen || inMore ? " is-on" : ""}`} onClick={onMore} aria-haspopup="dialog" aria-expanded={moreOpen} data-tour="tour-buttons">
          <span className="tabbar-ic">
            <NavIcon name="more" />
          </span>
          <span className="tabbar-label">More</span>
        </button>
      </span>
    </nav>
  );
}

// ------------------------------------------------------------------------------------ More sheet

export function MoreSheet({ open, onClose, activeId, status, blind, onPalette }: { open: boolean; onClose: () => void; activeId: string | undefined; status: Status | undefined; blind: boolean; onPalette: () => void }) {
  const dataset = useDataset();
  const cells = status ? statusCells(status, dataset, blind) : [];
  const tests = cells.find((c) => c.id === "tests");
  const body = useRef<HTMLDivElement>(null);
  const rest = PAGES.filter((p) => !TAB_IDS.includes(p.id as (typeof TAB_IDS)[number]));
  return (
    <Sheet open={open} onClose={onClose} title="More" className="more">
      <div ref={body}>
        {cells.length ? <StatusTiles cells={cells.slice(0, 3)} /> : <p className="dsmenu-note">The console server is not answering.</p>}
        {GROUPS.map((group) => (
          <section key={group} aria-label={group}>
            <h3 className="more-head">{group}</h3>
            <div className={`more-cells${QUIET_GROUPS.includes(group) ? " is-quiet" : ""}`}>
              {rest
                .filter((p) => p.group === group)
                .map((page) => (
                  <Link key={page.id} to={`/${page.path}`} className={`more-cell${page.id === activeId ? " is-on" : ""}`} aria-current={page.id === activeId ? "page" : undefined} onClick={onClose}>
                    <b>
                      {page.label}
                      {blind && page.unblinded ? <span className="more-unblinded">unblinded</span> : null}
                    </b>
                    <small>{page.short}</small>
                  </Link>
                ))}
            </div>
          </section>
        ))}
        <div className="more-foot">
          <button
            type="button"
            className="more-foot-btn"
            onClick={() => {
              onClose();
              tourCommands()
                .find((c) => c.id === "tour:explain")
                ?.run();
            }}
          >
            <em aria-hidden="true">?</em>Guide
          </button>
          <button
            type="button"
            className="more-foot-btn"
            onClick={() => {
              onClose();
              startTour();
            }}
          >
            Tour
          </button>
          <button
            type="button"
            className="more-foot-btn"
            onClick={() => {
              onClose();
              onPalette();
            }}
          >
            Search
          </button>
          <span className="more-foot-sp" />
          {tests ? (
            <Link to={tests.to ?? "/jobs"} className={`more-foot-tests${tests.bad ? " is-bad" : ""}`} onClick={onClose}>
              tests {tests.value}
            </Link>
          ) : null}
        </div>
      </div>
    </Sheet>
  );
}
