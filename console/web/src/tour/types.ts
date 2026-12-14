/* The shapes of the guided tour. The script (steps.ts) is plain data in these shapes; the engine
   (engine.ts) is pure logic over them; Tour.tsx draws it. Types only: nothing here runs. */

/** A button a step can offer in its card. Kept as data so the script stays serialisable. */
export interface TourAction {
  label: string;
  /** `dataset`: switch the console to that dataset (the tour reads best on DEMO). */
  kind: "dataset";
  value: "live" | "demo" | "smoke";
}

export interface TourStep {
  /** Unique across the whole tour. Also what a reload resumes from. */
  id: string;
  /** The page this step is told on: a path without a query ("/runs/list"). A segment that starts
      with `$` is looked up when the step opens ("/runs/run/$exampleRun"). Left out: stay where you are. */
  route?: string;
  /** Other pages this step's target is also on (plain paths). The tour does not move you off one of
      them, and "Explain this page" there opens this step. */
  alsoOn?: string[];
  /** Page-local query params to set with the route (dataset and version are kept as they are). */
  params?: Record<string, string>;
  /** What to point at: a `data-tour` name ("runs-matrix"), or a raw CSS selector when it starts with
      `#`, `.` or `[`. Left out: a centered card with nothing spotlit. */
  target?: string;
  title: string;
  /** One paragraph, or several. Plain language, addressed to "you". */
  body: string | string[];
  /** Shown under "Why this matters". */
  why?: string;
  /** Shown under "Try it". */
  tryIt?: string;
  /** Said when the target is not on screen: what would be there, and how to make it appear. */
  missing?: string;
  action?: TourAction;
  /** A block the card fills in from the project as it is now (Tour.tsx draws it):
      `next` = the current gate, its open items, the questions waiting and the next action. */
  live?: "next";
}

export interface TourChapter {
  id: string;
  title: string;
  /** One line for the chapter menu and the command palette. */
  summary: string;
  /** Registry page ids this chapter explains ("Explain this page" opens the chapter of the current page). */
  pages: string[];
  steps: TourStep[];
}

/** A step with its place in the whole tour worked out. */
export interface FlatStep extends TourStep {
  /** 0-based position in the whole tour. */
  index: number;
  chapterId: string;
  chapterTitle: string;
  /** 0-based. */
  chapterIndex: number;
  /** 0-based position inside its chapter. */
  indexInChapter: number;
  chapterLength: number;
}

/** A run of steps, by index in the whole tour, both ends included. */
export interface StepRange {
  start: number;
  end: number;
}

export interface Rect {
  left: number;
  top: number;
  width: number;
  height: number;
}

export interface Size {
  width: number;
  height: number;
}

export type Side = "bottom" | "top" | "right" | "left" | "inside" | "center" | "sheet-bottom" | "sheet-top";

export interface Placement {
  left: number;
  top: number;
  side: Side;
}

/** Just enough of Storage for the tour, so tests can pass a plain object. */
export interface StorageLike {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
  removeItem(key: string): void;
}
