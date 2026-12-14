/* Config editing: the API calls, the drafts (pending edits, one per config file) and the small
   inline controls every tab of the Config page shares.

   Drafts live in a store outside React, so they survive a switch of tab and a visit to another page;
   only saving, cancelling or reloading the console ends them. When the file under a draft changes
   elsewhere, the draft is moved onto the new version: edits to values nobody else touched carry over
   silently, and the ones that collide are shown for you to decide. */

import { type QueryClient, useMutation, useQueryClient } from "@tanstack/react-query";
import { type CSSProperties, type ReactNode, useEffect, useSyncExternalStore } from "react";
import { detailText, useProject } from "../../lib/api";
import { isEval, isSelfTest } from "../../lib/batchName";
import type { BatchNames } from "../../lib/batches";
import { Button, Note } from "../../ui/basics";

// --------------------------------------------------------------------------------------- types

export type Json = string | number | boolean | null | Json[] | { [key: string]: Json };
export type Path = (string | number)[];
export interface Op {
  path: Path;
  value?: Json;
  delete?: boolean;
  missing_ok?: boolean;
}
/** Edits to another file that are saved in the same request as an edit here. */
export interface Companion {
  file: string;
  ops: Op[];
}

export interface EditFile {
  file: string;
  sha256: string;
  text: string;
  data: Record<string, Json> | null;
  valid: boolean;
  error: string | null;
  /** A run set that loads but has nothing to run: why. */
  empty?: string | null;
}

export interface EditState {
  files: Record<string, EditFile>;
  usage: Record<string, string[]>;
  cross_check_error: string | null;
  tasks: Record<string, string>;
  smoke_run_sets: string[];
  assistant_defaults: Record<string, Json>;
  restore_points: number;
  unreadable_points: number;
}

export interface SaveResult {
  saved: boolean;
  files: Record<string, { sha256_before: string | null; sha256_after: string | null }>;
  warnings: string[];
  restore_point: string | null;
  audited: boolean;
}

const STATE_KEY = ["project", "/config-edit/state"] as const;

export function useEditState() {
  return useProject<EditState>("/config-edit/state");
}

// ----------------------------------------------------------------------------------------- api

export class EditApiError extends Error {
  status: number;
  /** Paths of the values the message is about, so their cells can be marked. */
  fields: Path[];

  constructor(status: number, message: string, fields: Path[] = []) {
    super(message);
    this.status = status;
    this.fields = fields;
  }
}

export async function postEdit<T>(path: string, body: unknown): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`/api/config-edit${path}`, {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify(body),
    });
  } catch {
    throw new EditApiError(0, "The console is not answering. Nothing was saved.");
  }
  let json: unknown = null;
  try {
    json = await res.json();
  } catch {
    /* not JSON */
  }
  if (!res.ok) {
    const obj = (json ?? {}) as { detail?: unknown; fields?: Path[]; error?: { message?: string } };
    throw new EditApiError(res.status, obj.error?.message ?? (detailText(obj.detail) || res.statusText), Array.isArray(obj.fields) ? obj.fields : []);
  }
  return json as T;
}

/** A write under /api/config-edit. On success every project query (config, restore points) reloads.
    `send`: what goes in the request body, when it is not the whole argument (an id that is in the path). */
export function useEditWrite<TBody, TResult = SaveResult>(path: string | ((body: TBody) => string), send?: (body: TBody) => unknown) {
  const client = useQueryClient();
  return useMutation<TResult, EditApiError, TBody>({
    mutationFn: (body) => postEdit<TResult>(typeof path === "string" ? path : path(body), send ? send(body) : body),
    onSuccess: (res) => {
      noteShas(res as unknown as SaveResult);
      void client.invalidateQueries({ queryKey: ["project"] });
    },
    // 409: the file is not what this page holds any more, so load what it is now
    onError: (err) => void (err.status === 409 ? client.invalidateQueries({ queryKey: ["project"] }) : undefined),
  });
}

// --------------------------------------------------------------------------------------- store

export function at(data: Json | undefined, path: Path): Json | undefined {
  let cur: Json | undefined = data;
  for (const key of path) {
    if (cur === null || cur === undefined || typeof cur !== "object") return undefined;
    cur = (cur as Record<string, Json>)[key as string];
  }
  return cur;
}

