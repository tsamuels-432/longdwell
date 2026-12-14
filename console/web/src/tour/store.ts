/* The tour's state, outside React so anything can start it: the shell's buttons, the command
   palette, the shortcut list, a `?tour=` link. One tour at a time; components read it with useTour(). */

import { useSyncExternalStore } from "react";
import { chapterStart, clampIndex, explainIndex, explainRange, flatten, forgetSeen, markSeen, move, saveResume, saveScope } from "./engine";
import { CHAPTERS } from "./steps";
import type { FlatStep, StepRange, StorageLike } from "./types";

export const STEPS: FlatStep[] = flatten(CHAPTERS);

export interface TourState {
  open: boolean;
  index: number;
  /** `chapter`: opened by "Explain this page". Next and Back stay inside `range`, and the card
      offers Done at its end. */
  scope: "all" | "chapter";
  /** The explained steps (scope `chapter` only). */
  range: StepRange | null;
  /** The address "Explain this page" was asked on. While you are still there, the tour does not
      move you to a step's own page when that page is this one or sits above it. */
  stay: string | null;
  /** "Explain this page" was asked where there is no page: a small card says so. */
  nothing: boolean;
}

const CLOSED: TourState = { open: false, index: 0, scope: "all", range: null, stay: null, nothing: false };
let state: TourState = CLOSED;
const listeners = new Set<() => void>();

function local(): StorageLike | null {
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

function session(): StorageLike | null {
  try {
    return window.sessionStorage;
  } catch {
    return null;
  }
}

function set(next: TourState): void {
  state = next;
  saveResume(session(), next.open ? (STEPS[next.index]?.id ?? null) : null);
  saveScope(session(), next.open ? { scope: next.scope, stay: next.stay } : null);
  for (const listener of listeners) listener();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function useTour(): TourState {
  return useSyncExternalStore(subscribe, () => state);
}

export function tourState(): TourState {
  return state;
}

/** Start from the beginning, or from a chapter. Starting counts as having seen the tour: it will
    not open by itself again in this browser. */
export function startTour(chapterId?: string | null): void {
  markSeen(local());
  const at = chapterId ? chapterStart(STEPS, chapterId) : 0;
  set({ ...CLOSED, open: true, index: at ?? 0 });
}

/** "Explain this page": open the part of the tour that is about the page at `pathname`, and only
    that part. Where there is no page, say so instead of starting the whole tour.
    `onScreen` (the caller looks at the page) says whether a step's target is showing. When the step
    for this address is not showing but a later one of the same page is (Analysis opens on Rates
    while there is no blind set, under the address of the Headline), the explanation starts there. */
export function explainPage(pathname: string, pageId: string | undefined, onScreen?: (step: FlatStep) => boolean): void {
  markSeen(local());
  let at = pageId === undefined ? null : explainIndex(STEPS, CHAPTERS, pathname, pageId);
  if (at === null) {
    set({ ...CLOSED, nothing: true });
    return;
  }
  const range = explainRange(STEPS, at);
  const first = STEPS[at];
  if (onScreen && first?.target && !onScreen(first)) {
    // the page's own frame (its tabs, its heading) is always there: it says nothing about which tab is showing
    const showing = STEPS.slice(at + 1, range.end + 1).find((step) => step.target && !step.target.startsWith("page-") && onScreen(step));
    if (showing) at = showing.index;
  }
  set({ ...CLOSED, open: true, index: at, scope: "chapter", range, stay: pathname });
}

/** Reopen at a step (a reload). An explained page comes back as an explained page. */
export function openAt(index: number, scope: TourState["scope"] = "all", stay: string | null = null): void {
  const at = clampIndex(STEPS, index);
  set(scope === "chapter" ? { ...CLOSED, open: true, index: at, scope, range: explainRange(STEPS, at), stay } : { ...CLOSED, open: true, index: at });
}

export function closeTour(): void {
  if (!state.open && !state.nothing) return;
  markSeen(local());
  set({ ...state, open: false, nothing: false });
}

export function nextStep(): void {
  set({ ...state, index: move(STEPS, state.index, 1, state.range) });
}

export function prevStep(): void {
  set({ ...state, index: move(STEPS, state.index, -1, state.range) });
}

export function goToChapter(chapterId: string): void {
  const at = chapterStart(STEPS, chapterId);
  if (at !== null) set({ ...CLOSED, open: true, index: at });
}

/** Carry on past the end of an explained page into the rest of the tour. */
export function widenScope(): void {
  set({ ...state, scope: "all", range: null, stay: null });
}

/** Make the tour open by itself on the next visit again (Settings can offer this). */
export function resetTourSeen(): void {
  forgetSeen(local());
}
