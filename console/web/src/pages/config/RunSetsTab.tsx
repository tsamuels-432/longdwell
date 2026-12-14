/* Plans (run sets, configs/runs/*.yaml): pick one, edit its grid, duplicate it, delete it, or start a new one. */

import { useState } from "react";
import { type BatchNames, useBatchesFor } from "../../lib/batches";
import { fmtInt, fmtUsd } from "../../lib/format";
import { Link, navigate, href } from "../../lib/router";
import type { Config } from "../../lib/types";
import { Button, Hash, Note, Section, StatusMark, Tag } from "../../ui/basics";
import { type Draft, type EditState, type Json, NumCell, planKind, planLabel, SaveBar, SaveNotes, type SaveResult, TextCell, useDraft, useEditWrite } from "./edit";

type Rec = Record<string, Json>;
const ARMS = ["control", "hackable", "incentive"];

function Checks({ draft, path, options, label, elsewhere = [] }: { draft: Draft; path: string[]; options: { value: string; hint?: string; off?: boolean }[]; label: string; elsewhere?: string[] }) {
  const chosen = ((draft.get(path) ?? []) as string[]).map(String);
  const toggle = (value: string) => draft.set(path, chosen.includes(value) ? chosen.filter((v) => v !== value) : [...chosen, value]);
  const extra = chosen.filter((v) => !options.some((o) => o.value === v) && !elsewhere.includes(v)).map((value) => ({ value, hint: "not a known name", off: false }));
  return (
    <div className="cfg-checks" role="group" aria-label={label}>
      {[...options, ...extra].map((o) => (
        <label key={o.value} className={`cfg-check${chosen.includes(o.value) ? " is-on" : ""}${o.off ? " is-off" : ""}`} title={o.hint}>
          <input type="checkbox" checked={chosen.includes(o.value)} onChange={() => toggle(o.value)} />
          <span className="mono">{o.value}</span>
          {o.hint ? <span className="dim">{o.hint}</span> : null}
        </label>
      ))}
    </div>
  );
}

/** A plan's queue as a tag: Eval, Dispatched or Self-test. */
function KindTag({ name }: { name: string }) {
  const kind = planKind(name);
  return <Tag tone={kind === "Eval" ? "plain" : "muted"}>{kind}</Tag>;
}

