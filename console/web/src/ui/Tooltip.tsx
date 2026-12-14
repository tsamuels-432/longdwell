/* One tooltip for the whole app. Charts and dense marks use it for the hover layer; keyboard
   focus shows the same content. A tooltip never gates a value: everything it shows is also in a
   table or a label on the page.

   Hover is never the only way: with a finger (or a pen) a tap on the anchor opens the same
   content as a popover, a second tap on it, a tap anywhere else, Esc or a scroll closes it. */

import { type FocusEvent, type PointerEvent, type ReactNode, createContext, useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";

interface TipState {
  content: ReactNode;
  x: number;
  y: number;
  /** The element the tip belongs to: a press on it is not "a press elsewhere". */
  anchor: Element | null;
  /** Opened by a tap: it stays until dismissed (hover grace does not apply). */
  pinned: boolean;
}

interface TipApi {
  show: (content: ReactNode, rect: DOMRect, anchor?: Element | null, pinned?: boolean) => void;
  /** Tap: open the tip pinned to `anchor`, or close it if it is the one already open there. */
  toggle: (content: ReactNode, anchor: Element) => void;
  /** Hide at once (focus left the anchor, Escape, a press elsewhere). */
  hide: () => void;
  /** Hide after a short grace, so the pointer can cross onto the tooltip (WCAG 1.4.13 hoverable). */
  hideSoon: () => void;
}

const TipContext = createContext<TipApi>({ show: () => undefined, toggle: () => undefined, hide: () => undefined, hideSoon: () => undefined });

/* WCAG 1.4.13 (content on hover or focus):
     dismissible  Escape, or a press anywhere outside the tooltip, hides it;
     hoverable    the pointer can move from the anchor onto the tooltip without it vanishing: leaving
                  the anchor only schedules the hide (HOVER_GRACE_MS), and entering the tooltip
                  cancels it; leaving the tooltip hides it again;
     persistent   it stays until the pointer or focus leaves, it is dismissed, or the page changes.
   `resetKey` (the path) hides a tooltip whose anchor has gone with the page it was on. */
const HOVER_GRACE_MS = 220;

export function TooltipProvider({ children, resetKey }: { children: ReactNode; resetKey?: string }) {
  const [tip, setTip] = useState<TipState | null>(null);
  const hideTimer = useRef(0);
  const box = useRef<HTMLDivElement>(null);
  const current = useRef<TipState | null>(null);
  current.current = tip;
  const [pos, setPos] = useState<{ left: number; top: number } | null>(null);

  const cancelHide = useCallback(() => {
    window.clearTimeout(hideTimer.current);
    hideTimer.current = 0;
  }, []);
  const hideNow = useCallback(() => {
    cancelHide();
    setTip(null);
  }, [cancelHide]);
  const hideSoon = useCallback(() => {
    cancelHide();
    hideTimer.current = window.setTimeout(() => {
      hideTimer.current = 0;
      // a tip opened by a tap stays until it is dismissed
      setTip((now) => (now?.pinned ? now : null));
    }, HOVER_GRACE_MS);
  }, [cancelHide]);

  useEffect(() => hideNow(), [resetKey, hideNow]);
  useEffect(() => cancelHide, [cancelHide]);

  useEffect(() => {
    if (!tip) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") hideNow();
    };
    // A press on the tooltip itself (to select its text) keeps it; a press anywhere else dismisses it.
    const onDown = (event: globalThis.PointerEvent) => {
      if (box.current && event.target instanceof Node && box.current.contains(event.target)) return;
      // a press on the anchor of a tapped-open tip is its own toggle (the click that follows closes it)
      if (tip.pinned && tip.anchor && event.target instanceof Node && tip.anchor.contains(event.target)) return;
      hideNow();
    };
    // the tip is fixed to the screen: once the page moves under it, it points at nothing
    const onScroll = (event: Event) => {
      if (box.current && event.target instanceof Node && box.current.contains(event.target)) return;
      hideNow();
    };
    window.addEventListener("keydown", onKey);
    window.addEventListener("pointerdown", onDown);
    document.addEventListener("scroll", onScroll, { capture: true, passive: true });
    return () => {
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("pointerdown", onDown);
      document.removeEventListener("scroll", onScroll, { capture: true });
    };
  }, [tip, hideNow]);

  const api = useMemo<TipApi>(
    () => ({
      show: (content, rect, anchor = null, pinned = false) => {
        cancelHide();
        // hover or focus on the anchor of a tip that a tap pinned must not unpin it
        setTip((now) => ({ content, x: rect.left + rect.width / 2, y: rect.top, anchor, pinned: pinned || Boolean(now?.pinned && now.anchor === anchor) }));
      },
      toggle: (content, anchor) => {
        cancelHide();
        const now = current.current;
        if (now?.pinned && now.anchor === anchor) {
          setTip(null);
          return;
        }
        const rect = anchor.getBoundingClientRect();
        setTip({ content, x: rect.left + rect.width / 2, y: rect.top, anchor, pinned: true });
      },
      hide: hideNow,
      hideSoon,
    }),
    [cancelHide, hideNow, hideSoon],
  );

  useLayoutEffect(() => {
    if (!tip || !box.current) {
      setPos(null);
      return;
    }
    const { width, height } = box.current.getBoundingClientRect();
    const left = Math.max(8, Math.min(window.innerWidth - width - 8, tip.x - width / 2));
    const above = tip.y - height - 8;
    // below the anchor when there is no room above (the top bar, the top of the screen)
    const anchorBottom = tip.anchor ? tip.anchor.getBoundingClientRect().bottom : tip.y + 16;
    setPos({ left, top: above < 8 ? Math.min(window.innerHeight - height - 8, anchorBottom + 8) : above });
  }, [tip]);

  return (
    <TipContext.Provider value={api}>
      {children}
      {tip ? (
        <div
          ref={box}
          className={`tip${tip.pinned ? " tip--pinned" : ""}`}
          role="tooltip"
          // Hoverable once placed (the stylesheet's `pointer-events: none` is overridden here); while it
          // is still being measured it is invisible and lets the pointer through.
          style={pos ? { left: pos.left, top: pos.top, opacity: 1, pointerEvents: "auto" } : { left: 0, top: 0, opacity: 0, pointerEvents: "none" }}
          onPointerEnter={cancelHide}
          onPointerLeave={hideSoon}
        >
          {tip.content}
        </div>
      ) : null}
    </TipContext.Provider>
  );
}

