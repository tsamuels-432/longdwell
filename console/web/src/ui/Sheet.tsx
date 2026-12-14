/* A sheet: a modal panel that comes up from the bottom of the screen (or down from the top bar).
   The phone's way of showing a menu, a filter set or a detail without leaving the page.

     <Sheet open={open} onClose={close} title="Filters">…</Sheet>

   Focus moves in when it opens, Tab stays inside, Esc / the × / a tap on the scrim / a swipe down on
   the header close it, and focus goes back to what opened it. The page behind does not scroll.
   `side="top"` hangs it under the top bar (the dataset menu); `full` makes it the whole screen (the
   command palette). On a wide screen a bottom sheet is drawn as a centred dialog. */

import { type ReactNode, type TouchEvent, useEffect, useId, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useFocusTrap } from "./focus";

interface SheetProps {
  open: boolean;
  onClose: () => void;
  title: ReactNode;
  children: ReactNode;
  side?: "bottom" | "top";
  /** Fill the screen (under the top safe area). */
  full?: boolean;
  /** Extra class on the panel, for a sheet with its own layout. */
  className?: string;
  /** Shown in the header, right of the title and left of the ×. */
  actions?: ReactNode;
  /** Keep the header (title and ×) out: the content draws its own. Esc and the scrim still close. */
  bare?: boolean;
  /** `aria-label` when `title` is not plain text. */
  label?: string;
}

const CLOSE_MS = 160;
const SWIPE_CLOSE_PX = 72;

let locks = 0;

/** Stop the page behind a sheet from scrolling (counted, so nested sheets work). */
function lockScroll(): () => void {
  locks += 1;
  document.documentElement.classList.add("is-sheet-open");
  return () => {
    locks -= 1;
    if (locks <= 0) {
      locks = 0;
      document.documentElement.classList.remove("is-sheet-open");
    }
  };
}

export function Sheet({ open, onClose, title, children, side = "bottom", full = false, className = "", actions, bare = false, label }: SheetProps) {
  const panel = useRef<HTMLDivElement>(null);
  const titleId = useId();
  // `shown` lags `open` on the way out, so the exit can be animated
  const [shown, setShown] = useState(open);
  const [leaving, setLeaving] = useState(false);
  const [drag, setDrag] = useState(0);
  const touch = useRef<{ y: number; t: number } | null>(null);

  useEffect(() => {
    if (open) {
      setShown(true);
      setLeaving(false);
      setDrag(0);
      return;
    }
    if (!shown) return;
    setLeaving(true);
    const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const timer = window.setTimeout(() => {
      setShown(false);
      setLeaving(false);
    }, reduced ? 0 : CLOSE_MS);
    return () => window.clearTimeout(timer);
    // `shown` is read, not watched: this runs when `open` flips
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  useFocusTrap(panel, shown && !leaving);

  useEffect(() => {
    if (!shown) return;
    return lockScroll();
  }, [shown]);

  useEffect(() => {
    if (!shown || leaving) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.defaultPrevented) return;
      // the topmost sheet takes the key
      const all = document.querySelectorAll(".sheet");
      if (all[all.length - 1] !== panel.current) return;
      event.preventDefault();
      event.stopPropagation();
      onClose();
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [shown, leaving, onClose]);

  if (!shown) return null;

  // Swipe to dismiss, from the grab handle and header only (the body scrolls).
  const sign = side === "top" ? -1 : 1;
  const onTouchStart = (event: TouchEvent) => {
    const t = event.touches[0];
    if (t) touch.current = { y: t.clientY, t: event.timeStamp };
  };
  const onTouchMove = (event: TouchEvent) => {
    const t = event.touches[0];
    if (!t || !touch.current) return;
    setDrag(Math.max(0, (t.clientY - touch.current.y) * sign));
  };
  const onTouchEnd = (event: TouchEvent) => {
    const start = touch.current;
    touch.current = null;
    if (!start) return;
    const fast = drag > 24 && drag / Math.max(1, event.timeStamp - start.t) > 0.5;
    if (drag > SWIPE_CLOSE_PX || fast) onClose();
    else setDrag(0);
  };

  return createPortal(
    <div className={`sheet-layer sheet-layer--${side}${full ? " sheet-layer--full" : ""}${leaving ? " is-leaving" : ""}`}>
      <div className="sheet-scrim" onClick={onClose} aria-hidden="true" />
      <div
        className={`sheet sheet--${side}${full ? " sheet--full" : ""}${drag ? " is-dragging" : ""} ${className}`}
        role="dialog"
        aria-modal="true"
        aria-labelledby={label ? undefined : titleId}
        aria-label={label}
        ref={panel}
        tabIndex={-1}
        style={drag ? { transform: `translateY(${drag * sign}px)` } : undefined}
      >
        {bare ? null : (
          <div className="sheet-head" onTouchStart={onTouchStart} onTouchMove={onTouchMove} onTouchEnd={onTouchEnd} onTouchCancel={onTouchEnd}>
            {side === "bottom" && !full ? <span className="sheet-grab" aria-hidden="true" /> : null}
            <div className="sheet-head-row">
              <h2 className="sheet-title" id={titleId}>
                {title}
              </h2>
              {actions ? <div className="sheet-actions">{actions}</div> : null}
              <button type="button" className="iconbtn sheet-close" onClick={onClose} aria-label="Close">
                <svg viewBox="0 0 24 24" aria-hidden="true">
                  <path d="M6 6l12 12M18 6 6 18" />
                </svg>
              </button>
            </div>
          </div>
        )}
        <div className="sheet-body">{children}</div>
      </div>
    </div>,
    document.body,
  );
}