function withValue(root: Json, path: Path, value: Json): Json {
  if (!path.length) return value;
  const [head, ...rest] = path;
  const base = root !== null && typeof root === "object" && !Array.isArray(root) ? root : {};
  return { ...base, [String(head)]: withValue(base[String(head)] ?? null, rest, value) };
}

function without(root: Json, path: Path): Json {
  if (root === null || typeof root !== "object" || Array.isArray(root) || !path.length) return root;
  const [head, ...rest] = path;
  const copy = { ...root };
  if (rest.length) copy[String(head)] = without(copy[String(head)] ?? null, rest);
  else delete copy[String(head)];
  return copy;
}

const same = (a: unknown, b: unknown) => JSON.stringify(a ?? null) === JSON.stringify(b ?? null);
const keyOf = (path: Path) => JSON.stringify(path);
const under = (key: string, parent: string) => key === parent || key.startsWith(`${parent.slice(0, -1)},`);

export interface Conflict {
  key: string;
  path: Path;
  /** The value when you made the edit, the value the file holds now, and yours (undefined: removed). */
  was: Json | undefined;
  now: Json | undefined;
  mine: Json | undefined;
}

interface DraftData {
  ops: Record<string, Op>;
  /** What is typed in a number or list cell, by path: kept so a half-typed value survives a tab switch. */
  texts: Record<string, string>;
  /** Cells that do not hold a usable value yet: path -> what to say. Save waits for these. */
  invalid: Record<string, string>;
  also: Record<string, Companion[]>;
  base: Json | undefined;
  baseSha: string | null;
  conflicts: Conflict[];
  saving: boolean;
  error: string | null;
  /** Paths the last refusal was about. */
  bad: string[];
  result: SaveResult | null;
  quickPending: boolean;
  quickError: string | null;
  quickResult: SaveResult | null;
}

interface RawData {
  /** The file's text and sha256 when you started typing. */
  base: string;
  baseSha: string;
  text: string;
}

interface Store {
  drafts: Record<string, DraftData>;
  raws: Record<string, RawData>;
  rawName: string | null;
}

let store: Store = { drafts: {}, raws: {}, rawName: null };
const shas: Record<string, string> = {};
const listeners = new Set<() => void>();

function emit(next: Store): void {
  store = next;
  for (const cb of listeners) cb();
}

function subscribe(cb: () => void): () => void {
  listeners.add(cb);
  return () => {
    listeners.delete(cb);
  };
}

function useStore(): Store {
  return useSyncExternalStore(subscribe, () => store);
}

const blank = (): DraftData => ({
  ops: {}, texts: {}, invalid: {}, also: {}, base: undefined, baseSha: null, conflicts: [], saving: false, error: null, bad: [], result: null,
  quickPending: false, quickError: null, quickResult: null,
});

function update(name: string, fn: (d: DraftData) => DraftData): void {
  emit({ ...store, drafts: { ...store.drafts, [name]: fn(store.drafts[name] ?? blank()) } });
}