export interface TipHandlers {
  onPointerEnter: (event: PointerEvent<Element>) => void;
  onPointerLeave: (event: PointerEvent<Element>) => void;
  onPointerUp: (event: PointerEvent<Element>) => void;
  onFocus: (event: FocusEvent<Element>) => void;
  onBlur: () => void;
}

/** `const tip = useTip(); <rect {...tip(<>content</>)} />`
    Mouse: shows on hover and on keyboard focus. Finger or pen: a tap opens it and a second tap, a
    tap elsewhere, Esc or a scroll closes it. Give a non-interactive anchor `tabIndex={0}` so it can
    be focused and tapped. */
export function useTip(): (content: ReactNode) => TipHandlers {
  const api = useContext(TipContext);
  // what last touched an anchor: decides whether a focus event came from the keyboard or from a tap
  const lastPointer = useRef("mouse");
  return useCallback(
    (content: ReactNode) => ({
      onPointerEnter: (event) => {
        lastPointer.current = event.pointerType || "mouse";
        if (event.pointerType !== "mouse") return; // a finger has no hover: the tap opens it
        api.show(content, event.currentTarget.getBoundingClientRect(), event.currentTarget);
      },
      // a tip pinned by a tap is kept by hideSoon itself
      onPointerLeave: api.hideSoon,
      // the end of a tap (a scroll that starts on the anchor ends in pointercancel, not here).
      // pointerup rather than click, so an anchor's own onClick is never displaced by these handlers
      onPointerUp: (event) => {
        if (event.pointerType === "mouse") return;
        lastPointer.current = event.pointerType;
        api.toggle(content, event.currentTarget);
      },
      onFocus: (event) => {
        // focus that arrives with a tap is followed by the tap's own toggle: showing here too would
        // open it and the toggle would then close it
        if (lastPointer.current !== "mouse" && !event.currentTarget.matches(":focus-visible")) return;
        api.show(content, event.currentTarget.getBoundingClientRect(), event.currentTarget);
      },
      onBlur: api.hide,
    }),
    [api],
  );
}
