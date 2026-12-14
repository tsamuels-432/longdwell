/* Which frame the console is drawn in. One definition, shared with the stylesheets:

     phone    narrower than 760px, or a phone on its side (short, under 960px wide): top bar, bottom
              tab bar, the document scrolls
     tablet   760 to 1023px: the desktop frame with the rail folded to icons
     desktop  1024px and up: rail, masthead, context bar, status bar; <main> scrolls

   Keep PHONE_QUERY in step with the "phone" media query in styles/tokens.css. */

import { useSyncExternalStore } from "react";

export type Frame = "phone" | "tablet" | "desktop";

export const PHONE_QUERY = "(max-width: 759.98px), (max-width: 959.98px) and (max-height: 500px)";
export const TABLET_QUERY = "(max-width: 1023.98px)";

function matches(query: string): boolean {
  try {
    return window.matchMedia(query).matches;
  } catch {
    return false;
  }
}

export function currentFrame(): Frame {
  if (typeof window === "undefined") return "desktop";
  if (matches(PHONE_QUERY)) return "phone";
  return matches(TABLET_QUERY) ? "tablet" : "desktop";
}

function subscribe(cb: () => void): () => void {
  const lists = [PHONE_QUERY, TABLET_QUERY].map((q) => window.matchMedia(q));
  for (const list of lists) list.addEventListener("change", cb);
  return () => {
    for (const list of lists) list.removeEventListener("change", cb);
  };
}

/** The current frame, re-rendering when the window crosses a breakpoint or is turned. */
export function useFrame(): Frame {
  return useSyncExternalStore(subscribe, currentFrame, () => "desktop" as Frame);
}

export function useIsPhone(): boolean {
  return useFrame() === "phone";
}

/** True on a screen whose main pointer is a finger. Hover is then not available: anything shown on
    hover needs a tap, and small actions need to be visible. */
export function isTouch(): boolean {
  return matches("(hover: none), (pointer: coarse)");
}

export function prefersReducedMotion(): boolean {
  return matches("(prefers-reduced-motion: reduce)");
}