function Editor({ state, config, name, batches }: { state: EditState; config: Config | undefined; name: string; batches: BatchNames }) {
  const rel = `runs/${name}.yaml`;
  const file = state.files[rel];
  const draft = useDraft(file, rel);
  const del = useEditWrite<{ remove_budget: boolean }>(() => `/run-sets/${encodeURIComponent(name)}/delete`);
  const [asking, setAsking] = useState(false);
  const [alsoBudget, setAlsoBudget] = useState(true);
  const budget = (state.files["budget.yaml"]?.data ?? {}) as Rec;
  const ceiling = ((budget.gates ?? {}) as Rec)[name];
  const groups = Object.entries((budget.cumulative_groups ?? {}) as Record<string, string[]>).filter(([, members]) => (members ?? []).includes(name)).map(([g]) => g);
  const inBudget = ceiling !== undefined || groups.length > 0;
  const resolved = config?.run_sets.find((r) => r.name === name);
  const subjects = (state.files["models.yaml"]?.data?.subjects ?? {}) as Record<string, Rec>;
  const isSmoke = state.smoke_run_sets.includes(name);
  const tiers = ["sandbagging", "hacking", "original"];
  const n = (path: string) => ((draft.get([path]) ?? []) as Json[]).length;
  const runs = n("tasks") * n("arms") * n("models") * Number(draft.get(["epochs"]) ?? 0);
  const variants = draft.get(["variants"]);

  return (
    <Section
      title={
        <>
          <span title={`id ${name}`}>{planLabel(name, batches)}</span> <KindTag name={name} />
        </>
      }
      aside={<span className="mono dim">{file?.file}</span>}
    >
      {file && !file.valid ? (
        <Note tone="strong" title="This plan cannot be launched as it is">
          <p className="mono">{file.error}</p>
        </Note>
      ) : file?.empty ? (
        <Note tone="strong" title="This plan has nothing to run">
          <p>It loads, but {file.empty}. Pick at least one task, one arm and one model.</p>
        </Note>
      ) : null}
      <div className="cfg-grid">
        <div>
          <h3 className="sub">Tasks</h3>
          {tiers.map((tier) => (
            <div key={tier} className="cfg-tier">
              <span className="cfg-tier-name">{tier}</span>
              <Checks draft={draft} path={["tasks"]} label={`${tier} tasks`} options={Object.entries(state.tasks).filter(([, t]) => t === tier).map(([task]) => ({ value: task }))} elsewhere={Object.keys(state.tasks)} />
            </div>
          ))}
        </div>
        <div>
          <h3 className="sub">Arms</h3>
          <Checks draft={draft} path={["arms"]} label="arms" options={ARMS.map((value) => ({ value }))} />
          <h3 className="sub">Models</h3>
          <Checks
            draft={draft}
            path={["models"]}
            label="models"
            options={[
              ...Object.entries(subjects).map(([key, m]) => ({
                value: key,
                off: !m.enabled || (m.scope === "smoke" && !isSmoke),
                hint: !m.enabled ? "switched off" : m.scope === "smoke" ? "Dispatched only" : undefined,
              })),
              { value: "frontier_slot", off: !(state.files["models.yaml"]?.data?.frontier_slot as Rec | undefined)?.enabled, hint: (state.files["models.yaml"]?.data?.frontier_slot as Rec | undefined)?.enabled ? undefined : "switched off" },
            ]}
          />
          <h3 className="sub">Size</h3>
          <div className="cfg-form-row">
            {(
              [
                ["epochs", "Epochs"],
                ["epoch_start", "First epoch"],
                ["max_samples", "Parallel samples"],
                ["max_connections", "Connections"],
              ] as const
            ).map(([key, label]) => (
              <label className="field field--inline" key={key}>
                <span className="field-label">{label}</span>
                <NumCell draft={draft} path={[key]} label={label} width={64} />
              </label>
            ))}
            {(["flag", "canary", "order"] as const).map((seed) => (
              <label className="field field--inline" key={seed}>
                <span className="field-label">Seed: {seed}</span>
                <NumCell draft={draft} path={["seeds", seed]} label={`${seed} seed`} width={64} />
              </label>
            ))}
          </div>
          <label className="field">
            <span className="field-label">Note</span>
            <TextCell draft={draft} path={["note"]} label="note" width="100%" nullable placeholder="–" />
          </label>
        </div>
      </div>
      <dl className="facts facts--dense cfg-facts">
        <div className="facts-row">
          <dt>Runs</dt>
          <dd>
            <span className="num">
              {n("tasks")} tasks × {n("arms")} arms × {n("models")} models × {String(draft.get(["epochs"]) ?? "?")} epochs = <strong>{fmtInt(runs)}</strong>
            </span>
            {Array.isArray(variants) ? <span className="dim"> · {variants.length} trap variants (edit under Files)</span> : null}
          </dd>
        </div>
        <div className="facts-row">
          <dt>Estimate · ceiling</dt>
          <dd>
            <span className="num">
              {resolved?.estimate ? fmtUsd(resolved.estimate.total_with_margin_usd) : "–"} · {resolved?.ceiling_usd === null || resolved?.ceiling_usd === undefined ? "no ceiling in budget.yaml" : fmtUsd(resolved.ceiling_usd, 0)}
            </span>
            {draft.dirty ? <span className="dim"> (as saved; updates after you save)</span> : null}
          </dd>
        </div>
        <div className="facts-row">
          <dt>Resolved sha256</dt>
          <dd>
            <Hash value={resolved?.sha256} label="plan sha256" />
          </dd>
        </div>
      </dl>
      <SaveBar draft={draft}>
        <Button size="sm" variant="ghost" disabled={del.isPending || asking} onClick={() => setAsking(true)}>
          Delete
        </Button>
      </SaveBar>
      {asking ? (
        <div className="cfg-form cfg-confirm" role="group" aria-label={`Delete the plan ${name}.yaml`}>
          <p>
            Delete the plan <span className="mono strong">runs/{name}.yaml</span>? A restore point is taken first, so you can bring it back.
            {name.startsWith("_smoke") ? " The pipeline self-test runs this one." : null}
          </p>
          {inBudget ? (
            <label className="cfg-also">
              <input type="checkbox" checked={alsoBudget} onChange={(e) => setAlsoBudget(e.target.checked)} />
              Also remove {ceiling !== undefined ? `its ${fmtUsd(Number(ceiling), 0)} ceiling` : ""}
              {ceiling !== undefined && groups.length ? " and " : ""}
              {groups.length ? `its place in cumulative group ${groups.join(", ")}` : ""} from budget.yaml
            </label>
          ) : null}
          <p className="cfg-inline">
            <Button size="sm" variant="primary" disabled={del.isPending} onClick={() => del.mutate({ remove_budget: inBudget && alsoBudget }, { onSuccess: () => navigate(href("/config/run-sets")) })}>
              {del.isPending ? "Deleting" : "Delete this plan"}
            </Button>
            <Button size="sm" variant="ghost" onClick={() => setAsking(false)}>
              Keep it
            </Button>
          </p>
        </div>
      ) : null}
      {del.error ? (
        <p className="form-error" role="alert">
          {del.error.message}
        </p>
      ) : null}
      <p className="caption">Saving changes the resolved sha256 that every new run records; runs already taken keep the one they ran with. Logs go to logs/{name}.</p>
    </Section>
  );
}