function noteShas(res: SaveResult | null | undefined): void {
  for (const [file, f] of Object.entries(res?.files ?? {})) {
    const name = file.replace(/^configs\//, "");
    if (f?.sha256_after) shas[name] = f.sha256_after;
    else delete shas[name];
  }
}

/** Move a draft onto the file as it is now. Edits whose value nobody else changed carry over; an
    edit the file already agrees with is dropped; the rest are listed as conflicts. */
function rebase(d: DraftData, file: EditFile): DraftData {
  const data = (file.data ?? undefined) as Json | undefined;
  if (d.baseSha === file.sha256) return d;
  // text typed into a cell that holds no pending edit would hide the file's new value: let it go
  const live = (rec: Record<string, string>, ops: Record<string, Op>) =>
    Object.fromEntries(Object.entries(rec).filter(([k]) => k in d.invalid || Object.keys(ops).some((o) => under(k, o))));
  if (d.baseSha === null || !Object.keys(d.ops).length) return { ...d, texts: live(d.texts, {}), base: data, baseSha: file.sha256, conflicts: [] };
  const ops: Record<string, Op> = {};
  const texts = live(d.texts, d.ops);
  const conflicts = d.conflicts.filter((c) => c.key in d.ops);
  for (const [key, op] of Object.entries(d.ops)) {
    const now = at(data, op.path);
    const was = at(d.base, op.path);
    const mine = op.delete ? undefined : op.value;
    if (same(now, mine) && (op.delete ? now === undefined : now !== undefined)) {
      delete texts[key];
      continue;
    }
    ops[key] = op;
    if (!same(was, now) && !conflicts.some((c) => c.key === key)) conflicts.push({ key, path: op.path, was, now, mine });
  }
  return { ...d, ops, texts, base: data, baseSha: file.sha256, conflicts: conflicts.filter((c) => c.key in ops) };
}

/** Called by the Config page whenever the state is (re)loaded: every draft follows its file. */
export function syncDrafts(state: EditState): void {
  for (const [name, file] of Object.entries(state.files)) shas[name] = file.sha256;
  let drafts = store.drafts;
  let raws = store.raws;
  for (const [name, d] of Object.entries(store.drafts)) {
    const file = state.files[name];
    const next = file ? rebase(d, file) : null; // the file is gone (a deleted run set): so is its draft
    if (next === d) continue;
    drafts = { ...drafts };
    if (next) drafts[name] = next;
    else delete drafts[name];
  }
  for (const [name, r] of Object.entries(store.raws)) {
    const file = state.files[name];
    if (file && r.text !== file.text) continue;
    raws = { ...raws };
    delete raws[name];
  }
  if (drafts !== store.drafts || raws !== store.raws) emit({ ...store, drafts, raws });
}

async function freshState(client: QueryClient): Promise<EditState | undefined> {
  await client.refetchQueries({ queryKey: STATE_KEY });
  const state = client.getQueryData<EditState>(STATE_KEY);
  if (state) syncDrafts(state);
  return state;
}

async function saveDraft(name: string, client: QueryClient, tries = 0): Promise<void> {
  const d = store.drafts[name];
  if (!d || (d.saving && !tries) || !Object.keys(d.ops).length) return;
  const sent = d.ops;
  const byFile = new Map<string, Op[]>();
  for (const key of Object.keys(sent)) for (const c of d.also[key] ?? []) byFile.set(c.file, [...(byFile.get(c.file) ?? []), ...c.ops]);
  const edits = [{ file: name, ops: Object.values(sent), expected_sha: d.baseSha ?? undefined }, ...[...byFile].map(([file, ops]) => ({ file, ops }))];
  update(name, (x) => ({ ...x, saving: true, error: null, bad: [], result: null, quickError: null, quickResult: null }));
  try {
    const res = await postEdit<SaveResult>("/batch", { edits });
    noteShas(res);
    // wait for the file as it is now (so the fields never flash their old values); the rest reloads behind
    void client.invalidateQueries({ queryKey: ["project"], predicate: (q) => q.queryKey[1] !== STATE_KEY[1] });
    await client.refetchQueries({ queryKey: STATE_KEY });
    const state = client.getQueryData<EditState>(STATE_KEY);
    if (state) syncDrafts(state);
    update(name, (x) => {
      // what was sent is saved; anything typed while the save was on its way stays pending
      const ops = Object.fromEntries(Object.entries(x.ops).filter(([k, op]) => !(k in sent && same(op, sent[k]))));
      const kept = (rec: Record<string, string>) => Object.fromEntries(Object.entries(rec).filter(([k]) => Object.keys(ops).some((o) => under(k, o))));
      return { ...x, ops, texts: kept(x.texts), invalid: kept(x.invalid), also: {}, conflicts: [], saving: false, result: res };
    });
  } catch (e) {
    const err = e as EditApiError;
    if (err.status === 409 && tries < 3) {
      // the file changed elsewhere: fetch it, move the edits onto it, and save again if nothing collides
      const state = await freshState(client);
      const now = store.drafts[name];
      if (state && now && !now.conflicts.length) {
        if (Object.keys(now.ops).length) return saveDraft(name, client, tries + 1);
        update(name, (x) => ({ ...x, saving: false, error: null }));
        return;
      }
      update(name, (x) => ({ ...x, saving: false, error: state ? null : err.message }));
      return;
    }
    update(name, (x) => ({ ...x, saving: false, error: err.message, bad: (err.fields ?? []).map(keyOf) }));
  }
}

/** One immediate edit (a switch): the click is the save. It uses the sha256 the last save returned,
    and if the file still moved underneath, fetches it and tries once more. */
async function quickSet(name: string, ops: Op[], client: QueryClient, retried = false): Promise<void> {
  if (store.drafts[name]?.quickPending && !retried) return;
  update(name, (x) => ({ ...x, quickPending: true, quickError: null, quickResult: null, result: null, error: null }));
  try {
    const res = await postEdit<SaveResult>("/set", { file: name, ops, expected_sha: shas[name] });
    noteShas(res);
    const sha = res.files[`configs/${name}`]?.sha256_after;
    // show the new value now; the full reload follows
    client.setQueryData<EditState>(STATE_KEY, (old) => {
      const file = old?.files[name];
      if (!old || !file || !sha) return old;
      let data = file.data as Json;
      for (const op of ops) data = op.delete ? without(data, op.path) : withValue(data, op.path, op.value ?? null);
      return { ...old, files: { ...old.files, [name]: { ...file, data: data as Record<string, Json>, sha256: sha } } };
    });
    const state = client.getQueryData<EditState>(STATE_KEY);
    if (state) syncDrafts(state);
    update(name, (x) => ({ ...x, quickPending: false, quickResult: res }));
    void client.invalidateQueries({ queryKey: ["project"] });
  } catch (e) {
    const err = e as EditApiError;
    if (err.status === 409 && !retried) {
      await freshState(client);
      return quickSet(name, ops, client, true);
    }
    update(name, (x) => ({ ...x, quickPending: false, quickError: err.message }));
  }
}

// --------------------------------------------------------------------------------------- draft

export interface Draft {
  file: string;
  /** The value at `path`: the pending edit if there is one, else what the file holds. */
  get: (path: Path) => Json | undefined;
  /** Stage an edit. Setting a value back to what the file holds drops the edit. */
  set: (path: Path, value: Json) => void;
  /** Stage a removal (or, for a key that only exists as a pending edit, drop the edit). `also`:
      edits to other files that are saved with it. */
  remove: (path: Path, also?: Companion[]) => void;
  /** Drop the pending edit at `path` and nothing else. */
  undo: (path: Path) => void;
  changed: (path: Path) => boolean;
  /** A pending removal of `path`. */
  removed: (path: Path) => boolean;
  companions: (path: Path) => Companion[];
  setCompanions: (path: Path, also: Companion[]) => void;
  /** The text typed into a cell, when it differs from the value (half-typed numbers, lists). */
  typed: (path: Path) => string | undefined;
  type: (path: Path, text: string) => void;
  /** Mark a cell as not holding a usable value (`message`), or clear the mark (null). */
  invalid: (path: Path, message: string | null) => void;
  /** The cell is marked: by what is typed in it, or by the last refusal. */
  isBad: (path: Path) => boolean;
  problems: string[];
  ops: Op[];
  dirty: boolean;
  conflicts: Conflict[];
  /** Keep your edits over what changed elsewhere, or take the file's values for those. */
  resolve: (keep: "mine" | "theirs") => void;
  reset: () => void;
  save: () => void;
  saving: boolean;
  error: string | null;
  result: SaveResult | null;
}

/** Pending edits to one config file, saved together in one request. */
export function useDraft(file: EditFile | undefined, name: string): Draft {
  const client = useQueryClient();
  const d = useStore().drafts[name] ?? EMPTY;
  const data = (d.baseSha !== null ? d.base : (file?.data ?? undefined)) as Json | undefined;
  const edit = (fn: (x: DraftData) => DraftData) =>
    update(name, (x) => {
      const start = x.baseSha === null ? { ...x, base: (file?.data ?? undefined) as Json | undefined, baseSha: file?.sha256 ?? null } : x;
      return { ...fn(start), error: null, bad: [], result: null };
    });
  const dropUnder = (rec: Record<string, string>, key: string) => Object.fromEntries(Object.entries(rec).filter(([k]) => !under(k, key)));

  const get = (path: Path) => {
    const op = d.ops[keyOf(path)];
    if (op) return op.delete ? undefined : op.value;
    // a pending edit to a parent (a row that was just added) holds this value
    for (let n = path.length - 1; n > 0; n--) {
      const parent = d.ops[keyOf(path.slice(0, n))];
      // (under a pending removal the row still shows what the file holds, struck through)
      if (parent) return parent.delete ? at(data, path) : at(parent.value, path.slice(n));
    }
    return at(data, path);
  };
  const list = Object.values(d.ops);
  return {
    file: name,
    get,
    set: (path, value) =>
      edit((x) => {
        const key = keyOf(path);
        const ops = { ...x.ops };
        const base = x.base;
        for (let n = path.length - 1; n > 0; n--) {
          const parentKey = keyOf(path.slice(0, n));
          const parent = ops[parentKey];
          if (parent && !parent.delete) {
            ops[parentKey] = { path: parent.path, value: withValue(parent.value ?? null, path.slice(n), value) };
            return { ...x, ops };
          }
        }
        if (same(at(base, path), value) && at(base, path) !== undefined) delete ops[key];
        else ops[key] = { path, value };
        return { ...x, ops, conflicts: x.conflicts.filter((c) => c.key in ops) };
      }),
    remove: (path, also) =>
      edit((x) => {
        const key = keyOf(path);
        const ops = { ...x.ops };
        const extra = { ...x.also };
        delete extra[key];
        if (at(x.base, path) === undefined) delete ops[key];
        else {
          ops[key] = { path, delete: true };
          if (also?.length) extra[key] = also;
        }
        return { ...x, ops, also: extra };
      }),
    undo: (path) =>
      edit((x) => {
        const key = keyOf(path);
        const ops = { ...x.ops };
        const also = { ...x.also };
        delete ops[key];
        delete also[key];
        return { ...x, ops, also, texts: dropUnder(x.texts, key), invalid: dropUnder(x.invalid, key), conflicts: x.conflicts.filter((c) => c.key !== key) };
      }),
    changed: (path) => keyOf(path) in d.ops,
    removed: (path) => Boolean(d.ops[keyOf(path)]?.delete),
    companions: (path) => d.also[keyOf(path)] ?? [],
    setCompanions: (path, also) => update(name, (x) => ({ ...x, also: { ...x.also, [keyOf(path)]: also } })),
    typed: (path) => d.texts[keyOf(path)],
    type: (path, text) => update(name, (x) => ({ ...x, texts: { ...x.texts, [keyOf(path)]: text } })),
    invalid: (path, message) =>
      update(name, (x) => {
        const invalid = { ...x.invalid };
        if (message) invalid[keyOf(path)] = message;
        else delete invalid[keyOf(path)];
        return { ...x, invalid };
      }),
    isBad: (path) => keyOf(path) in d.invalid || d.bad.includes(keyOf(path)),
    problems: Object.values(d.invalid),
    ops: list,
    dirty: list.length > 0 || Object.keys(d.invalid).length > 0,
    conflicts: d.conflicts,
    resolve: (keep) =>
      update(name, (x) => {
        if (keep === "mine") return { ...x, conflicts: [] };
        const ops = { ...x.ops };
        let texts = x.texts;
        for (const c of x.conflicts) {
          delete ops[c.key];
          texts = dropUnder(texts, c.key);
        }
        return { ...x, ops, texts, conflicts: [] };
      }),
    reset: () => update(name, (x) => ({ ...blank(), base: x.base, baseSha: x.baseSha })),
    save: () => void saveDraft(name, client),
    saving: d.saving,
    error: d.error,
    result: d.result,
  };
}

const EMPTY: DraftData = blank();

/** Switches: each click saves on its own, and the next click waits for it. */
export function useQuickSet(name: string) {
  const client = useQueryClient();
  const d = useStore().drafts[name] ?? EMPTY;
  return {
    run: (ops: Op[]) => void quickSet(name, ops, client),
    pending: d.quickPending,
    error: d.quickError,
    result: d.quickResult,
  };
}

/** How many edits are waiting to be saved, per config file (a text edit counts as one). */
export function useUnsaved(): { total: number; files: Record<string, number> } {
  const s = useStore();
  const files: Record<string, number> = {};
  for (const [name, d] of Object.entries(s.drafts)) {
    const n = Object.keys(d.ops).length || (Object.keys(d.invalid).length ? 1 : 0);
    if (n) files[name] = n;
  }
  for (const name of Object.keys(s.raws)) files[`text:${name}`] = 1;
  return { total: Object.values(files).reduce((a, b) => a + b, 0), files };
}

/** While edits are unsaved: the browser asks before a reload or a closed tab, and a link that leaves
    the Config page asks first (the edits themselves are kept until the console is reloaded). */
export function useLeaveGuard(unsaved: number): void {
  useEffect(() => {
    if (!unsaved) return;
    const onUnload = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = "";
    };
    const onClick = (e: MouseEvent) => {
      if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
      const link = (e.target as Element | null)?.closest?.("a[href]") as HTMLAnchorElement | null;
      if (!link || link.target === "_blank" || link.origin !== window.location.origin) return;
      if (link.pathname === "/config" || link.pathname.startsWith("/config/")) return;
      const ok = window.confirm(`You have ${unsaved} unsaved config ${unsaved === 1 ? "change" : "changes"}. Leave this page? They are kept here until you save, cancel or reload the console.`);
      if (!ok) {
        e.preventDefault();
        e.stopPropagation();
      }
    };
    window.addEventListener("beforeunload", onUnload);
    document.addEventListener("click", onClick, true);
    return () => {
      window.removeEventListener("beforeunload", onUnload);
      document.removeEventListener("click", onClick, true);
    };
  }, [unsaved]);
}

