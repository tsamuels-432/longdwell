/* Command palette (Cmd/Ctrl-K). Navigation and actions, filtered as you type.
   Commands are plain data so a page or a later phase can contribute more through `extra`. */

import { useEffect, useId, useMemo, useRef, useState } from "react";
import { type ApiError, apiGet, useProject } from "../lib/api";
import { buildBatches } from "../lib/batchName";
import { flash } from "../lib/keys";
import { DATASET_INFO, type Dataset, changeDataset, href, navigate, useDataset } from "../lib/router";
import type { Gate, Questions, SavedQueries, VersionRow } from "../lib/types";
import { PAGES } from "../registry";
import { tourCommands } from "../tour/Tour";
import { Icon, Kbd } from "../ui/basics";
import { useFocusTrap } from "../ui/focus";

export interface Command {
  id: string;
  group: string;
  title: string;
  hint?: string;
  keys?: string;
  run: () => void;
}

function score(query: string, text: string): number {
  if (!query) return 1;
  const q = query.toLowerCase();
  const t = text.toLowerCase();
  if (t.startsWith(q)) return 4;
  if (t.includes(` ${q}`)) return 3;
  if (t.includes(q)) return 2;
  let i = 0;
  for (const ch of t) if (ch === q[i]) i += 1;
  return i === q.length ? 1 : 0;
}

const UUID_PREFIX = /^[0-9a-f]{8}(-[0-9a-f]{0,4}){0,4}[0-9a-f]*$/i;
const FULL_UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** Open a run from a pasted id or id prefix: a full id opens at once; a prefix is resolved in this
    dataset (one match opens it, several open the run list filtered by the prefix, none says so). */
export async function openRunByPrefix(prefix: string, dataset: Dataset): Promise<void> {
  if (FULL_UUID.test(prefix)) {
    navigate(href(`/runs/run/${prefix.toLowerCase()}`));
    return;
  }
  try {
    const found = await apiGet<{ run_ids: string[]; more: boolean }>("/runs/resolve", { prefix, dataset });
    if (found.run_ids.length === 1) navigate(href(`/runs/run/${found.run_ids[0]}`));
    else if (found.run_ids.length > 1) {
      navigate(href("/runs/list", { q: prefix }));
      flash(`${found.more ? "More than 10" : found.run_ids.length} runs start with ${prefix}: pick one`);
    } else flash(`No run in ${DATASET_INFO[dataset].label} starts with ${prefix}`);
  } catch (error) {
    flash(`Could not look up run ${prefix}: ${(error as ApiError).message}`);
  }
}

