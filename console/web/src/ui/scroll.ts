/* Where the page scrolls, and getting back to where you were.

   On the desktop frame <main id="main"> is the scroller; on a phone the document is (so Safari's
   toolbars collapse and a tap on the status bar goes to the top). Nothing outside this file should
   care which: use `pageScroller()`, `scrollPageTo()` and, for an IntersectionObserver, `observerRoot()`.

   Scroll restoration. The browser cannot restore a custom scroller, and a page whose content arrives
   after the route change is too short to restore into at once. So the shell keeps the last scroll
   position of every address visited in this tab, and on Back / Forward puts the page back there as
   soon as the content is tall enough (it keeps trying for a short while, and gives up the moment
   you scroll yourself). A fresh navigation starts at the top.

     shell           `noteNavigation()` once per path change; it decides top or restore
     a page (opt in) `useScrollRestore(ready)` to restore the moment its own data is on screen, instead
                     of waiting for the height; `useRestoredValue(key, value)` to keep a small piece of view
                     state (the active row, an open fold) with the history entry */

import { useEffect, useRef, useState } from "react";

const MAX_ENTRIES = 80;
const RESTORE_MS = 2500;
const STORE_KEY = "wsl.scroll";

type Saved = Record<string, number>;

let positions: Saved = {};
let lastWasPop = false;
let pendingRestore: { key: string; top: number; until: number } | null = null;
let bound = false;

function load(): void {
  try {
    const raw = sessionStorage.getItem(STORE_KEY);
    if (raw) positions = JSON.parse(raw) as Saved;
  } catch {
    positions = {};
  }
}

function persist(): void {
  try {
    const keys = Object.keys(positions);
    if (keys.length > MAX_ENTRIES) for (const k of keys.slice(0, keys.length - MAX_ENTRIES)) delete positions[k];
    sessionStorage.setItem(STORE_KEY, JSON.stringify(positions));
  } catch {
    /* storage blocked: positions last for this page load */
  }
}

export function locationKey(): string {
  return window.location.pathname + window.location.search;
}

/** The element that scrolls the page: <main> on the desktop frame, the document on a phone. */
export function pageScroller(): HTMLElement {
  const main = document.getElementById("main");
  if (main) {
    const overflow = getComputedStyle(main).overflowY;
    if (overflow === "auto" || overflow === "scroll") return main;
  }
  return (document.scrollingElement as HTMLElement | null) ?? document.documentElement;
}

/** `root` for an IntersectionObserver that watches something in the page: <main> when it scrolls,
    the viewport (null) when the document does. */
export function observerRoot(): HTMLElement | null {
  const scroller = pageScroller();
  return scroller.id === "main" ? scroller : null;
}

export function pageScrollTop(): number {
  return pageScroller().scrollTop;
}

export function scrollPageTo(top: number, behavior: ScrollBehavior = "auto"): void {
  pageScroller().scrollTo({ top, behavior });
}

function tryRestore(): boolean {
  const want = pendingRestore;
  if (!want) return true;
  if (want.key !== locationKey() || performance.now() > want.until) {
    pendingRestore = null;
    return true;
  }
  const scroller = pageScroller();
  const reachable = scroller.scrollHeight - scroller.clientHeight;
  if (reachable + 1 < want.top) return false; // the content is not there yet
  scroller.scrollTo({ top: want.top });
  pendingRestore = null;
  return true;
}

function pump(): void {
  if (tryRestore()) return;
  requestAnimationFrame(pump);
}

function onScroll(): void {
  // a restore that is still waiting must not be overwritten by the clamped position of a short page
  if (pendingRestore) return;
  positions[locationKey()] = pageScrollTop();
}

function beginRestore(): void {
  const key = locationKey();
  const top = positions[key] ?? 0;
  if (top > 0) {
    pendingRestore = { key, top, until: performance.now() + RESTORE_MS };
    requestAnimationFrame(pump);
  } else pendingRestore = null;
}

function cancelRestore(): void {
  pendingRestore = null;
}

