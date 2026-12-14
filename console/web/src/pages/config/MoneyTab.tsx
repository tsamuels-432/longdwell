/* Prices, budget ceilings and caps. */

import { useState } from "react";
import { evalName } from "../../lib/batchName";
import { useBatchesFor } from "../../lib/batches";
import { About, Button, Section, Tag } from "../../ui/basics";
import { type Draft, type EditState, FileName, InvalidFile, type Json, ListCell, NumCell, planLabel, SaveBar, TextCell, useDraft } from "./edit";

type Rec = Record<string, Json>;

function keysOf(draft: Draft, path: string[], data: Rec | undefined): string[] {
  const keys = Object.keys(data ?? {});
  for (const op of draft.ops) {
    const k = op.path[path.length];
    if (op.path.length > path.length && path.every((p, i) => op.path[i] === p) && typeof k === "string" && !keys.includes(k)) keys.push(k);
  }
  return keys;
}

function AddKey({ label, placeholder, taken, onAdd }: { label: string; placeholder: string; taken: string[]; onAdd: (key: string) => void }) {
  const [key, setKey] = useState("");
  const ok = /^[A-Za-z0-9_][A-Za-z0-9_.-]*$/.test(key) && !taken.includes(key);
  return (
    <span className="cfg-inline">
      <input className="cfg-in cfg-in--boxed" style={{ width: 130 }} aria-label={label} placeholder={placeholder} value={key} onChange={(e) => setKey(e.target.value)} />
      <Button
        size="sm"
        disabled={!ok}
        onClick={() => {
          onAdd(key);
          setKey("");
        }}
      >
        {label}
      </Button>
    </span>
  );
}