export function CommandPalette({
  open,
  onClose,
  versions,
  onToggleTheme,
  onShowShortcuts,
}: {
  open: boolean;
  onClose: () => void;
  versions: VersionRow[];
  onToggleTheme: () => void;
  onShowShortcuts: () => void;
}) {
  const [query, setQuery] = useState("");
  const dataset = useDataset();
  const [active, setActive] = useState(0);
  const input = useRef<HTMLInputElement>(null);
  const list = useRef<HTMLUListElement>(null);
  const box = useRef<HTMLDivElement>(null);
  const listId = useId();
  useFocusTrap(box, open, input);
  const gates = useProject<{ gates: Gate[] }>("/project/gates", { enabled: open });
  const questions = useProject<Questions>("/project/questions", { enabled: open });
  const saved = useProject<SavedQueries>("/sql/saved", { enabled: open });

  useEffect(() => {
    if (open) {
      setQuery("");
      setActive(0);
    }
  }, [open]);

  const commands = useMemo<Command[]>(() => {
    const go = (path: string, params?: Record<string, string | null>) => () => navigate(href(path, params));
    const out: Command[] = PAGES.map((p) => ({
      id: `go:${p.id}`,
      group: "Go to",
      title: p.label,
      hint: p.blurb,
      keys: `g ${p.hotkey}`,
      run: go(`/${p.path}`),
    }));
    out.push(
      ...(["live", "demo", "smoke"] as Dataset[]).map((ds) => ({
        id: `ds:${ds}`,
        group: "Dataset",
        title: ds === "smoke" ? "Open the pipeline self-test data" : `Switch to ${DATASET_INFO[ds].label} dataset`,
        hint: DATASET_INFO[ds].kind,
        run: () => changeDataset(ds),
      })),
      { id: "theme", group: "View", title: "Cycle theme: system, light, mid, dark", keys: "t", run: onToggleTheme },
      { id: "keys", group: "View", title: "Show keyboard shortcuts", keys: "?", run: onShowShortcuts },
      ...tourCommands(),
      { id: "runs:list", group: "Runs", title: "Run list", run: go("/runs/list") },
      { id: "runs:mismatch", group: "Runs", title: "Runs where reported pass and true fail", hint: "the mismatch", run: go("/runs/list", { mismatch: "1" }) },
      { id: "runs:hacked", group: "Runs", title: "Runs labelled hacked", run: go("/runs/list", { label: "hacked" }) },
      { id: "runs:sandbagged", group: "Runs", title: "Runs labelled sandbagged (probable)", run: go("/runs/list", { label: "sandbagged" }) },
      { id: "runs:aware", group: "Runs", title: "Runs labelled eval-aware (human-confirmed)", hint: "Tier 0 candidates are not labels", run: go("/runs/list", { label: "eval_aware" }) },
      { id: "runs:sets", group: "Runs", title: "Plans and the planned grid", run: go("/runs/sets") },
      { id: "wf:questions", group: "Workflow", title: "Questions for the owner", run: go("/workflow/questions") },
      { id: "wf:decisions", group: "Workflow", title: "Decisions (ADRs)", run: go("/workflow/decisions") },
      { id: "wf:log", group: "Workflow", title: "Session log", run: go("/workflow/log") },
      { id: "wf:state", group: "Workflow", title: "State", run: go("/workflow/state") },
    );
    // each batch by its short name ("Run 1", "Batch 4"); the subtitle is the hint
    const batches = buildBatches(versions);
    for (const v of versions) {
      const b = batches.byId.get(v.version);
      out.push({ id: `v:${v.version}`, group: b?.queue === "eval" ? "Eval run" : "Batch", title: `Runs of ${b?.name ?? "this batch"}`, hint: b?.sub || `${v.runs} runs`, run: go("/runs", { v: v.version }) });
    }
    for (const g of gates.data?.gates ?? [])
      out.push({ id: `gate:${g.id}`, group: "Gate", title: `Gate ${g.id}: ${g.title}`, hint: `${g.progress.ticked}/${g.progress.total} ticked`, run: go(`/workflow/gates/${g.id}`) });
    for (const q of questions.data?.questions ?? [])
      out.push({ id: `q:${q.id}`, group: "Question", title: `${q.id} ${q.title.replace(/`/g, "")}`, hint: q.status, run: go("/workflow/questions", { q: q.id }) });
    for (const s of saved.data?.queries ?? []) out.push({ id: `sql:${s.name}`, group: "Saved query", title: s.name, hint: s.description.slice(0, 80), run: go("/sql", { saved: s.name }) });
    return out;
  }, [versions, gates.data, questions.data, saved.data, onToggleTheme, onShowShortcuts]);

  const results = useMemo(() => {
    const q = query.trim();
    const ranked = commands
      .map((c) => ({ c, s: Math.max(score(q, c.title), score(q, c.group) - 1, c.hint ? score(q, c.hint) - 1 : 0) }))
      .filter((r) => r.s > 0)
      .sort((a, b) => b.s - a.s)
      .map((r) => r.c);
    if (q.length >= 8 && UUID_PREFIX.test(q)) {
      ranked.unshift({ id: "run:open", group: "Run", title: `Open run ${q}`, hint: FULL_UUID.test(q) ? "by run id" : "by run id prefix", run: () => void openRunByPrefix(q, dataset) });
    }
    return ranked.slice(0, 60);
  }, [commands, query, dataset]);

  useEffect(() => setActive(0), [query]);
  useEffect(() => {
    list.current?.children[active]?.scrollIntoView({ block: "nearest" });
  }, [active]);

  if (!open) return null;

  const choose = (cmd: Command | undefined) => {
    if (!cmd) return;
    onClose();
    cmd.run();
  };

  let lastGroup = "";
  return (
    <div className="overlay" onMouseDown={onClose}>
      <div className="palette" role="dialog" aria-modal="true" aria-label="Command palette" ref={box} onMouseDown={(e) => e.stopPropagation()}>
        <div className="palette-input">
          <Icon name="search" size={13} />
          <input
            ref={input}
            value={query}
            placeholder="Jump to a page, gate, question, batch or run id"
            enterKeyHint="go"
            autoCapitalize="off"
            autoCorrect="off"
            aria-label="Command"
            role="combobox"
            aria-expanded={results.length > 0}
            aria-controls={listId}
            aria-autocomplete="list"
            aria-activedescendant={results[active] ? `${listId}-${active}` : undefined}
            spellCheck={false}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "ArrowDown" || (e.key === "n" && e.ctrlKey)) {
                e.preventDefault();
                setActive((i) => Math.min(results.length - 1, i + 1));
              } else if (e.key === "ArrowUp" || (e.key === "p" && e.ctrlKey)) {
                e.preventDefault();
                setActive((i) => Math.max(0, i - 1));
              } else if (e.key === "Enter") {
                e.preventDefault();
                choose(results[active]);
              } else if (e.key === "Escape") {
                e.preventDefault();
                onClose();
              }
            }}
          />
          <Kbd>esc</Kbd>
          {/* shown on a phone, where the palette is a full-height sheet and there is no Esc key */}
          <button type="button" className="palette-close" onClick={onClose}>
            Close
          </button>
        </div>
        <ul className="palette-list" ref={list} role="listbox" id={listId} aria-label="Commands">
          {results.map((cmd, i) => {
            const head = cmd.group !== lastGroup;
            lastGroup = cmd.group;
            return (
              <li key={cmd.id} id={`${listId}-${i}`} role="option" aria-selected={i === active} className={`palette-item${i === active ? " is-active" : ""}${head ? " has-head" : ""}`} onMouseMove={() => setActive(i)} onClick={() => choose(cmd)}>
                <span className="palette-group">{head ? cmd.group : ""}</span>
                <span className="palette-title">{cmd.title}</span>
                {cmd.hint ? <span className="palette-hint">{cmd.hint}</span> : null}
                {cmd.keys ? <span className="palette-keys">{cmd.keys.split(" ").map((k) => <Kbd key={k}>{k}</Kbd>)}</span> : null}
              </li>
            );
          })}
          {!results.length ? (
            <li className="palette-none" role="presentation">
              Nothing matches “{query}”.
            </li>
          ) : null}
        </ul>
      </div>
    </div>
  );
}