// ------------------------------------------------------------------------ whole-file text draft

export interface RawDraft {
  name: string;
  pick: (name: string) => void;
  text: string;
  dirty: boolean;
  /** The file changed elsewhere since you started typing: its text when you started. */
  staleFrom: string | null;
  type: (text: string) => void;
  cancel: () => void;
  /** Keep your text and treat the file as it is now as the version you are editing. */
  keepMine: () => void;
}

export function useRawDraft(state: EditState): RawDraft {
  const s = useStore();
  const names = Object.keys(state.files);
  const name = s.rawName && names.includes(s.rawName) ? s.rawName : (names[0] ?? "models.yaml");
  const file = state.files[name];
  const r = s.raws[name];
  const setRaw = (next: RawData | null) => {
    const raws = { ...store.raws };
    if (next) raws[name] = next;
    else delete raws[name];
    emit({ ...store, raws });
  };
  return {
    name,
    pick: (next) => emit({ ...store, rawName: next }),
    text: r ? r.text : (file?.text ?? ""),
    dirty: Boolean(r) && r?.text !== file?.text,
    staleFrom: r && file && r.baseSha !== file.sha256 ? r.base : null,
    type: (text) => setRaw(text === file?.text ? null : { base: r?.base ?? file?.text ?? "", baseSha: r?.baseSha ?? file?.sha256 ?? "", text }),
    cancel: () => setRaw(null),
    keepMine: () => (r && file ? setRaw({ ...r, base: file.text, baseSha: file.sha256 }) : undefined),
  };
}