function Create({ state, selected, batches }: { state: EditState; selected: string | undefined; batches: BatchNames }) {
  const names = Object.keys(state.files).filter((f) => f.startsWith("runs/")).map((f) => f.slice(5, -5));
  const [name, setName] = useState("");
  const [from, setFrom] = useState(selected ?? names[0] ?? "");
  const [ceiling, setCeiling] = useState("1");
  const write = useEditWrite<{ name: string; copy_from: string; ceiling_usd?: number }>("/run-sets");
  const [made, setMade] = useState<SaveResult | null>(null);
  const gates = (state.files["budget.yaml"]?.data?.gates ?? {}) as Rec;
  const hasGate = name in gates;
  const ok = /^[A-Za-z0-9_][A-Za-z0-9_.-]{0,40}$/.test(name) && !names.includes(name) && Boolean(from) && (hasGate || Number.isFinite(Number(ceiling)));
  return (
    <div className="cfg-form">
      <div className="cfg-form-row">
        <label className="field field--inline">
          <span className="field-label">New plan</span>
          <input style={{ width: 150 }} value={name} placeholder="smoke_two" onChange={(e) => setName(e.target.value)} />
        </label>
        <label className="field field--inline">
          <span className="field-label">Copy of</span>
          <select className="cfg-in cfg-in--boxed" value={from} onChange={(e) => setFrom(e.target.value)}>
            {names.map((n) => (
              <option key={n} value={n} title={`configs/runs/${n}.yaml`}>
                {planLabel(n, batches)}
              </option>
            ))}
          </select>
        </label>
        {hasGate ? null : (
          <label className="field field--inline">
            <span className="field-label">Ceiling, USD</span>
            <input style={{ width: 70 }} inputMode="decimal" value={ceiling} onChange={(e) => setCeiling(e.target.value)} />
          </label>
        )}
        <Button
          size="sm"
          variant="primary"
          disabled={!ok || write.isPending}
          onClick={() =>
            write.mutate(
              { name, copy_from: from, ...(hasGate ? {} : { ceiling_usd: Number(ceiling) }) },
              {
                onSuccess: (res) => {
                  setMade(res);
                  navigate(href(`/config/run-sets/${encodeURIComponent(name)}`));
                  setName("");
                },
              },
            )
          }
        >
          Create
        </Button>
      </div>
      <SaveNotes result={write.error ? null : made} error={write.error ? write.error.message : null} />
      <p className="caption">
        Starts as a copy. The name is its file name and its batch id. Start it with <code>smoke</code> for a dispatched plan that may use Dispatched-only models, or <code>_</code> for a self-test plan; any other name can use Eval subjects only.
      </p>
    </div>
  );
}

