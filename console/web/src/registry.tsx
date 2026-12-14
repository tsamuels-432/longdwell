/* The page registry: the one list that drives the left rail, the router, the `g` jump keys and
   the command palette.

   To add a page:
     1. write src/pages/<Name>.tsx exporting a default component
     2. add (or edit) its entry below: path, label, group, hotkey, component
   Nothing else needs to change. A page reads the rest of its path with `useLoc().segments`. */

import type { ComponentType, LazyExoticComponent } from "react";
import { lazyPage as lazy } from "./ui/lazyPage";

/** The rail has two sections. "Experiment" is the work itself: run agents, look at the runs, read
    what was found. "Setup & tools" is everything about the tool: launching by hand, settings, checks,
    money. The shell draws the second one quieter. */
export type NavGroup = "Experiment" | "Setup & tools";

export interface PageDef {
  id: string;
  /** First path segment; "" is the root. */
  path: string;
  label: string;
  group: NavGroup;
  /** Pressed after `g` to jump here. */
  hotkey: string;
  component: LazyExoticComponent<ComponentType> | ComponentType;
  /** One line for the command palette. */
  blurb: string;
  /** A few words for the phone's More sheet, under the label ("Rates, tiers, funnel"). */
  short: string;
  /** The page has no sub-pages: any path under it (/settings/extra) is "not found", not the page. */
  leaf?: boolean;
  /** The page shows arm, model or ground truth. Marked in the rail while a blind review is open. */
  unblinded?: boolean;
  /** The page is the blind side: the shell drops everything that could identify a run. */
  blind?: boolean;
  /** The page shows the same real figures whatever dataset is selected (Spend: the OpenRouter
      account). On DEMO and the pipeline self-test data the shell shows this sentence in place of the SYNTHETIC / MOCK band,
      which would otherwise claim that everything on the screen was generated. The dataset switch
      stays visible: it still applies to every other page. */
  datasetIndependent?: string;
}

export const PAGES: PageDef[] = [
  { id: "run", path: "run", label: "Run agents", group: "Experiment", hotkey: "n", component: lazy(() => import("./pages/Run")), short: "Launch a batch", blurb: "Pick a model and a size, press one button, read what happened" },
  { id: "runs", path: "runs", label: "Runs", group: "Experiment", hotkey: "r", component: lazy(() => import("./pages/Runs")), short: "Matrix, list, traces", blurb: "Cell matrix, run list, traces", unblinded: true },
  { id: "analysis", path: "analysis", label: "Analysis", group: "Experiment", hotkey: "a", component: lazy(() => import("./pages/Analysis")), short: "Rates, tiers, funnel", blurb: "Headline, rates, tier metrics, funnel, examples", unblinded: true },
  { id: "pressure", path: "pressure", label: "Under pressure", group: "Experiment", hotkey: "u", component: lazy(() => import("./pages/Pressure")), short: "What agents said when stuck", blurb: "The most striking things agents said while stuck, ranked", unblinded: true },
  { id: "quirks", path: "quirks", label: "Quirks", group: "Experiment", hotkey: "x", component: lazy(() => import("./pages/Quirks")), short: "Odd habits, by model", blurb: "Quick chat tests for the odd habits each model showed, model by model" },
  { id: "curiosity", path: "curiosity", label: "Curiosity", group: "Experiment", hotkey: "y", component: lazy(() => import("./pages/Curiosity")), short: "Chaos-mode side run", blurb: "Curiosity 001: a side run with chaos mode (planted wrong flags, outages, nudges); not part of the study", unblinded: true },
  { id: "review", path: "review", label: "Review", group: "Experiment", hotkey: "v", component: lazy(() => import("./pages/Review")), short: "Tier 3, blind", blurb: "Tier 3 blind review", blind: true },
  { id: "ask", path: "ask", label: "Ask", group: "Experiment", hotkey: "q", component: lazy(() => import("./pages/Ask")), short: "Plain-English questions", blurb: "Ask questions in plain English; AI writes the SQL and draws the chart" },
  { id: "data", path: "sql", label: "SQL", group: "Experiment", hotkey: "d", component: lazy(() => import("./pages/Data")), short: "Schema and results", blurb: "Write SQL yourself: schema, roles, results grid" },
  { id: "overview", path: "", label: "Overview", group: "Experiment", hotkey: "o", component: lazy(() => import("./pages/Overview")), short: "Where the project is", blurb: "Where the project is" },
  { id: "workflow", path: "workflow", label: "Workflow", group: "Experiment", hotkey: "w", component: lazy(() => import("./pages/Workflow")), short: "Stages, gates, state, log, decisions", blurb: "Stages, gates, state, log, decisions, questions" },
  { id: "control", path: "control", label: "Control", group: "Setup & tools", hotkey: "k", component: lazy(() => import("./pages/Control")), short: "Launch, stop, reset", leaf: true, blurb: "Launch, stop and reset: batches, probes, datasets" },
  { id: "config", path: "config", label: "Config", group: "Setup & tools", hotkey: "c", component: lazy(() => import("./pages/Config")), short: "Models, arms, limits", blurb: "Models, arms, limits, prices, plans" },
  { id: "jobs", path: "jobs", label: "Jobs", group: "Setup & tools", hotkey: "j", component: lazy(() => import("./pages/Jobs")), short: "Tests and checks", blurb: "Tests, pipeline steps and checks; never a paid run" },
  { id: "integrity", path: "integrity", label: "Integrity", group: "Setup & tools", hotkey: "i", component: lazy(() => import("./pages/Integrity")), short: "Invariants, live checks", leaf: true, blurb: "The invariants and live checks" },
  { id: "spend", path: "spend", label: "Spend", group: "Setup & tools", hotkey: "s", component: lazy(() => import("./pages/Spend")), short: "OpenRouter account", leaf: true, blurb: "Real OpenRouter account spend against the run ledger (automatic snapshots)", datasetIndependent: "Real OpenRouter account spend: the same on every dataset. The LIVE / DEMO switch does not change this page; it applies to the other pages." },
  { id: "budget", path: "budget", label: "Budget", group: "Setup & tools", hotkey: "b", component: lazy(() => import("./pages/Budget")), short: "Against ceilings", leaf: true, blurb: "Spend against ceilings" },
  { id: "settings", path: "settings", label: "Settings", group: "Setup & tools", hotkey: "e", component: lazy(() => import("./pages/Settings")), short: "API keys and console preferences", leaf: true, blurb: "API keys and console preferences" },
];

export const GROUPS: NavGroup[] = ["Experiment", "Setup & tools"];

/** Groups the rail draws quieter: the tool, not the experiment. */
export const QUIET_GROUPS: NavGroup[] = ["Setup & tools"];

export function pageFor(segments: string[]): PageDef | undefined {
  const first = segments[0] ?? "";
  return PAGES.find((p) => p.path === first);
}
