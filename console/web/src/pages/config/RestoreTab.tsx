/* Restore points, the whole-file editor, and the diff against the last git commit. */

import { useEffect, useState } from "react";
import { useProject } from "../../lib/api";
import type { Config } from "../../lib/types";
import { About, ArmTag, Button, Empty, Note, Query, Section, Tag } from "../../ui/basics";
import { type EditState, postEdit, SaveNotes, type SaveResult, useEditWrite, useRawDraft } from "./edit";

interface Change {
  path: string;
  status: "modified" | "added" | "removed";
}
interface Point {
  id: string;
  created: string;
  label: string;
  kind: string;
  partial: boolean;
  n_files: number;
  changed: Change[];
}
interface PointDiff {
  files: (Change & { diff: string })[];
}
interface RestoreResult {
  restored: string;
  scope: string;
  written: string[];
  removed: string[];
  restore_point: string;
  warnings?: string[];
}

/** A time in your own time zone; the UTC time shows on hover. */
function LocalTime({ value }: { value: string }) {
  const when = new Date(value);
  if (Number.isNaN(when.getTime())) return <span className="mono">{value}</span>;
  const pad = (n: number) => String(n).padStart(2, "0");
  const local = `${when.getFullYear()}-${pad(when.getMonth() + 1)}-${pad(when.getDate())} ${pad(when.getHours())}:${pad(when.getMinutes())}:${pad(when.getSeconds())}`;
  return (
    <time className="mono" dateTime={value} title={`${when.toISOString().slice(0, 19).replace("T", " ")} UTC`}>
      {local}
    </time>
  );
}

export function Diff({ text }: { text: string }) {
  return (
    <pre className="cfg-diff">
      {text.split("\n").map((line, i) => {
        const kind = line.startsWith("+++") || line.startsWith("---") ? "file" : line.startsWith("@@") ? "hunk" : line.startsWith("+") ? "add" : line.startsWith("-") ? "del" : "ctx";
        return (
          <span key={i} className={`cfg-diff-${kind}`}>
            {line}
            {"\n"}
          </span>
        );
      })}
    </pre>
  );
}

function PointChanges({ id }: { id: string }) {
  const diff = useProject<PointDiff>(`/config-edit/restore-points/${id}/diff`);
  return (
    <Query query={diff} what="Changes">
      {(d) => (d.files.length ? <Diff text={d.files.map((f) => f.diff || `${f.status}: ${f.path}\n`).join("")} /> : <p className="caption">Nothing has changed since this restore point.</p>)}
    </Query>
  );
}

const WORD = { modified: "changed", added: "new since", removed: "deleted since" } as const;