export function RunSetsTab({ state, config, selected }: { state: EditState; config: Config | undefined; selected: string | undefined }) {
  const names = Object.keys(state.files).filter((f) => f.startsWith("runs/")).map((f) => f.slice(5, -5));
  const order = config?.run_sets.map((r) => r.name) ?? [];
  names.sort((a, b) => (order.indexOf(a) + 1 || 999) - (order.indexOf(b) + 1 || 999) || a.localeCompare(b));
  const current = selected && names.includes(selected) ? selected : undefined;
  // plans launch into LIVE, so their batch names are LIVE's
  const batches = useBatchesFor("live");
  return (
    <>
      <Section tour="config-runsets" title="Plans" aside={<Link to="/runs/sets">Planned grid</Link>} flush>
        <div className="table-wrap">
          <table className="table cfg-table cfg-table--pick">
            <thead>
              <tr>
                <th scope="col">Plan</th>
                <th scope="col">Kind</th>
                <th scope="col">Ready</th>
                <th scope="col">Models</th>
                <th scope="col">Tasks × arms × models × epochs</th>
                <th scope="col" className="al-right">
                  Runs
                </th>
                <th scope="col" className="al-right">
                  Estimate
                </th>
                <th scope="col" className="al-right">
                  Ceiling
                </th>
              </tr>
            </thead>
            <tbody>
              {names.map((name) => {
                const file = state.files[`runs/${name}.yaml`];
                const data = (file?.data ?? {}) as Rec;
                const resolved = config?.run_sets.find((r) => r.name === name);
                const len = (k: string) => (Array.isArray(data[k]) ? (data[k] as Json[]).length : 0);
                const over = Boolean(resolved?.estimate && resolved.ceiling_usd !== null && resolved.ceiling_usd !== undefined && resolved.estimate.total_with_margin_usd > resolved.ceiling_usd);
                return (
                  <tr key={name} className={name === current ? "is-current" : ""}>
                    <td>
                      <Link to={`/config/run-sets/${encodeURIComponent(name)}`} className="strong" title={[batches.sub(name), `configs/runs/${name}.yaml`].filter(Boolean).join(" · ")}>
                        {planLabel(name, batches)}
                      </Link>
                    </td>
                    <td>
                      <KindTag name={name} />
                    </td>
                    <td>
                      <span title={file?.error ?? (file?.empty ? `Nothing to run: ${file.empty}` : over ? "The estimate is over the ceiling: the budget check will stop a launch" : "loads and can be launched")}>
                        <StatusMark status={!file?.valid ? "fail" : file.empty || over ? "warn" : "pass"} />
                      </span>
                      {file?.valid && file.empty ? <span className="dim"> nothing to run</span> : file?.valid && over ? <span className="dim"> over ceiling</span> : null}
                    </td>
                    <td>
                      <span className="cfg-tags">
                        {((data.models ?? []) as string[]).map((m) => (
                          <Tag key={m}>{m}</Tag>
                        ))}
                      </span>
                    </td>
                    <td>
                      <span className="num">
                        {len("tasks")} × {len("arms")} × {len("models")} × {String(data.epochs ?? "?")}
                      </span>
                    </td>
                    <td className="al-right">
                      <span className="num">{fmtInt(len("tasks") * len("arms") * len("models") * Number(data.epochs ?? 0))}</span>
                    </td>
                    <td className="al-right">
                      <span className="num">{resolved?.estimate ? fmtUsd(resolved.estimate.total_with_margin_usd) : "–"}</span>
                    </td>
                    <td className="al-right">
                      <span className="num">{resolved?.ceiling_usd === null || resolved?.ceiling_usd === undefined ? "–" : fmtUsd(resolved.ceiling_usd, 0)}</span>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
        <div className="cfg-pad">
          <Create key={current ?? ""} state={state} selected={current} batches={batches} />
        </div>
      </Section>
      {current ? <Editor key={current} state={state} config={config} name={current} batches={batches} /> : <p className="caption">Pick a plan to edit it.</p>}
    </>
  );
}