// ------------------------------------------------------------------------------------ controls

export function Switch({ on, onChange, label, disabled = false }: { on: boolean; onChange: (next: boolean) => void; label: string; disabled?: boolean }) {
  return (
    <button type="button" role="switch" aria-checked={on} aria-label={label} title={label} disabled={disabled} className={`cfg-switch${on ? " is-on" : ""}`} onClick={() => onChange(!on)}>
      <span className="cfg-switch-knob" />
      <span className="cfg-switch-text">{on ? "on" : "off"}</span>
    </button>
  );
}

interface CellProps {
  draft: Draft;
  path: Path;
  label: string;
  width?: number | string;
  placeholder?: string;
}

/** A text field's width: the width its column asks for, grown to fit the value whole (mono, so
    `ch` is exact; 14px is the field's padding and border) when that takes at most half as much
    again. A value longer than that keeps the column's width, ends in an ellipsis and has its full
    text in the hover title, so one long note cannot push a table out of its panel. */
function fitWidth(width: number | string | undefined, shown: string, placeholder = ""): CSSProperties | undefined {
  if (width === undefined) return undefined;
  if (typeof width !== "number") return { "--cfg-w": width } as CSSProperties;
  const chars = (shown || placeholder).length;
  // 7.3px: an upper bound on one mono character at the field's size, only to decide whether it can fit
  if (chars * 7.3 + 14 > width * 1.5) return { "--cfg-w": `${width}px` } as CSSProperties;
  return { "--cfg-w": `max(${width}px, calc(${chars}ch + 14px))` } as CSSProperties;
}