/** Bind once (the shell does it): record positions, notice Back / Forward. */
export function bindScrollMemory(): void {
  if (bound || typeof window === "undefined") return;
  bound = true;
  load();
  try {
    window.history.scrollRestoration = "manual";
  } catch {
    /* not supported: the browser's own restoration and ours agree on the document scroller */
  }
  // capture: runs before the router's own popstate listener re-renders the page, and before the
  // shorter or longer new page clamps the scroll position (which must not be recorded as "where
  // this address was left")
  window.addEventListener("popstate", () => {
    lastWasPop = true;
    beginRestore();
  }, true);
  // a reload, or Back into the console from another site, returns to where the page was
  try {
    const nav = performance.getEntriesByType("navigation")[0] as PerformanceNavigationTiming | undefined;
    if (nav && (nav.type === "reload" || nav.type === "back_forward")) {
      lastWasPop = true;
      beginRestore();
    }
  } catch {
    /* no navigation timing: start at the top */
  }
  // capture on the document: scroll events do not bubble, and the scroller is <main> or the document
  document.addEventListener("scroll", (event) => {
    const target = event.target;
    if (target === document || (target instanceof HTMLElement && target.id === "main")) onScroll();
  }, { capture: true, passive: true });
  // the reader took over: stop trying to put the page somewhere
  for (const type of ["wheel", "touchmove", "keydown", "pointerdown"]) window.addEventListener(type, cancelRestore, { passive: true });
  window.addEventListener("pagehide", persist);
}

/** Called by the shell when the path changes. A Back / Forward move goes back to where that address
    was left; anything else starts at the top. Returns true when a position is being restored. */
export function noteNavigation(): boolean {
  const pop = lastWasPop;
  lastWasPop = false;
  persist();
  if (pop) {
    if (!pendingRestore) scrollPageTo(positions[locationKey()] ?? 0);
    return true;
  }
  pendingRestore = null;
  scrollPageTo(0);
  return false;
}

/** True while the shell is waiting for the page to be tall enough to restore into. */
export function restoring(): boolean {
  return pendingRestore !== null;
}

/** Opt in from a page: restore the scroll position the moment `ready` turns true (the data is on
    screen), instead of when the height happens to be enough. Harmless on a fresh navigation. */
export function useScrollRestore(ready: boolean): void {
  useEffect(() => {
    if (!ready || !pendingRestore) return;
    const frame = requestAnimationFrame(() => {
      const want = pendingRestore;
      if (!want || want.key !== locationKey()) return;
      pageScroller().scrollTo({ top: want.top });
      pendingRestore = null;
    });
    return () => cancelAnimationFrame(frame);
  }, [ready]);
}

// ----------------------------------------------------------------------- view state with the entry

const values = new Map<string, string>();

function valueKey(name: string): string {
  return `${locationKey()}#${name}`;
}

/** A small piece of view state that should come back with Back (the active row of a list, which
    fold is open): kept per address for this tab. `[value, set]` like useState; the initial value is
    what this address last had, else `fallback`. */
export function useRestoredValue(name: string, fallback: string): [string, (next: string) => void] {
  const key = useRef(valueKey(name));
  const [value, setValue] = useState(() => {
    if (values.has(key.current)) return values.get(key.current) as string;
    try {
      return sessionStorage.getItem(`wsl.view:${key.current}`) ?? fallback;
    } catch {
      return fallback;
    }
  });
  const set = (next: string) => {
    values.set(key.current, next);
    try {
      sessionStorage.setItem(`wsl.view:${key.current}`, next);
    } catch {
      /* storage blocked */
    }
    setValue(next);
  };
  return [value, set];
}

// ------------------------------------------------------------------------------------ edge fades

/** Mark a sideways scroller with where more content is: `data-more="start"`, `"end"`, `"both"` or
    nothing. The stylesheet (ui.css, "edge fade") draws a fade on those edges, so a table or a row of
    options that runs off the screen says so. */
export function useEdgeFade<T extends HTMLElement>(): React.RefObject<T | null> {
  const ref = useRef<T>(null);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const measure = () => {
      const max = el.scrollWidth - el.clientWidth;
      const start = el.scrollLeft > 1;
      const end = max - el.scrollLeft > 1;
      const more = start && end ? "both" : start ? "start" : end ? "end" : "";
      if (more) el.dataset.more = more;
      else delete el.dataset.more;
    };
    measure();
    el.addEventListener("scroll", measure, { passive: true });
    const observer = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(measure);
    observer?.observe(el);
    if (el.firstElementChild) observer?.observe(el.firstElementChild);
    return () => {
      el.removeEventListener("scroll", measure);
      observer?.disconnect();
    };
  }, []);
  return ref;
}