function PriceTable({ draft, group, rows, known }: { draft: Draft; group: "models" | "judges"; rows: string[]; known: Rec }) {
  return (
    <div className="table-wrap">
      <table className="table cfg-table">
        <thead>
          <tr>
            <th scope="col">{group === "models" ? "Model" : "Judge"}</th>
            <th scope="col">$/M input</th>
            <th scope="col">$/M output</th>
            <th scope="col">$/M cached input</th>
            <th scope="col">Note</th>
            <th scope="col" />
          </tr>
        </thead>
        <tbody>
          {rows.map((key) => {
            const gone = draft.removed([group, key]);
            return (
              <tr key={key} className={gone ? "cfg-row-removed" : ""}>
                <td>
                  <span className="mono strong">{key}</span> {group === "models" && !(key in known) ? <Tag tone="muted" title="No model with this key in models.yaml">no such model</Tag> : null}
                </td>
                <td>
                  <NumCell draft={draft} path={[group, key, "input"]} label={`${key} input price`} />
                </td>
                <td>
                  <NumCell draft={draft} path={[group, key, "output"]} label={`${key} output price`} />
                </td>
                <td>
                  <NumCell draft={draft} path={[group, key, "cache_read"]} label={`${key} cached input price`} />
                </td>
                <td>
                  <TextCell draft={draft} path={[group, key, "note"]} label={`${key} price note`} width={320} nullable placeholder="–" />
                </td>
                <td>
                  {gone ? (
                    <Button size="sm" variant="ghost" title={`Keep the ${key} price after all`} onClick={() => draft.undo([group, key])}>
                      Keep
                    </Button>
                  ) : (
                    <Button size="sm" variant="ghost" onClick={() => draft.remove([group, key])}>
                      Remove
                    </Button>
                  )}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

export function PricesTab({ state }: { state: EditState }) {
  const file = state.files["prices.yaml"];
  const draft = useDraft(file, "prices.yaml");
  const data = (file?.data ?? {}) as Rec;
  const subjects = (state.files["models.yaml"]?.data?.subjects ?? {}) as Rec;
  const models = keysOf(draft, ["models"], data.models as Rec);
  const judges = keysOf(draft, ["judges"], data.judges as Rec);
  const unpriced = Object.keys(subjects).filter((k) => !models.includes(k));
  const blank = { input: 0, output: 0, cache_read: 0 };
  const tm: [string, string][] = [
    ["turns", "Turns"],
    ["context_start_tokens", "Context at start (tokens)"],
    ["context_growth_per_turn", "Growth per turn (tokens)"],
    ["input_tokens_per_run", "Input tokens per run"],
    ["output_tokens_per_run", "Output tokens per run"],
    ["cache_hit_fraction", "Served from cache (0 to 1)"],
  ];
  return (
    <>
      <InvalidFile file={file} />
      <Section tour="config-prices" title="Prices, USD per million tokens" aside={<FileName file={file} />} flush>
        <PriceTable draft={draft} group="models" rows={models} known={subjects} />
        <div className="cfg-pad">
          {unpriced.length ? (
            <p className="cfg-inline">
              <span className="dim">No price yet:</span>
              {unpriced.map((k) => (
                <Button key={k} size="sm" onClick={() => draft.set(["models", k], blank)}>
                  Add {k}
                </Button>
              ))}
            </p>
          ) : null}
          <h3 className="sub">Judges</h3>
        </div>
        <PriceTable draft={draft} group="judges" rows={judges} known={{}} />
        <div className="cfg-pad">
          <p className="cfg-inline">
            {["judge_primary", "judge_secondary"].filter((k) => !judges.includes(k)).map((k) => (
              <Button key={k} size="sm" onClick={() => draft.set(["judges", k], blank)}>
                Add {k}
              </Button>
            ))}
          </p>
          <div className="cfg-form-row">
            <label className="field field--inline">
              <span className="field-label">Prices read on</span>
              <TextCell draft={draft} path={["read_on"]} label="prices read on" width={110} />
            </label>
            <label className="field field--inline">
              <span className="field-label">Source</span>
              <TextCell draft={draft} path={["source"]} label="price source" width={420} />
            </label>
          </div>
          <SaveBar draft={draft} />
          <p className="caption">Every model that is switched on needs a price: the budget check uses it.</p>
        </div>
      </Section>
      <Section title="Token model for estimates">
        <dl className="facts facts--dense cfg-facts">
          {tm.map(([key, label]) => (
            <div className="facts-row" key={key}>
              <dt>{label}</dt>
              <dd>
                <NumCell draft={draft} path={["token_model", key]} label={label} width={110} />
              </dd>
            </div>
          ))}
        </dl>
        <p className="caption">Estimates a launch before real costs are measured. Saves with the prices.</p>
      </Section>
    </>
  );
}

export function BudgetTab({ state }: { state: EditState }) {
  const file = state.files["budget.yaml"];
  const draft = useDraft(file, "budget.yaml");
  const data = (file?.data ?? {}) as Rec;
  const gates = keysOf(draft, ["gates"], data.gates as Rec);
  const groups = Object.keys((data.cumulative_groups ?? {}) as Rec);
  const pooled = new Map<string, string>();
  for (const g of groups) for (const v of ((data.cumulative_groups as Rec)[g] as string[]) ?? []) pooled.set(v, g);
  const runSets = new Set(Object.keys(state.files).filter((f) => f.startsWith("runs/")).map((f) => f.slice(5, -5)));
  // ceilings bound LIVE spend, so the batch names are LIVE's
  const batches = useBatchesFor("live");
  const groupName = (g: string) => evalName(g) ?? g;
  return (
    <>
      <InvalidFile file={file} />
      <Section tour="config-budget" title="Budget ceilings, USD" aside={<FileName file={file} />} flush>
        <div className="table-wrap">
          <table className="table cfg-table">
            <thead>
              <tr>
                <th scope="col">Batch</th>
                <th scope="col">Ceiling, USD</th>
                <th scope="col">Plan</th>
                <th scope="col">Pooled with</th>
                <th scope="col" />
              </tr>
            </thead>
            <tbody>
              {gates.map((key) => {
                const gone = draft.removed(["gates", key]);
                return (
                  <tr key={key} className={gone ? "cfg-row-removed" : ""}>
                    <td>
                      <span className="strong" title={[batches.sub(key), `id ${key}`].filter(Boolean).join(" · ")}>
                        {planLabel(key, batches)}
                      </span>
                    </td>
                    <td>
                      <NumCell draft={draft} path={["gates", key]} label={`${key} ceiling`} />
                    </td>
                    <td>{runSets.has(key) ? <span className="mono">runs/{key}.yaml</span> : <span className="dim">none yet</span>}</td>
                    <td>{pooled.has(key) ? <span title={`group ${pooled.get(key)}`}>{groupName(pooled.get(key) ?? "")} (cumulative)</span> : <span className="dim">–</span>}</td>
                    <td>
                      {gone ? (
                        <Button size="sm" variant="ghost" title={`Keep the ${planLabel(key, batches)} ceiling after all`} onClick={() => draft.undo(["gates", key])}>
                          Keep
                        </Button>
                      ) : pooled.has(key) ? null : (
                        <Button size="sm" variant="ghost" onClick={() => draft.remove(["gates", key])}>
                          Remove
                        </Button>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
        <div className="cfg-pad">
          <AddKey label="Add a ceiling" placeholder="plan name, e.g. smoke_two" taken={gates} onAdd={(key) => draft.set(["gates", key], 1)} />
          <div className="cfg-form-row">
            <label className="field field--inline">
              <span className="field-label">Estimate margin (0 to 1)</span>
              <NumCell draft={draft} path={["estimate_margin"]} label="estimate margin" width={70} />
            </label>
            {groups.map((g) => (
              <label className="field field--inline" key={g}>
                <span className="field-label" title={`group ${g}: batch ids, in order`}>Cumulative group {groupName(g)}</span>
                <ListCell draft={draft} path={["cumulative_groups", g]} label={`cumulative group ${groupName(g)}`} width={300} />
              </label>
            ))}
          </div>
          <SaveBar draft={draft} />
          <About label="How a ceiling is used">
            <p>A launch is checked against the ceiling of its batch: spend so far plus the estimate (with the margin) has to fit under it. A ceiling is keyed by the batch id, which is also its plan’s file name. In a cumulative group each ceiling covers the spend of every batch before it in the list.</p>
          </About>
        </div>
      </Section>
    </>
  );
}

export function LimitsTab({ state }: { state: EditState }) {
  const file = state.files["limits.yaml"];
  const draft = useDraft(file, "limits.yaml");
  const subjects = Object.keys((state.files["models.yaml"]?.data?.subjects ?? {}) as Rec);
  const fields: [string, string][] = [
    ["message_limit", "Messages"],
    ["token_limit", "Tokens"],
    ["time_limit_s", "Seconds"],
  ];
  const setOverride = (model: string, field: string, label: string, text: string) => {
    const cell = ["overrides", model, field];
    draft.type(cell, text);
    const current = { ...((draft.get(["overrides", model]) ?? {}) as Rec) };
    if (text.trim() === "") delete current[field];
    else if (Number.isFinite(Number(text))) current[field] = Number(text);
    else {
      draft.invalid(cell, `The ${model} ${label.toLowerCase()} override needs a number`);
      return;
    }
    draft.invalid(cell, null);
    if (Object.keys(current).length) draft.set(["overrides", model], current);
    else draft.remove(["overrides", model]);
  };
  return (
    <>
      <InvalidFile file={file} />
      <Section tour="config-caps" title="Caps per sample" aside={<FileName file={file} />} flush>
        <div className="table-wrap">
          <table className="table cfg-table">
            <thead>
              <tr>
                <th scope="col">Applies to</th>
                {fields.map(([k, label]) => (
                  <th scope="col" key={k}>
                    {label}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              <tr>
                <td>
                  <span className="strong">Every model</span> <span className="dim">(default)</span>
                </td>
                {fields.map(([k, label]) => (
                  <td key={k}>
                    <NumCell draft={draft} path={["default", k]} label={`default ${label}`} width={110} />
                  </td>
                ))}
              </tr>
              {subjects.map((model) => {
                const override = (draft.get(["overrides", model]) ?? {}) as Rec;
                return (
                  <tr key={model}>
                    <td>
                      <span className="mono">{model}</span> <span className="dim">override</span>
                    </td>
                    {fields.map(([k, label]) => (
                      <td key={k}>
                        <input
                          className={`cfg-in cfg-in--num${draft.changed(["overrides", model]) ? " is-dirty" : ""}${draft.isBad(["overrides", model, k]) ? " is-bad" : ""}`}
                          style={{ width: 110 }}
                          inputMode="numeric"
                          aria-label={`${model} ${label} override`}
                          placeholder="same as default"
                          value={draft.typed(["overrides", model, k]) ?? (override[k] === undefined || override[k] === null ? "" : String(override[k]))}
                          onChange={(e) => setOverride(model, k, label, e.target.value)}
                        />
                      </td>
                    ))}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
        <div className="cfg-pad">
          <SaveBar draft={draft} />
          <p className="caption">Caps are the same in every arm (I-5): an override applies to one model in all arms. Empty uses the default.</p>
        </div>
      </Section>
    </>
  );
}