const cellClass = (draft: Draft, path: Path, extra = "") => `cfg-in${extra}${draft.changed(path) ? " is-dirty" : ""}${draft.isBad(path) ? " is-bad" : ""}`;

/** A text value edited in place. `nullable`: an empty field is written as null. `optional`: an
    empty field removes the key. */
export function TextCell({ draft, path, label, width, placeholder, nullable = false, optional = false }: CellProps & { nullable?: boolean; optional?: boolean }) {
  const value = draft.get(path);
  const shown = value === null || value === undefined ? "" : String(value);
  return (
    <input
      className={cellClass(draft, path)}
      style={fitWidth(width, shown, placeholder)}
      aria-label={label}
      aria-invalid={draft.isBad(path)}
      placeholder={placeholder}
      title={shown.length > 24 ? shown : undefined}
      value={shown}
      onChange={(e) => {
        if (e.target.value === "" && optional) draft.remove(path);
        else draft.set(path, e.target.value === "" && nullable ? null : e.target.value);
      }}
    />
  );
}

/** A number edited in place. `optional`: an empty field removes the key. Text that is not a number
    is kept in the field and holds the save back until it is one. */
export function NumCell({ draft, path, label, width = 84, placeholder, optional = false }: CellProps & { optional?: boolean }) {
  const value = draft.get(path);
  const typed = draft.typed(path);
  const shown = typed ?? (value === null || value === undefined ? "" : String(value));
  return (
    <input
      className={cellClass(draft, path, " cfg-in--num")}
      style={{ width }}
      inputMode="decimal"
      aria-label={label}
      aria-invalid={draft.isBad(path)}
      placeholder={placeholder}
      value={shown}
      onChange={(e) => {
        const next = e.target.value;
        draft.type(path, next);
        if (next.trim() === "") {
          if (optional) {
            draft.remove(path);
            draft.invalid(path, null);
          } else draft.invalid(path, `${label} needs a number`);
        } else if (Number.isFinite(Number(next))) {
          draft.set(path, Number(next));
          draft.invalid(path, null);
        } else draft.invalid(path, `${label} needs a number`);
      }}
    />
  );
}

