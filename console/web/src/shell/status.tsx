/* What the status bar knows, as data: the same six facts drawn as the desktop status bar's cells,
   as the three tiles at the top of the phone's More sheet, and as the full list (with the captions a
   desktop reader gets from hover titles) in the phone's dataset menu. */

import type { ReactNode } from "react";
import { evalName } from "../lib/batchName";
import { fmtUsd } from "../lib/format";
import { DATASET_INFO, type Dataset } from "../lib/router";
import type { Status } from "../lib/types";
import { fmtSpend } from "../pages/shared";

export interface StatusCell {
  id: "clickhouse" | "dataset" | "stage" | "spend" | "tests" | "commit";
  /** The small uppercase label above the value. */
  label: string;
  value: ReactNode;
  /** One or two plain sentences: what a hover title says on desktop. */
  caption: string;
  /** Where a tap goes, if anywhere. */
  to?: string;
  /** Something is wrong: drawn in inverse ink. */
  bad?: boolean;
  ok?: boolean;
}

export function statusCells(status: Status, dataset: Dataset, blind: boolean): StatusCell[] {
  const { clickhouse: ch, project, git, tests, spend, data } = status;
  const stage = evalName(project.gate_id || "") ?? (project.gate_id || (project.version || "no stage").split(" ")[0] || "no stage");
  const gate = project.gate_progress;
  const spent = spend && !spend.unknown ? fmtSpend(spend.gate_spent_usd ?? spend.study_usd ?? spend.total_usd) : null;
  return [
    {
      id: "clickhouse",
      label: "ClickHouse",
      value: ch.reachable ? "up" : "unreachable",
      caption: ch.reachable ? `Version ${ch.version}. The database every run, label and audit row is read from.` : `${ch.error ?? "Not answering."} Start it with make ch-up.`,
      ok: ch.reachable,
      bad: !ch.reachable,
    },
    {
      id: "dataset",
      label: dataset === "smoke" ? "Self-test" : DATASET_INFO[dataset].label.charAt(0) + DATASET_INFO[dataset].label.slice(1).toLowerCase(),
      value: data ? `${data.runs.toLocaleString("en-US")} runs` : "no runs",
      caption: `${dataset === "demo" ? "Synthetic demonstration data" : dataset === "smoke" ? "Pipeline self-test data (a scripted mock model)" : "Real runs"}: databases ${status.dataset.prefix}raw, ${status.dataset.prefix}truth, ${status.dataset.prefix}blind.`,
    },
    {
      id: "stage",
      label: stage,
      value: gate ? `gate ${gate.ticked}/${gate.total}${gate.signed ? " signed" : ""}` : "no gate",
      caption: `${project.version || "No stage"}. STATE.md updated ${project.updated} by ${project.session}.`,
      to: `/workflow/gates/${project.gate_id || "s0"}`,
    },
    {
      id: "spend",
      label: "Spend",
      value: spent ? `${spent}${spend?.ceiling_usd !== null && spend?.ceiling_usd !== undefined ? ` / ${fmtUsd(spend.ceiling_usd, 0)}` : " spent"}` : "unknown",
      caption: blind || !spend || spend.unknown ? "Spend measured in this dataset against the current Eval ceiling." : `Measured in the ${DATASET_INFO[dataset].caption} dataset${spend.gate ? `, against the ${evalName(spend.gate) ?? spend.gate} ceiling` : ""}. Total in this dataset ${fmtSpend(spend.total_usd)}.`,
      to: "/budget",
    },
    {
      id: "tests",
      label: "Tests",
      value: tests.known ? (tests.passed ? "passed" : tests.status === "cancelled" ? "cancelled" : "FAILED") : "not run",
      caption: tests.known ? `Last test job run from the console (${tests.scope}): ${tests.summary}` : `${tests.reason ?? "No test job has been run from the console"}. Run one from Jobs.`,
      to: tests.known && tests.job_id ? `/jobs/${tests.job_id}` : "/jobs",
      bad: tests.known && !tests.passed && tests.status !== "cancelled",
    },
    {
      id: "commit",
      label: "Commit",
      value: `${git.short ?? "no git"}${git.dirty ? ` +${git.dirty_files}` : ""}`,
      caption: git.commit ? `${git.subject ?? ""} (${git.branch ?? "detached"})${git.dirty ? `; ${git.dirty_files} files changed since` : ""}.` : "Not a git checkout.",
    },
  ];
}
