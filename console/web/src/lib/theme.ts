import { useCallback, useEffect, useState } from "react";

export type Theme = "light" | "mid" | "dark";
export type ThemePref = "auto" | Theme;
const KEY = "wsl.theme";
/** Fired on `set`, so every useTheme on the page (the top bar, Settings) follows at once. */
const EVENT = "wsl-theme";

/** A stored or passed theme name as a preference. "paper" and "ink" are the old names of light and
    dark (saved preferences, scripts); anything else is "auto". */
export function parseThemePref(value: string | null | undefined): ThemePref {
  if (value === "light" || value === "mid" || value === "dark") return value;
  if (value === "paper") return "light";
  if (value === "ink") return "dark";
  return "auto";
}

function read(): ThemePref {
  try {
    return parseThemePref(localStorage.getItem(KEY));
  } catch {
    return "auto";
  }
}

function resolve(pref: ThemePref): Theme {
  if (pref !== "auto") return pref;
  return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}

const CYCLE: ThemePref[] = ["auto", "light", "mid", "dark"];

/** What each choice is called, everywhere it is named (the switch, Settings, the palette). "auto"
    is "System": it follows the device. */
export const THEME_LABEL: Record<ThemePref, string> = { auto: "System", light: "Light", mid: "Mid", dark: "Dark" };

/** The order of the theme switch: the three themes, then System. */
export const THEME_OPTIONS: ThemePref[] = ["light", "mid", "dark", "auto"];

/** The page colour of each theme, for <meta name="theme-color"> (the browser's own chrome and the
    iOS status bar area take it). Keep in step with --bg in styles/tokens.css. */
const THEME_COLOR: Record<Theme, string> = { light: "#eee9dc", mid: "#0b2a5b", dark: "#1b1a17" };

function paintBrowserChrome(theme: Theme): void {
  let meta = document.querySelector<HTMLMetaElement>('meta[name="theme-color"]');
  if (!meta) {
    meta = document.createElement("meta");
    meta.name = "theme-color";
    document.head.appendChild(meta);
  }
  meta.content = THEME_COLOR[theme];
}

/** Theme follows the system (light or dark) unless you pick one of light, mid or dark. The choice
    is a preference, not view state, so it lives in localStorage rather than the URL. */
export function useTheme(): { pref: ThemePref; resolved: Theme; cycle: () => void; set: (p: ThemePref) => void } {
  const [pref, setPref] = useState<ThemePref>(read);
  const [resolved, setResolved] = useState<Theme>(() => resolve(read()));

  useEffect(() => {
    const apply = () => {
      const next = resolve(pref);
      document.documentElement.dataset.theme = next;
      paintBrowserChrome(next);
      setResolved(next);
    };
    apply();
    const media = window.matchMedia("(prefers-color-scheme: dark)");
    media.addEventListener("change", apply);
    return () => media.removeEventListener("change", apply);
  }, [pref]);

  useEffect(() => {
    const sync = () => setPref(read());
    window.addEventListener(EVENT, sync);
    window.addEventListener("storage", sync); // another tab changed it
    return () => {
      window.removeEventListener(EVENT, sync);
      window.removeEventListener("storage", sync);
    };
  }, []);

  const set = useCallback((next: ThemePref) => {
    try {
      if (next === "auto") localStorage.removeItem(KEY);
      else localStorage.setItem(KEY, next);
    } catch {
      /* private mode: the choice lasts for this page only */
    }
    setPref(next);
    window.dispatchEvent(new Event(EVENT));
  }, []);

  const cycle = useCallback(() => {
    set(CYCLE[(CYCLE.indexOf(pref) + 1) % CYCLE.length]);
  }, [pref, set]);

  return { pref, resolved, cycle, set };
}