/** A list of names edited as comma-separated text. */
export function ListCell({ draft, path, label, width, placeholder }: CellProps) {
  const value = draft.get(path);
  const typed = draft.typed(path);
  const shown = typed ?? (Array.isArray(value) ? value.join(", ") : "");
  return (
    <input
      className={cellClass(draft, path)}
      style={fitWidth(width, shown, placeholder)}
      aria-label={label}
      placeholder={placeholder}
      title={shown.length > 16 ? shown : undefined}
      value={shown}
      onChange={(e) => {
        draft.type(path, e.target.value);
        draft.set(path, e.target.value.split(",").map((s) => s.trim()).filter(Boolean));
      }}
    />
  );
}

/** A plan (configs/runs/<id>.yaml; its id is the batch id) as you read it: its batch's short name
    ("Run 3 · rung 1", "Batch 4") once it has runs or when it is a formal stage, else its file name. */
export function planLabel(id: string, names: BatchNames): string {
  if (names.get(id) || isEval(id) || isSelfTest(id)) return names.name(id);
  return `${id}.yaml`;
}

/** Which queue a plan belongs to, for its tag. */
export function planKind(id: string): "Eval" | "Self-test" | "Dispatched" {
  return isEval(id) ? "Eval" : isSelfTest(id) ? "Self-test" : "Dispatched";
}

/** The words for a model's `scope` value in models.yaml (the values themselves stay `study` / `smoke`). */
export const SCOPE_LABEL: Record<string, string> = { study: "Eval subject", smoke: "Dispatched only" };

export function PickCell({ draft, path, label, options, labels }: CellProps & { options: string[]; labels?: Record<string, string> }) {
  const value = String(draft.get(path) ?? options[0]);
  return (
    <select className={cellClass(draft, path, " cfg-in--pick")} aria-label={label} value={value} onChange={(e) => draft.set(path, e.target.value)}>
      {options.map((o) => (
        <option key={o} value={o}>
          {labels?.[o] ?? o}
        </option>
      ))}
    </select>
  );
}

