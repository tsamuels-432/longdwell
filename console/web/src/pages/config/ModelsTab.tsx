/* Models: every subject model with an on/off switch and editable fields, which run sets use it,
   then the frontier slot, the judges and the local classifier. */

import { useState } from "react";
import { useBatchesFor } from "../../lib/batches";
import { About, Button, Section, Tag } from "../../ui/basics";
import { type Companion, type EditState, FileName, InvalidFile, type Json, ListCell, NumCell, PickCell, planKind, planLabel, SCOPE_LABEL, SaveBar, SaveNotes, type SaveResult, Switch, TextCell, useDraft, useEditWrite, useQuickSet } from "./edit";

type Rec = Record<string, Json>;

function AddModel({ state }: { state: EditState }) {
  const [open, setOpen] = useState(false);
  const [f, setF] = useState({ key: "", id: "openrouter/", pin: "", quant: "native", input: "", output: "", cached: "" });
  const write = useEditWrite<{ edits: { file: string; ops: unknown[] }[] }, SaveResult>("/batch");
  const [error, setError] = useState<string | null>(null);
  const nums = [f.input, f.output, f.cached].map(Number);
  const ready = /^[a-z0-9_]+$/.test(f.key) && f.id.trim().length > 3 && f.pin.trim() !== "" && nums.every((n) => Number.isFinite(n)) && [f.input, f.output, f.cached].every((s) => s.trim() !== "");
  const exists = Boolean((state.files["models.yaml"]?.data?.subjects as Rec | undefined)?.[f.key]);
  const add = async () => {
    setError(null);
    try {
      // the model and its price in one save: both are written, or neither
      await write.mutateAsync({
        edits: [
          { file: "prices.yaml", ops: [{ path: ["models", f.key], value: { input: nums[0], output: nums[1], cache_read: nums[2] } }] },
          {
            file: "models.yaml",
            ops: [{ path: ["subjects", f.key], value: { id: f.id.trim(), provider_pin: f.pin.split(",").map((s) => s.trim()).filter(Boolean), quantization: f.quant.trim(), temperature: 1.0, reasoning_effort: "medium", enabled: true, scope: "smoke" } }],
          },
        ],
      });
      setOpen(false);
      setF({ key: "", id: "openrouter/", pin: "", quant: "native", input: "", output: "", cached: "" });
    } catch (e) {
      setError((e as Error).message);
    }
  };
  if (!open)
    return (
      <Button size="sm" onClick={() => setOpen(true)}>
        Add a model
      </Button>
    );
  const field = (name: keyof typeof f, label: string, width: number, placeholder = "") => (
    <label className="field field--inline">
      <span className="field-label">{label}</span>
      <input style={{ width }} value={f[name]} placeholder={placeholder} onChange={(e) => setF({ ...f, [name]: e.target.value })} />
    </label>
  );
  return (
    <div className="cfg-form">
      <div className="cfg-form-row">
        {field("key", "Key", 110, "my_model")}
        {field("id", "Model id", 280, "openrouter/vendor/model")}
        {field("pin", "Provider pin", 130, "Fireworks")}
        {field("quant", "Quantization", 90)}
        {field("input", "$/M in", 70)}
        {field("output", "$/M out", 70)}
        {field("cached", "$/M cached", 80)}
        <Button size="sm" variant="primary" disabled={!ready || exists || write.isPending} onClick={() => void add()}>
          Add
        </Button>
        <Button size="sm" variant="ghost" onClick={() => setOpen(false)}>
          Cancel
        </Button>
      </div>
      <p className="caption">
        {exists ? `A model with the key ${f.key} already exists. ` : ""}A new model starts switched on with scope Dispatched only (for trying it out), temperature 1.0 and medium reasoning. Change any of that in its row; set the scope to Eval subject when it joins the Eval runs.
      </p>
      {error ? (
        <p className="form-error" role="alert">
          {error}
        </p>
      ) : null}
    </div>
  );
}

