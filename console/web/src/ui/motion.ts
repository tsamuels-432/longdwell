/* Motion, used as information and kept quiet. Three pieces, all off under prefers-reduced-motion:

     route fade-up     the shell wraps each page in `.route` (keyed by path): 6px up and in, --dur-3
     number tween      `useTween(value)`: a live figure counts to its new value instead of jumping
     bar grow          class `grow-x` (or `grow-y`) on a bar: it grows from zero on first paint only;
                       a later change of width is a plain transition (class `bar-tween`)

   The classes are in styles/ui.css ("motion"); the durations are tokens (--dur-1/2/3, --ease). */

import { useEffect, useRef, useState } from "react";
import { prefersReducedMotion } from "./viewport";

const easeOut = (t: number) => 1 - (1 - t) ** 3;

/** `value`, tweened: when it changes, the returned number runs from the old value to the new one
    over `ms` (default the --dur-3 of 320ms). The first value is shown at once (no count-up from zero
    unless `fromZero`). Returns the target itself under reduced motion and for non-finite numbers. */
export function useTween(value: number, opts: { ms?: number; fromZero?: boolean } = {}): number {
  const { ms = 320, fromZero = false } = opts;
  const [shown, setShown] = useState(fromZero && Number.isFinite(value) && !prefersReducedMotion() ? 0 : value);
  const from = useRef(shown);
  useEffect(() => {
    const start = from.current;
    if (!Number.isFinite(value) || !Number.isFinite(start) || start === value || prefersReducedMotion()) {
      from.current = value;
      setShown(value);
      return;
    }
    let frame = 0;
    const t0 = performance.now();
    const tick = (now: number) => {
      const t = Math.min(1, (now - t0) / ms);
      const next = start + (value - start) * easeOut(t);
      from.current = next;
      setShown(t === 1 ? value : next);
      if (t < 1) frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [value, ms]);
  return shown;
}

/** A figure that tweens: `<Tween value={n} format={fmtInt} />`. Integers stay integers on the way. */
export function tweenText(shown: number, target: number, format: (n: number) => string): string {
  return format(Number.isInteger(target) ? Math.round(shown) : shown);
}

/** True from the second render on: lets a component animate changes but not its first paint. */
export function useMounted(): boolean {
  const [mounted, setMounted] = useState(false);
  useEffect(() => setMounted(true), []);
  return mounted;
}