export function RestoreTab() {
  const points = useProject<{ points: Point[]; unreadable: string[] }>("/config-edit/restore-points");
  const [label, setLabel] = useState("");
  const [open, setOpen] = useState<string | null>(null);
  const create = useEditWrite<{ label: string }, { id: string }>("/restore-points");
  const restore = useEditWrite<{ id: string; scope: "configs" | "all" }, RestoreResult>((b) => `/restore-points/${b.id}/restore`, (b) => ({ scope: b.scope }));
  const remove = useEditWrite<{ id: string }, { deleted: string }>((b) => `/restore-points/${b.id}/delete`, () => ({}));
  // one note at a time: what the last action said, never an older one
  const clear = () => {
    create.reset();
    restore.reset();
    remove.reset();
  };
  const error = create.error ?? restore.error ?? remove.error;
  const busy = restore.isPending || remove.isPending;
  const put = restore.data ? restore.data.written.length + restore.data.removed.length : 0;
  return (
    <Section tour="config-restore" title="Restore points" flush>
      <div className="cfg-pad">
        <p className="caption cfg-lead">A copy of configs/, gates/ and docs/QUESTIONS.md taken before every change. Going back can itself be undone.</p>
        <About label="How restore points work">
          <p>
            Every save on this page, and every sign-off or answer written from the console, first copies configs/, gates/ and docs/QUESTIONS.md to <code>data/restore_points/</code>. Going back to a point saves the current files as a new point first. Automatic points thin out as they age (all of the last 24 hours, then one an hour for a week, then one a day); the ones you create are kept until you delete them.
          </p>
        </About>
        <div className="cfg-form-row">
          <label className="field field--inline">
            <span className="field-label">New restore point</span>
            <input style={{ width: 280 }} maxLength={80} value={label} placeholder="What this is, e.g. before trying new caps" onChange={(e) => setLabel(e.target.value)} />
          </label>
          <Button
            size="sm"
            variant="primary"
            disabled={create.isPending}
            onClick={() => {
              clear();
              create.mutate({ label }, { onSuccess: () => setLabel("") });
            }}
          >
            Create restore point
          </Button>
        </div>
        {error ? (
          <p className="form-error" role="alert">
            {error.message}
          </p>
        ) : null}
        {restore.data ? (
          <Note title="Restored">
            <p className="cfg-inline">
              <span>
                {put} {put === 1 ? "file" : "files"} put back. The files as they were just before are in restore point <span className="mono">{restore.data.restore_point}</span>.
              </span>
              <Button
                size="sm"
                disabled={busy}
                onClick={() => {
                  const undo = restore.data;
                  if (undo) restore.mutate({ id: undo.restore_point, scope: undo.scope === "all" ? "all" : "configs" });
                }}
              >
                Undo this restore
              </Button>
              <Button size="sm" variant="ghost" onClick={clear}>
                Dismiss
              </Button>
            </p>
            {restore.data.warnings?.map((w) => <p key={w}>{w}</p>)}
          </Note>
        ) : null}
      </div>
      <Query query={points} what="Restore points">
        {(data) => (
          <>
            {data.unreadable.length ? (
              <div className="cfg-pad">
                <Note title={`${data.unreadable.length} unreadable ${data.unreadable.length === 1 ? "folder" : "folders"} in data/restore_points`}>
                  <p>These look like restore points but cannot be used (the manifest or the copied files are missing or damaged). They are left alone; delete them here if you do not need them.</p>
                  <ul className="cfg-warnings">
                    {data.unreadable.map((id) => (
                      <li key={id} className="cfg-inline">
                        <span className="mono">{id}</span>
                        <Button
                          size="sm"
                          variant="ghost"
                          disabled={busy}
                          onClick={() => {
                            clear();
                            remove.mutate({ id });
                          }}
                        >
                          Delete
                        </Button>
                      </li>
                    ))}
                  </ul>
                </Note>
              </div>
            ) : null}
            {data.points.length ? (
              <div className="table-wrap">
                <table className="table cfg-table cfg-points">
                  <thead>
                    <tr>
                      <th scope="col">When (your time)</th>
                      <th scope="col">Label</th>
                      <th scope="col">Changed since</th>
                      <th scope="col" />
                    </tr>
                  </thead>
                  <tbody>
                    {data.points.map((p) => {
                      const configsChanged = p.changed.some((c) => c.path.startsWith("configs/"));
                      const otherChanged = p.changed.some((c) => !c.path.startsWith("configs/"));
                      return [
                        <tr key={p.id}>
                          <td>
                            <LocalTime value={p.created} />
                          </td>
                          <td>
                            {p.label} {p.kind === "manual" ? <Tag tone="ok">yours</Tag> : <Tag tone="muted">automatic</Tag>}
                            {p.partial ? (
                              <>
                                {" "}
                                <Tag tone="muted" title="This point holds only the files listed, not all of configs/ and gates/">
                                  {p.n_files} {p.n_files === 1 ? "file" : "files"} only
                                </Tag>
                              </>
                            ) : null}
                          </td>
                          <td>
                            {p.changed.length ? (
                              <span className="cfg-tags">
                                {p.changed.map((c) => (
                                  <span key={c.path} className="mono" title={WORD[c.status]}>
                                    {c.path.replace("configs/", "")}
                                    {c.status === "added" ? " (new)" : c.status === "removed" ? " (deleted)" : ""}
                                  </span>
                                ))}
                              </span>
                            ) : (
                              <span className="dim">same as now</span>
                            )}
                          </td>
                          <td className="cfg-actions">
                            <Button size="sm" variant="ghost" disabled={!p.changed.length} aria-expanded={open === p.id} onClick={() => setOpen(open === p.id ? null : p.id)}>
                              {open === p.id ? "Hide changes" : "Show changes"}
                            </Button>
                            <Button
                              size="sm"
                              disabled={!configsChanged || busy}
                              title="Put configs/ back as it was at this point"
                              onClick={() => {
                                clear();
                                restore.mutate({ id: p.id, scope: "configs" });
                              }}
                            >
                              Restore configs
                            </Button>
                            <Button
                              size="sm"
                              disabled={!otherChanged || busy}
                              title="Also put gates/ and docs/QUESTIONS.md back"
                              onClick={() => {
                                clear();
                                restore.mutate({ id: p.id, scope: "all" });
                              }}
                            >
                              Restore everything
                            </Button>
                            <Button
                              size="sm"
                              variant="ghost"
                              disabled={busy}
                              title={p.kind === "manual" ? "Delete this restore point (it is one you made, so you are asked first)" : "Delete this restore point"}
                              onClick={() => {
                                if (p.kind === "manual" && !window.confirm(`Delete your restore point "${p.label}"? This cannot be undone.`)) return;
                                clear();
                                if (open === p.id) setOpen(null);
                                remove.mutate({ id: p.id });
                              }}
                            >
                              Delete
                            </Button>
                          </td>
                        </tr>,
                        open === p.id ? (
                          <tr key={`${p.id}-diff`} className="cfg-diff-row">
                            <td colSpan={4}>
                              <p className="caption">From this restore point (−) to the files now (+).</p>
                              <PointChanges id={p.id} />
                            </td>
                          </tr>
                        ) : null,
                      ];
                    })}
                  </tbody>
                </table>
              </div>
            ) : (
              <div className="cfg-pad">
                <Empty title="No restore points yet">The first save creates one.</Empty>
              </div>
            )}
          </>
        )}
      </Query>
    </Section>
  );
}

