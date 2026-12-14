/* The table. Tables are first-class in this console: sticky header, tabular numerals, row hover,
   column sorting, and j / k / Enter navigation when `hotkeys` is set (one such table per page).

   On a phone no table is wider than the screen without a plan. `mobile` picks it:

     "scroll" (default)  the table scrolls sideways inside its frame: the first column stays put, the
                         header stays on screen while the rows scroll, and a fade on the right edge
                         says there is more. Never a page-level pan.
     "cards"             each row is a card: the `title` column on top, `sub` columns beside or under
                         it, every other column as a labelled value. Columns marked `hide` are dropped.
                         Sorting moves to a "Sort" select above the cards.

   `restoreKey` keeps the active row with the history entry, so Back returns to the row you opened. */

import { type ReactNode, useEffect, useRef, useState } from "react";
import { isInteractive, isTyping, modalOpen, singleKeyShortcutsEnabled, useKeydown } from "../lib/keys";
import { Icon } from "./basics";
import { useEdgeFade, useRestoredValue } from "./scroll";
import { useIsPhone } from "./viewport";

export interface Column<T> {
  id: string;
  header: ReactNode;
  cell: (row: T, index: number) => ReactNode;
  align?: "left" | "right" | "center";
  width?: number | string;
  sort?: string;
  title?: string;
  className?: string;
  /** In `mobile="cards"`: `title` heads the card (default: the first column), `sub` sits on the
      title line, right aligned (a status, a count), `hide` is left out; anything else is a
      labelled value under the title. */
  mobile?: "title" | "sub" | "hide";
  /** The label on a card when `header` is not plain text (or is too long). */
  mobileLabel?: string;
}

export interface SortState {
  key: string;
  dir: "asc" | "desc";
}

interface DataTableProps<T> {
  columns: Column<T>[];
  rows: T[];
  rowKey: (row: T, index: number) => string;
  onOpen?: (row: T) => void;
  sort?: SortState;
  onSort?: (next: SortState) => void;
  hotkeys?: boolean;
  empty?: ReactNode;
  caption?: string;
  rowClass?: (row: T) => string;
  sticky?: boolean;
  dim?: boolean;
  /** How the table is drawn below 760px. */
  mobile?: "scroll" | "cards";
  /** Remember the active row for this address under this name ("runs"), so Back restores it. */
  restoreKey?: string;
}