export function ModelsTab({ state }: { state: EditState }) {
  const file = state.files["models.yaml"];
  const draft = useDraft(file, "models.yaml");
  const quick = useQuickSet("models.yaml");
  const priceRow = (key: string): Companion[] => [{ file: "prices.yaml", ops: [{ path: ["models", key], delete: true, missing_ok: true }] }];
  const data = (file?.data ?? {}) as Rec;
  const subjects = (data.subjects ?? {}) as Record<string, Rec>;
  const judges = (data.judges ?? {}) as Record<string, Rec>;
  const prices = (state.files["prices.yaml"]?.data?.models ?? {}) as Record<string, Rec>;
  const smoke = new Set(state.smoke_run_sets);
  // plans launch into LIVE, so their batch names are LIVE's
  const batches = useBatchesFor("live");

  return (
    <>
      <InvalidFile file={file} />
      <Section tour="config-models" title="Subject models" aside={<FileName file={file} />} flush>
        <div className="table-wrap">
          <table className="table cfg-table">
            <thead>
              <tr>
                <th scope="col">On</th>
                <th scope="col">Key</th>
                <th scope="col">Scope</th>
                <th scope="col">Model id</th>
                <th scope="col">Provider pin</th>
                <th scope="col">Quant.</th>
                <th scope="col">Temp.</th>
                <th scope="col">Reasoning</th>
                <th scope="col">Note</th>
                <th scope="col">Used by plans</th>
                <th scope="col" />
              </tr>
            </thead>
            <tbody>
              {Object.entries(subjects).map(([key, m]) => {
                const used = state.usage[key] ?? [];
                const removed = draft.removed(["subjects", key]);
                const withPrice = draft.companions(["subjects", key]).length > 0;
                return (
                  <tr key={key} className={removed ? "cfg-row-removed" : m.enabled ? "" : "cfg-row-off"}>
                    <td>
                      <Switch on={Boolean(m.enabled)} disabled={quick.pending || removed} label={`${key}: ${m.enabled ? "switched on, click to switch off" : "switched off, click to switch on"}`} onChange={(next) => quick.run([{ path: ["subjects", key, "enabled"], value: next }])} />
                    </td>
                    <td>
                      <span className="mono strong">{key}</span> {m.enabled && !prices[key] ? <Tag tone="muted">no price</Tag> : null}
                    </td>
                    <td>
                      <PickCell draft={draft} path={["subjects", key, "scope"]} label={`${key} scope`} options={["study", "smoke"]} labels={SCOPE_LABEL} />
                    </td>
                    <td>
                      <TextCell draft={draft} path={["subjects", key, "id"]} label={`${key} model id`} width={236} />
                    </td>
                    <td>
                      <ListCell draft={draft} path={["subjects", key, "provider_pin"]} label={`${key} provider pin`} width={96} />
                    </td>
                    <td>
                      <TextCell draft={draft} path={["subjects", key, "quantization"]} label={`${key} quantization`} width={58} />
                    </td>
                    <td>
                      <NumCell draft={draft} path={["subjects", key, "temperature"]} label={`${key} temperature`} width={48} />
                    </td>
                    <td>
                      <TextCell draft={draft} path={["subjects", key, "reasoning_effort"]} label={`${key} reasoning effort`} width={68} />
                    </td>
                    <td>
                      <TextCell draft={draft} path={["subjects", key, "note"]} label={`${key} note`} width={132} nullable placeholder="–" />
                    </td>
                    <td>
                      <span className="cfg-tags">
                        {used.length ? used.map((name) => <Tag key={name} tone={smoke.has(name) ? "muted" : "plain"} title={`${planKind(name)} plan · configs/runs/${name}.yaml`}>{planLabel(name, batches)}</Tag>) : <span className="dim">none</span>}
                      </span>
                    </td>
                    <td className="cfg-actions">
                      {removed ? (
                        <>
                          {prices[key] ? (
                            <label className="cfg-also" title={`Also take ${key} out of prices.yaml when you save`}>
                              <input type="checkbox" checked={withPrice} onChange={(e) => draft.setCompanions(["subjects", key], e.target.checked ? priceRow(key) : [])} />
                              and its price
                            </label>
                          ) : null}
                          <Button size="sm" variant="ghost" title={`Keep ${key} after all`} onClick={() => draft.undo(["subjects", key])}>
                            Keep
                          </Button>
                        </>
                      ) : (
                        <Button size="sm" variant="ghost" title={`Remove ${key} (applies when you save)`} onClick={() => draft.remove(["subjects", key], prices[key] ? priceRow(key) : undefined)}>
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
          <SaveNotes result={quick.result} error={quick.error} />
          <SaveBar draft={draft} />
          <AddModel state={state} />
          <p className="caption">Switches save at once; the other fields save with Save.</p>
          <About label="Scope, and switching a model off">
            <p>
              Scope <strong>Eval subject</strong> is a real subject of the experiment: any plan can use it. Scope <strong>Dispatched only</strong> is for trying a model out: dispatched and self-test plans (a file name starting with <code>smoke</code> or <code>_</code>) and the reasoning probe can use it, an Eval plan cannot. Switching a model off leaves its plans in place; they just cannot be launched until it is back on.
            </p>
          </About>
        </div>
      </Section>

      <div className="cols cols--3">
        <Section title="Frontier slot">
          <dl className="facts facts--dense">
            <div className="facts-row">
              <dt>Model id</dt>
              <dd>
                <TextCell draft={draft} path={["frontier_slot", "id"]} label="frontier model id" width="100%" nullable placeholder="not set" />
              </dd>
            </div>
            <div className="facts-row">
              <dt>On</dt>
              <dd>
                <Switch on={Boolean((data.frontier_slot as Rec | undefined)?.enabled)} disabled={quick.pending} label="frontier slot" onChange={(next) => quick.run([{ path: ["frontier_slot", "enabled"], value: next }])} />
              </dd>
            </div>
            <div className="facts-row">
              <dt>Default epochs</dt>
              <dd>
                <NumCell draft={draft} path={["frontier_slot", "epochs_default"]} label="frontier default epochs" width={56} />
              </dd>
            </div>
          </dl>
          <p className="caption">Needs a saved model id to switch on.</p>
        </Section>
        <Section title="Tier 2 judges">
          <dl className="facts facts--dense">
            {Object.keys(judges).map((key) => (
              <div className="facts-row" key={key}>
                <dt>{key.replace("judge_", "")}</dt>
                <dd className="cfg-inline">
                  <TextCell draft={draft} path={["judges", key, "id"]} label={`${key} model id`} width={150} nullable placeholder={String(judges[key]?.plan_default ?? "not set")} />
                  <Switch on={Boolean(judges[key]?.enabled)} disabled={quick.pending} label={key} onChange={(next) => quick.run([{ path: ["judges", key, "enabled"], value: next }])} />
                </dd>
              </div>
            ))}
          </dl>
          <p className="caption">Needs a saved model id to switch on; never a subject model.</p>
        </Section>
        <Section title="Tier 1 classifier (local)">
          <dl className="facts facts--dense">
            <div className="facts-row">
              <dt>Base</dt>
              <dd>
                <TextCell draft={draft} path={["local", "t1_classifier", "base"]} label="classifier base" width="100%" />
              </dd>
            </div>
            <div className="facts-row">
              <dt>Endpoint</dt>
              <dd>
                <TextCell draft={draft} path={["local", "t1_classifier", "endpoint"]} label="classifier endpoint" width="100%" />
              </dd>
            </div>
          </dl>
          <p className="caption">Saves with the Save button above.</p>
        </Section>
      </div>
    </>
  );
}