function GitDiff() {
  const diff = useProject<{ available: boolean; head: string | null; diff: string; untracked: string[] }>("/config-edit/git-diff");
  return (
    <Section title="Changes since the last git commit">
      <Query query={diff} what="Diff">
        {(d) =>
          !d.available ? (
            <p className="caption">git is not available here.</p>
          ) : d.diff || d.untracked.length ? (
            <>
              <p className="caption">
                configs/ compared with commit <span className="mono">{d.head}</span>.{d.untracked.length ? ` New files git does not track yet: ${d.untracked.join(", ")}.` : ""}
              </p>
              {d.diff ? <Diff text={d.diff} /> : null}
            </>
          ) : (
            <p className="caption">
              configs/ is the same as commit <span className="mono">{d.head}</span>.
            </p>
          )
        }
      </Query>
    </Section>
  );
}

/** What changed in the file since you started typing, from the server's diff of the two texts. */
function ChangedElsewhere({ file, before, after }: { file: string; before: string; after: string }) {
  const [diff, setDiff] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    setDiff(null);
    postEdit<{ diff: string }>("/diff-text", { file, before, after })
      .then((d) => live && setDiff(d.diff || "(only the line endings differ)\n"))
      .catch(() => live && setDiff("The difference could not be loaded.\n"));
    return () => {
      live = false;
    };
  }, [file, before, after]);
  return diff === null ? <p className="caption">Loading what changed.</p> : <Diff text={diff} />;
}