export function DataTable<T>({ columns, rows, rowKey, onOpen, sort, onSort, hotkeys = false, empty, caption, rowClass, sticky = true, dim = false, mobile = "scroll", restoreKey }: DataTableProps<T>) {
  const [active, setActive] = useState(-1);
  const body = useRef<HTMLTableSectionElement>(null);
  const wrap = useEdgeFade<HTMLDivElement>();
  const cards = useIsPhone() && mobile === "cards";

  // The active row comes back with Back: remembered by row key, found again once the rows are here.
  const [savedKey, saveKey] = useRestoredValue(`dt:${restoreKey ?? ""}`, "");
  const restored = useRef(!restoreKey);
  useEffect(() => {
    if (restored.current || !rows.length) return;
    restored.current = true;
    if (!savedKey) return;
    const at = rows.findIndex((row, i) => rowKey(row, i) === savedKey);
    if (at >= 0) setActive(at);
    // once, when the rows first arrive
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [rows.length]);
  const activate = (i: number) => {
    setActive(i);
    const row = rows[i];
    if (restoreKey && row !== undefined) saveKey(rowKey(row, i));
  };

  useEffect(() => {
    if (active >= rows.length) setActive(rows.length - 1);
  }, [rows.length, active]);

  useEffect(() => {
    if (active < 0) return;
    body.current?.children[active]?.scrollIntoView({ block: "nearest" });
  }, [active]);

  useKeydown((event) => {
    // a key the shell used (the second key of `g` then a letter), a dialog, or a field: not ours
    if (event.defaultPrevented || modalOpen() || isTyping(event.target) || event.metaKey || event.ctrlKey || event.altKey || !rows.length) return;
    const target = event.target instanceof Node ? event.target : null;
    const onPage = !target || target === document.body || target === document.getElementById("main") || Boolean(wrap.current?.contains(target));
    // Enter on a focused link or button is that control's; arrows scroll the page unless focus is on the table
    const letter = (event.key === "j" || event.key === "k") && singleKeyShortcutsEnabled();
    const arrow = (event.key === "ArrowDown" || event.key === "ArrowUp") && onPage && !isInteractive(event.target);
    if ((event.key === "j" && letter) || (event.key === "ArrowDown" && arrow)) {
      event.preventDefault();
      activate(Math.min(rows.length - 1, active + 1));
    } else if ((event.key === "k" && letter) || (event.key === "ArrowUp" && arrow)) {
      event.preventDefault();
      activate(Math.max(0, active - 1));
    } else if (event.key === "Enter" && active >= 0 && onOpen && !isInteractive(event.target)) {
      const row = rows[active];
      if (row !== undefined) {
        event.preventDefault();
        onOpen(row);
      }
    }
  }, hotkeys);

  if (cards) {
    const titleCol = columns.find((c) => c.mobile === "title") ?? columns[0];
    const subs = columns.filter((c) => c.mobile === "sub");
    const fields = columns.filter((c) => c !== titleCol && c.mobile !== "sub" && c.mobile !== "hide");
    const sortable = columns.filter((c) => c.sort);
    const labelOf = (c: Column<T>) => c.mobileLabel ?? (typeof c.header === "string" ? c.header : c.id);
    return (
      <div className={`dt-cards${dim ? " is-dim" : ""}`} ref={wrap}>
        {onSort && sort && sortable.length ? (
          <div className="dt-cards-sort">
            <label className="select has-value">
              <span className="select-label">Sort</span>
              <select value={sort.key} onChange={(event) => onSort({ key: event.target.value, dir: sort.dir })} aria-label="Sort by">
                {sortable.map((c) => (
                  <option key={c.id} value={c.sort}>
                    {labelOf(c)}
                  </option>
                ))}
              </select>
              <Icon name="chevronDown" size={10} />
            </label>
            <button type="button" className="btn btn--default btn--md" onClick={() => onSort({ key: sort.key, dir: sort.dir === "asc" ? "desc" : "asc" })} aria-label={sort.dir === "asc" ? "Ascending. Switch to descending" : "Descending. Switch to ascending"}>
              <Icon name={sort.dir === "asc" ? "up" : "down"} />
              {sort.dir === "asc" ? "Low first" : "High first"}
            </button>
          </div>
        ) : null}
        {caption ? <p className="sr-only">{caption}</p> : null}
        <ul className="dt-card-list">
          {rows.map((row, i) => {
            const inner = (
              <>
                <div className="dt-card-head">
                  <span className="dt-card-title">{titleCol ? titleCol.cell(row, i) : null}</span>
                  {subs.length ? (
                    <span className="dt-card-sub">
                      {subs.map((c) => (
                        <span key={c.id}>{c.cell(row, i)}</span>
                      ))}
                    </span>
                  ) : null}
                </div>
                {fields.length ? (
                  <dl className="dt-card-fields">
                    {fields.map((c) => (
                      <div key={c.id} className={c.className ?? ""}>
                        <dt>{labelOf(c)}</dt>
                        <dd>{c.cell(row, i)}</dd>
                      </div>
                    ))}
                  </dl>
                ) : null}
              </>
            );
            const cls = `dt-card${i === active ? " is-active" : ""}${onOpen ? " dt-card--open" : ""} ${rowClass ? rowClass(row) : ""}`;
            return (
              <li
                key={rowKey(row, i)}
                className={cls}
                aria-current={i === active ? "true" : undefined}
                onClick={
                  onOpen
                    ? (event) => {
                        // a link or button inside the card is its own action
                        if (event.target instanceof Element && event.target.closest("a, button, input, select, summary")) return;
                        activate(i);
                        onOpen(row);
                      }
                    : undefined
                }
              >
                {inner}
              </li>
            );
          })}
        </ul>
        {!rows.length && empty ? <div className="table-empty">{empty}</div> : null}
      </div>
    );
  }

  return (
    <div className={`table-wrap table-wrap--m-scroll${dim ? " is-dim" : ""}`} ref={wrap}>
      <table className={`table${sticky ? " table--sticky" : ""}${onOpen ? " table--open" : ""}`}>
        {caption ? <caption className="sr-only">{caption}</caption> : null}
        <colgroup>
          {columns.map((col) => (
            <col key={col.id} style={col.width ? { width: col.width } : undefined} />
          ))}
        </colgroup>
        <thead>
          <tr>
            {columns.map((col) => {
              const sorted = sort && col.sort === sort.key ? sort.dir : null;
              return (
                <th key={col.id} scope="col" className={`al-${col.align ?? "left"}`} title={col.title} aria-sort={sorted ? (sorted === "asc" ? "ascending" : "descending") : undefined}>
                  {col.sort && onSort ? (
                    <button
                      type="button"
                      className={`th-sort${sorted ? " is-sorted" : ""}`}
                      onClick={() => onSort({ key: col.sort as string, dir: sorted === "desc" ? "asc" : "desc" })}
                    >
                      {col.header}
                      <Icon name={sorted === "asc" ? "up" : "down"} size={10} />
                    </button>
                  ) : (
                    col.header
                  )}
                </th>
              );
            })}
          </tr>
        </thead>
        <tbody ref={body}>
          {rows.map((row, i) => (
            <tr
              key={rowKey(row, i)}
              className={`${i === active ? "is-active " : ""}${rowClass ? rowClass(row) : ""}`}
              aria-current={i === active ? "true" : undefined}
              onClick={onOpen ? () => onOpen(row) : undefined}
              onMouseDown={() => activate(i)}
            >
              {columns.map((col) => (
                <td key={col.id} className={`al-${col.align ?? "left"} ${col.className ?? ""}`}>
                  {col.cell(row, i)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      {!rows.length && empty ? <div className="table-empty">{empty}</div> : null}
    </div>
  );
}

/** A frame for a hand-built `<table className="table">` that gives it what DataTable has on a
    phone: it scrolls sideways inside the frame (never the page), the first column stays put
    (`stickyFirst`, default on), and a fade on the edge says there is more. On desktop it is a plain
    `.table-wrap`. */
export function TableScroll({ children, stickyFirst = true, className = "" }: { children: ReactNode; stickyFirst?: boolean; className?: string }) {
  const ref = useEdgeFade<HTMLDivElement>();
  return (
    <div className={`table-wrap${stickyFirst ? " table-wrap--m-scroll" : " table-wrap--fade"} ${className}`} ref={ref}>
      {children}
    </div>
  );
}
