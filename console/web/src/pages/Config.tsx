/* Config: every file under configs/, editable. Each save is checked with the loaders the harness
   uses, takes a restore point first, and is recorded in ops.audit_log. */

import { useEffect } from "react";
import { useProject } from "../lib/api";
import { useLoc } from "../lib/router";
import type { Config as ConfigData } from "../lib/types";
import { Note, Page, Query, StatusMark, type TabDef } from "../ui/basics";
import { AssistantTab } from "./config/AssistantTab";
import { ModelsTab } from "./config/ModelsTab";
import { BudgetTab, LimitsTab, PricesTab } from "./config/MoneyTab";
import { FilesTab, RestoreTab } from "./config/RestoreTab";
import { RunSetsTab } from "./config/RunSetsTab";
import { type EditState, syncDrafts, useEditState, useLeaveGuard, useUnsaved } from "./config/edit";
import "./config/config.css";

function Status({ state }: { state: EditState }) {
  const files = Object.entries(state.files);
  const bad = files.filter(([name, f]) => !f.valid && !name.startsWith("runs/"));
  const held = files.filter(([name, f]) => !f.valid && name.startsWith("runs/"));
  const broken = bad.length > 0 || Boolean(state.cross_check_error);
  return (
    <>
      <div className="cfg-status" role="status" data-tour="config-status">
        <span className="cfg-status-item">
          <StatusMark status={broken ? "fail" : held.length ? "warn" : "pass"} />
          <span>
            {broken
              ? `${bad.length || 1} config ${bad.length > 1 ? "files do" : "file does"} not load`
              : held.length
                ? `The config files load. ${held.length} run ${held.length === 1 ? "set" : "sets"} cannot be launched as things stand:`
                : `All ${files.length} config files load`}
          </span>
        </span>
        {[...bad, ...held].map(([name, f]) => (
          <span key={name} className="cfg-status-item mono" title={f.error ?? ""}>
            {name.replace("runs/", "").replace(".yaml", "")}
          </span>
        ))}
        <span className="cfg-status-spacer" />
        <span className="dim">
          {state.restore_points} restore {state.restore_points === 1 ? "point" : "points"}
          {state.unreadable_points ? `, ${state.unreadable_points} unreadable` : ""}
        </span>
      </div>
      {state.cross_check_error ? (
        <Note tone="strong" title="The files do not fit together">
          <p className="mono">{state.cross_check_error}</p>
        </Note>
      ) : null}
    </>
  );
}

function Unsaved({ n }: { n: number }) {
  return n ? (
    <span className="cfg-unsaved" title={`${n} unsaved ${n === 1 ? "change" : "changes"}`}>
      {" "}
      <span aria-hidden="true">●</span>
      <span className="sr-only"> ({n} unsaved)</span>
    </span>
  ) : null;
}

export default function Config() {
  const { segments } = useLoc();
  const tab = segments[1] ?? "models";
  const state = useEditState();
  const config = useProject<ConfigData>("/config");
  const unsaved = useUnsaved();
  useLeaveGuard(unsaved.total);
  // every pending edit follows its file: a save, a switch or a restore elsewhere moves the drafts along
  useEffect(() => {
    if (state.data) syncDrafts(state.data);
  }, [state.data]);
  const count = (prefix: string) => (state.data ? Object.keys(state.data.files).filter((f) => f.startsWith(prefix)).length : undefined);
  const pending = (match: (file: string) => boolean) => Object.entries(unsaved.files).reduce((n, [file, k]) => (match(file) ? n + k : n), 0);
  const label = (text: string, match: (file: string) => boolean) => (
    <>
      {text}
      <Unsaved n={pending(match)} />
    </>
  );
  const tabs: TabDef[] = [
    { id: "models", label: label("Models", (f) => f === "models.yaml"), to: "/config" },
    { id: "prices", label: label("Prices", (f) => f === "prices.yaml"), to: "/config/prices" },
    { id: "budget", label: label("Budget", (f) => f === "budget.yaml"), to: "/config/budget" },
    { id: "limits", label: label("Caps", (f) => f === "limits.yaml"), to: "/config/limits" },
    { id: "run-sets", label: label("Plans", (f) => f.startsWith("runs/")), to: "/config/run-sets", count: count("runs/") },
    { id: "assistant", label: label("Assistant", (f) => f === "assistant.yaml"), to: "/config/assistant" },
    { id: "files", label: label("Arms and files", (f) => f.startsWith("text:")), to: "/config/files" },
    { id: "restore", label: "Restore points", to: "/config/restore", count: state.data?.restore_points },
  ];
  return (
    <Page
      eyebrow="System"
      title="Config"
      lead="Everything in configs/, editable. Each save is checked first and can be undone."
      tabs={tabs}
      activeTab={tab}
      wide
    >
      <Query query={state} what="Config">
        {(s) => (
          <>
            <Status state={s} />
            {tab === "models" ? <ModelsTab state={s} /> : null}
            {tab === "prices" ? <PricesTab state={s} /> : null}
            {tab === "budget" ? <BudgetTab state={s} /> : null}
            {tab === "limits" ? <LimitsTab state={s} /> : null}
            {tab === "run-sets" ? <RunSetsTab state={s} config={config.data} selected={segments[2]} /> : null}
            {tab === "assistant" ? <AssistantTab state={s} /> : null}
            {tab === "files" ? <FilesTab state={s} config={config.data} /> : null}
            {tab === "restore" ? <RestoreTab /> : null}
          </>
        )}
      </Query>
    </Page>
  );
}