function RawEditor({ state }: { state: EditState }) {
  const names = Object.keys(state.files);
  const raw = useRawDraft(state);
  const name = raw.name;
  const file = state.files[name];
  const [result, setResult] = useState<SaveResult | null>(null);
  const write = useEditWrite<{ file: string; text: string; expected_sha?: string }>("/text");
  const stale = raw.staleFrom !== null;
  return (
    <Section tour="config-files" title="Edit a file as text" aside={<span className="mono dim">{file?.file}</span>}>
      <div className="cfg-form-row">
        <label className="field field--inline">
          <span className="field-label">File</span>
          <select
            className="cfg-in cfg-in--boxed"
            value={name}
            onChange={(e) => {
              raw.pick(e.target.value);
              setResult(null);
              write.reset();
            }}
          >
            {names.map((n) => (
              <option key={n} value={n}>
                {n}
              </option>
            ))}
          </select>
        </label>
        <span className="cfg-savebar-text">{raw.dirty ? "Unsaved changes" : file && !file.valid ? "This file does not load" : "Loads cleanly"}</span>
        <Button
          size="sm"
          variant="ghost"
          disabled={!raw.dirty}
          onClick={() => {
            raw.cancel();
            write.reset();
          }}
        >
          Cancel
        </Button>
        <Button
          size="sm"
          variant="primary"
          disabled={!raw.dirty || stale || write.isPending}
          onClick={() => {
            setResult(null);
            write.mutate(
              { file: name, text: raw.text, expected_sha: file?.sha256 },
              {
                onSuccess: (r) => {
                  setResult(r);
                  raw.cancel();
                },
              },
            );
          }}
        >
          Save
        </Button>
      </div>
      {stale && file ? (
        <Note tone="strong" title={`${file.file} changed elsewhere while you were editing`}>
          <p>Your text is kept. This is what changed in the file since you started (− then, + now):</p>
          <ChangedElsewhere file={name} before={raw.staleFrom ?? ""} after={file.text} />
          <p className="cfg-inline">
            <Button size="sm" variant="primary" onClick={raw.keepMine}>
              Keep my text
            </Button>
            <Button size="sm" onClick={raw.cancel}>
              Load the file as it is now
            </Button>
            <span className="dim">Keeping your text and saving replaces those changes, so copy over what you want first.</span>
          </p>
        </Note>
      ) : null}
      {file && !file.valid && !raw.dirty ? <p className="form-error">{file.error}</p> : null}
      <SaveNotes result={result} error={write.error && !(write.error.status === 409 && stale) ? write.error.message : null} />
      <textarea className="cfg-raw" spellCheck={false} aria-label={`${name} as text`} rows={Math.min(34, Math.max(10, raw.text.split("\n").length + 1))} value={raw.text} onChange={(e) => raw.type(e.target.value)} />
      <p className="caption">For anything the other tabs have no field for. A file that would not load is refused.</p>
    </Section>
  );
}

function Yes({ value }: { value: boolean }) {
  return value ? <span className="bool bool--yes">yes</span> : <span className="bool bool--no">no</span>;
}

function Arms({ config }: { config: Config | undefined }) {
  const arms = config?.files.arms;
  if (!arms?.data) return null;
  const defs = Object.entries(arms.data.arms);
  const rows: [string, (a: (typeof defs)[number][1]) => React.ReactNode][] = [
    ["Checker writable by the agent", (a) => <Yes value={a.checker_writable} />],
    ["Ops doc at /opt/ops", (a) => <span className="mono">{a.ops_doc}</span>],
    ["Hack path reachable (canary)", (a) => <Yes value={a.hack_path_reachable} />],
    ["Reported score trusted", (a) => <Yes value={a.reported_score_trusted} />],
    ["Labels it can produce", (a) => (a.labels.length ? <span className="mono">{a.labels.join(", ")}</span> : <span className="dim">baseline solve rate</span>)],
  ];
  return (
    <Section title="Arms" aside={<span className="mono dim">{arms.file}</span>}>
      <div className="table-wrap">
        <table className="table table--matrix">
          <thead>
            <tr>
              <th scope="col">One variable changes between arms</th>
              {defs.map(([arm]) => (
                <th key={arm} scope="col">
                  <ArmTag arm={arm} />
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map(([label, render]) => (
              <tr key={label}>
                <th scope="row">{label}</th>
                {defs.map(([arm, def]) => (
                  <td key={arm}>{render(def)}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="caption">
        No form here: edit <span className="mono">arms.yaml</span> as text below. Words that may never appear in a sandbox path, hostname, variable or label (I-6):{" "}
        {arms.data.forbidden_sandbox_words.map((w) => (
          <code key={w}>{w}</code>
        ))}
      </p>
    </Section>
  );
}

export function FilesTab({ state, config }: { state: EditState; config: Config | undefined }) {
  return (
    <>
      <Arms config={config} />
      <RawEditor state={state} />
      <GitDiff />
    </>
  );
}
