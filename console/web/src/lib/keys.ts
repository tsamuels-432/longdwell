/* Keyboard plumbing. The console is keyboard first:
     Cmd/Ctrl-K   command palette          g then a letter   jump to a section
     /            focus the page filter    j / k / Enter     move and open in lists
     ?            show shortcuts           Esc               close, or leave the field
   Single-character shortcuts never fire while focus is on a field, a link or a button
   (`isInteractive`), and a viewer can turn them all off (`singleKeyShortcutsEnabled`). */

import { useEffect, useRef, useSyncExternalStore } from "react";

export function isTyping(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  if (target.isContentEditable) return true;
  const tag = target.tagName;
  return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || target.closest(".cm-editor") !== null;
}

/** Elements whose own keyboard behaviour (Enter follows a link, presses a button, toggles a
    radio, opens a summary) must win over any page shortcut. */
const INTERACTIVE =
  'a[href], button, input, textarea, select, summary, [contenteditable=""], [contenteditable="true"], ' +
  '[role="button"], [role="link"], [role="radio"], [role="checkbox"], [role="switch"], [role="tab"], ' +
  '[role="menuitem"], [role="option"], [role="combobox"], [role="textbox"], [role="slider"], .cm-editor';

/** True when keyboard focus is on a link, a button, a form control or any other element that
    handles keys itself. Page shortcuts must not fire there (WCAG 2.1.1, 2.1.4). */
export function isInteractive(target: EventTarget | null): boolean {
  if (!(target instanceof Element)) return false;
  if (target instanceof HTMLElement && isTyping(target)) return true;
  return target.closest(INTERACTIVE) !== null;
}

/** True when keyboard focus is on the page itself rather than on anything in it: the document body,
    or the shell's `<main>`, which takes focus after every in-app move (WCAG 2.4.3) and when a blank
    part of the page is clicked (it is the nearest focusable ancestor). A page's shortcuts may act here. */
export function isPageFocus(target: EventTarget | null): boolean {
  if (typeof document === "undefined") return false;
  if (target === document.body || target === document.documentElement) return true;
  return target instanceof HTMLElement && target.tagName === "MAIN" && target.id === "main";
}

/** True while a modal dialog (command palette, shortcut list) is open: page shortcuts stand down. */
export function modalOpen(): boolean {
  return typeof document !== "undefined" && document.querySelector('[role="dialog"][aria-modal="true"], dialog[open]') !== null;
}

// ------------------------------------------------- single-character shortcuts: a viewer can turn them off

/* WCAG 2.1.4: shortcuts made of one printable character (j, k, 1, t, g …) must be possible to turn
   off. The choice is per viewer and per browser (localStorage); a blocked or absent storage simply
   means the default (on). Shortcuts with Cmd/Ctrl are not affected. */
const SHORTCUTS_KEY = "scorelies.single-key-shortcuts";
const shortcutListeners = new Set<() => void>();
let shortcutsCache: boolean | null = null;

export function singleKeyShortcutsEnabled(): boolean {
  if (shortcutsCache !== null) return shortcutsCache;
  let value = true;
  try {
    value = window.localStorage.getItem(SHORTCUTS_KEY) !== "off";
  } catch {
    value = true;
  }
  shortcutsCache = value;
  return value;
}

export function setSingleKeyShortcuts(enabled: boolean): void {
  shortcutsCache = enabled;
  try {
    if (enabled) window.localStorage.removeItem(SHORTCUTS_KEY);
    else window.localStorage.setItem(SHORTCUTS_KEY, "off");
  } catch {
    // storage blocked: the choice holds for this page load only
  }
  for (const listener of shortcutListeners) listener();
}

function subscribeShortcuts(listener: () => void): () => void {
  shortcutListeners.add(listener);
  const onStorage = (event: StorageEvent) => {
    if (event.key === SHORTCUTS_KEY) {
      shortcutsCache = null;
      listener();
    }
  };
  window.addEventListener("storage", onStorage);
  return () => {
    shortcutListeners.delete(listener);
    window.removeEventListener("storage", onStorage);
  };
}

/** The viewer's single-key shortcut preference, re-rendering when it changes (here or in another tab). */
export function useSingleKeyShortcuts(): [boolean, (enabled: boolean) => void] {
  const enabled = useSyncExternalStore(subscribeShortcuts, singleKeyShortcutsEnabled, () => true);
  return [enabled, setSingleKeyShortcuts];
}

/** Whether to animate a scroll: never when the viewer asks for reduced motion. */
export function scrollBehavior(): ScrollBehavior {
  try {
    return window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth";
  } catch {
    return "auto";
  }
}

/** Subscribe to window keydown for the lifetime of the component. The handler always sees
    the latest props without re-subscribing. */
export function useKeydown(handler: (event: KeyboardEvent) => void, enabled = true): void {
  const ref = useRef(handler);
  ref.current = handler;
  useEffect(() => {
    if (!enabled) return;
    const listener = (event: KeyboardEvent) => ref.current(event);
    window.addEventListener("keydown", listener);
    return () => window.removeEventListener("keydown", listener);
  }, [enabled]);
}

/** Focus the first element marked as the page's filter (`data-page-filter`). */
export function focusPageFilter(): boolean {
  const el = document.querySelector<HTMLElement>("[data-page-filter]");
  if (!el) return false;
  el.focus();
  if (el instanceof HTMLInputElement) el.select();
  return true;
}

let statusListener: ((message: string) => void) | null = null;

/** Show a short message in the status bar (the console's only "toast"). */
export function flash(message: string): void {
  statusListener?.(message);
}

export function onFlash(listener: ((message: string) => void) | null): void {
  statusListener = listener;
}

export async function copyText(text: string, label = "copied"): Promise<void> {
  try {
    await navigator.clipboard.writeText(text);
    flash(label);
  } catch {
    flash("copy failed: clipboard not available");
  }
}