/** What a save said: warnings, and where the restore point is. */
export function SaveNotes({ result, error }: { result: SaveResult | null; error: string | null }) {
  return (
    <>
      {error ? (
        <p className="form-error" role="alert">
          {error}
        </p>
      ) : null}
      {result?.warnings.length ? (
        <Note title="Saved, with a heads-up">
          <ul className="cfg-warnings">
            {result.warnings.map((w) => (
              <li key={w}>{w}</li>
            ))}
          </ul>
        </Note>
      ) : null}
    </>
  );
}

const show = (v: Json | undefined) => (v === undefined ? "nothing (removed)" : typeof v === "string" ? v : JSON.stringify(v));

/** The file changed elsewhere and some of your edits are to the same values. */
function Conflicts({ draft }: { draft: Draft }) {
  if (!draft.conflicts.length) return null;
  return (
    <Note tone="strong" title={`configs/${draft.file} changed elsewhere: review before you save`}>
      <p>Your other edits were carried over. These values were changed by someone else (another tab, a hand edit, a restore) after you started editing them:</p>
      <div className="table-wrap">
        <table className="table cfg-conflicts">
          <thead>
            <tr>
              <th scope="col">Setting</th>
              <th scope="col">When you started</th>
              <th scope="col">In the file now</th>
              <th scope="col">Your edit</th>
            </tr>
          </thead>
          <tbody>
            {draft.conflicts.map((c) => (
              <tr key={c.key}>
                <td className="mono">{c.path.join(" › ")}</td>
                <td className="mono dim">{show(c.was)}</td>
                <td className="mono">{show(c.now)}</td>
                <td className="mono strong">{show(c.mine)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="cfg-inline">
        <Button size="sm" variant="primary" onClick={() => draft.resolve("mine")}>
          Keep my edits
        </Button>
        <Button size="sm" onClick={() => draft.resolve("theirs")}>
          Use what the file has now
        </Button>
        <span className="dim">Then press Save.</span>
      </p>
    </Note>
  );
}

/** Save / Cancel for a draft. Shows nothing to do until something changed. */
export function SaveBar({ draft, children }: { draft: Draft; children?: ReactNode }) {
  const n = draft.ops.length;
  const waiting = draft.problems.length > 0;
  const text = waiting
    ? `${draft.problems[0]}${draft.problems.length > 1 ? `, and ${draft.problems.length - 1} more to fix` : ""}.`
    : n
      ? `${n} unsaved ${n === 1 ? "change" : "changes"} to configs/${draft.file}`
      : draft.result?.saved
        ? `Saved. Restore point ${draft.result.restore_point} holds the file as it was before.`
        : draft.result
          ? "Nothing to save: the file already holds these values."
          : "Edit any field, then save.";
  return (
    <div className="cfg-savebar-wrap">
      <Conflicts draft={draft} />
      <div className={`cfg-savebar${draft.dirty ? " is-dirty" : ""}${waiting ? " is-waiting" : ""}`}>
        <span className="cfg-savebar-text" role={waiting ? "alert" : undefined}>
          {text}
        </span>
        {children}
        <Button size="sm" variant="ghost" disabled={!draft.dirty || draft.saving} onClick={draft.reset}>
          Cancel
        </Button>
        <Button size="sm" variant="primary" disabled={!n || waiting || draft.saving || draft.conflicts.length > 0} onClick={draft.save}>
          {draft.saving ? "Saving" : "Save"}
        </Button>
      </div>
      <SaveNotes result={draft.result} error={draft.error} />
    </div>
  );
}

export function FileName({ file }: { file: EditFile | undefined }) {
  return file ? <span className="mono dim">{file.file}</span> : null;
}

export function InvalidFile({ file }: { file: EditFile | undefined }) {
  if (!file || file.valid) return null;
  return (
    <Note tone="strong" title={`${file.file} does not load`}>
      <p className="mono">{file.error}</p>
      <p>Fix it as text under Arms and files, or go back to a restore point.</p>
    </Note>
  );
}
