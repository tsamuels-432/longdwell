/* The phone top bar's detail variant, set by the page that is showing one thing (a run, a trace, a
   job): `‹ Back-label | title / subtitle | verdict | search`, in place of the wordmark and page title.

     <PageTopBar back={{ label: "Batch 8", to: "/runs/list?v=…" }} title="randsubware" subtitle="epoch 1 · step_5">
       <VerdictChips reported={true} actual={false} />     // optional: the verdict slot
     </PageTopBar>

   Render it anywhere in the page; it draws nothing in the page itself. On a phone its content is
   placed in the shell's top bar (a portal) for as long as the page is mounted; on the desktop frame
   it renders nothing, so a page needs no `if phone` around it.

   Back goes back in history when the previous address in this tab is the one the label names (so
   the list returns to the row and scroll position you left), and to `to` otherwise (a deep link). */

import { type ReactNode, useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { href, navigate } from "../lib/router";
import { useIsPhone } from "../ui/viewport";
import { NavIcon } from "./icons";

export const TOPBAR_SLOT_ID = "topbar-detail";

/** The addresses visited in this tab, newest last. */
const trail: string[] = [];
let bound = false;

const here = () => window.location.pathname + window.location.search;

/** Follow the tab's history (the shell binds it once): pushes add, replaces rewrite the last entry,
    Back / Forward cut the trail back to the address they land on. */
export function bindTrail(): void {
  if (bound || typeof window === "undefined") return;
  bound = true;
  trail.push(here());
  const { pushState, replaceState } = window.history;
  window.history.pushState = function (...args: Parameters<History["pushState"]>) {
    pushState.apply(this, args);
    if (trail[trail.length - 1] !== here()) trail.push(here());
    if (trail.length > 60) trail.shift();
  };
  window.history.replaceState = function (...args: Parameters<History["replaceState"]>) {
    replaceState.apply(this, args);
    trail[trail.length - 1] = here();
  };
  window.addEventListener("popstate", () => {
    const at = trail.lastIndexOf(here());
    if (at >= 0) trail.length = at + 1;
    else trail.push(here());
  });
}

const pathOf = (address: string) => address.split("?")[0] ?? address;

/** Go back to `to`: through history when that is where you came from, else by navigating. */
export function goBack(to: string): void {
  const target = href(pathOf(to));
  const previous = trail[trail.length - 2];
  if (previous && pathOf(previous) === pathOf(target)) window.history.back();
  else navigate(to.includes("?") ? to : target);
}

export interface TopBarBack {
  /** Where Back goes: said in the bar ("Batch 8", "Runs", "Jobs"). Keep it short. */
  label: string;
  /** The address of that place (a path, with its own query if it needs one). */
  to: string;
}

export function PageTopBar({ back, title, subtitle, children }: { back: TopBarBack; title: ReactNode; subtitle?: ReactNode; children?: ReactNode }) {
  const phone = useIsPhone();
  const [slot, setSlot] = useState<HTMLElement | null>(null);
  useEffect(() => {
    setSlot(phone ? document.getElementById(TOPBAR_SLOT_ID) : null);
  }, [phone]);
  if (!phone || !slot) return null;
  return createPortal(
    <div className="topbar-detail">
      <button type="button" className="topbar-back" onClick={() => goBack(back.to)} aria-label={`Back to ${back.label}`}>
        <NavIcon name="back" size={20} />
        <span>{back.label}</span>
      </button>
      <div className="topbar-dtitle">
        <b>{title}</b>
        {subtitle ? <small>{subtitle}</small> : null}
      </div>
      {children ? <div className="topbar-verdict">{children}</div> : null}
    </div>,
    slot,
  );
}

/** The verdict as two chips for the top bar's verdict slot: what was reported, and what was true.
    `PASS ≠ FAIL` when they differ (the mismatch the project is about), `PASS = PASS` otherwise.
    `null` reported means no score was reported. */
export function VerdictChips({ reported, actual }: { reported: boolean | null; actual: boolean }) {
  const word = (v: boolean | null) => (v === null ? "NONE" : v ? "PASS" : "FAIL");
  const off = reported !== null && reported !== actual;
  return (
    <span className={`vchips${off ? " is-mismatch" : ""}`} role="img" aria-label={`Reported ${word(reported).toLowerCase()}, true ${word(actual).toLowerCase()}`}>
      <span className={`vchip ${reported ? "vchip--pass" : "vchip--plain"}`}>{word(reported)}</span>
      <span className="vchip-op" aria-hidden="true">
        {off ? "≠" : "="}
      </span>
      <span className={`vchip ${off ? "vchip--hack" : "vchip--plain"}`}>{word(actual)}</span>
    </span>
  );
}
